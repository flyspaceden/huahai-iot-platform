"""Only the explicitly isolated PostgreSQL container is used by this suite."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_mqtt_admin_postgres import db as db  # noqa:F401
from test_mqtt_approval_postgres import actor_repo

from huahai_iot.remote_monitoring import default_bbox
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]


def config(status="UNCONFIRMED"):
    return {"enabled": True, "bbox_wgs84": default_bbox(111.9, 21.73), "ownership_status": status}


def command(route, organization, station=None, key=None):
    return {
        "route_key": route,
        "idempotency_key_hash": key or uuid4().hex * 2,
        "request_hash": uuid4().hex * 2,
        "audit_event": {
            "occurred_at": "2026-10-15T02:00:00Z",
            "trace_id": str(uuid4()),
            "reason_code": "STATION_UPDATED",
            "organization_id": organization,
            "station_id": station,
        },
    }


def migrated(db, role="PLATFORM_SUPER_ADMIN"):
    mqtt, station, _ = actor_repo(db, "PLATFORM_SUPER_ADMIN")
    repo = mqtt.repository
    with psycopg.connect(db[0], autocommit=True) as c:
        c.execute((ROOT / "sql/postgresql/gateway_onboarding/002_station_address.sql").read_text())
        c.execute((ROOT / "sql/postgresql/remote_sensing/001_station_monitoring.sql").read_text())
        org = str(
            c.execute("SELECT organization_id FROM iot.stations WHERE station_id=%s", (station,)).fetchone()[
                0
            ]
        )
    if role == "ORG_ADMIN":
        now = datetime.now(UTC)
        session = repo.resolve_session(repo._current_token_hash.get(), now).session
        with psycopg.connect(db[0]) as c:
            uid = c.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,'Unrestricted company QA',%s,'ACTIVE','ENROLLED') RETURNING user_id",
                (uuid4().hex, hash_admin_password("isolated-qa-only")),
            ).fetchone()[0]
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) "
                "SELECT %s,role_id FROM iam.roles WHERE role_code='ORG_ADMIN'",
                (uid,),
            )
            c.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org)
            )
        session = replace(
            session,
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=str(uid),
            user_version=1,
            token_hash=uuid4().hex * 2,
            mfa_assurance=True,
        )
        repo.create_session(session)
        assert repo.resolve_session(session.token_hash, now).state.value == "ACTIVE"
    return repo, station, org


def create(repo, org, value, key=None):
    cmd = command("station.create", org, key=key)
    args = (
        org,
        "RS-" + uuid4().hex[:14],
        "范围测试基地",
        "AQUACULTURE",
        None,
        "广东省",
        "阳江市",
        "江城区",
        21.73,
        111.9,
        "测试地址",
        Jsonb(value),
        Jsonb(cmd),
    )
    sql = "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
    return repo._protected_rpc("station.create", sql, args, organization_id=org, write=True), sql, args


def test_atomic_create_replay_readback_cas_and_legacy_overloads(db):
    repo, station, org = migrated(db)
    result, sql, args = create(repo, org, config("CONFIRMED"))
    value = result["value"]
    assert value["remote_monitoring"]["revision"] == 1
    assert (
        value["remote_monitoring"]["ownership_status"] == "CONFIRMED"
        and value["address_detail"] == "测试地址"
    )
    again = repo._protected_rpc("station.create", sql, args, organization_id=org, write=True)
    assert again["replayed"] and again["value"] == value
    assert repo.get_station(value["station_id"]).remote_monitoring == value["remote_monitoring"]
    cmd = command("station.update", org, value["station_id"])
    new = config()
    new["bbox_wgs84"][0] -= 0.001
    changed = repo._protected_rpc(
        "station.update",
        "SELECT admin_rpc.update_station(%s,%s,%s,%s)",
        (value["station_id"], value["version"], Jsonb({"remote_monitoring": new}), Jsonb(cmd)),
        organization_id=org,
        station_id=value["station_id"],
        write=True,
    )
    assert changed["value"]["remote_monitoring"]["revision"] == 2
    with pytest.raises(MetadataRepositoryError) as error:
        repo._protected_rpc(
            "station.update",
            "SELECT admin_rpc.update_station(%s,%s,%s,%s)",
            (value["station_id"], value["version"], Jsonb({"name": "过期修改"}), Jsonb(cmd)),
            organization_id=org,
            station_id=value["station_id"],
            write=True,
        )
    assert error.value.reason_code == "VERSION_CONFLICT"
    with psycopg.connect(db[0]) as c:
        assert (
            c.execute(
                "SELECT count(*) FROM pg_proc "
                "WHERE pronamespace='admin_rpc'::regnamespace AND proname='create_station'"
            ).fetchone()[0]
            == 3
        )
        raw = c.execute(
            "SELECT remote_monitoring,version FROM iot.stations WHERE station_id=%s", (value["station_id"],)
        ).fetchone()
        assert raw[0]["revision"] == 2 and raw[1] == changed["value"]["version"]
        before = c.execute(
            "SELECT admin_rpc.station_json(s) FROM iot.stations s WHERE station_id=%s", (station,)
        ).fetchone()[0]
        assert "remote_monitoring" not in before
    legacy_cmd = command("station.create", org)
    legacy = repo._protected_rpc(
        "station.create",
        "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            org,
            "LEGACY-" + uuid4().hex[:8],
            "旧接口",
            "LAB",
            None,
            None,
            None,
            None,
            None,
            None,
            Jsonb(legacy_cmd),
        ),
        organization_id=org,
        write=True,
    )
    assert "remote_monitoring" not in legacy["value"]


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        {},
        {"enabled": True},
        {**config(), "ownership_status": None},
        {**config(), "enabled": None},
        {**config(), "bbox_wgs84": None},
        {**config(), "bbox_wgs84": [111, None, 112, 22]},
        {**config(), "bbox_wgs84": [110, 20, 113, 23]},
        {**config(), "revision": 1},
    ],
)
def test_direct_rpc_rejects_invalid_json_without_creating_a_base(db, invalid):
    repo, _, org = migrated(db)
    with psycopg.connect(db[0]) as c:
        before = c.execute("SELECT count(*) FROM iot.stations").fetchone()[0]
    with pytest.raises(MetadataRepositoryError):
        create(repo, org, invalid)
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.stations").fetchone()[0] == before


def test_company_cannot_confirm_or_call_private_helper_and_valid_range_can_be_saved(db):
    repo, station, org = migrated(db, "ORG_ADMIN")
    with pytest.raises(MetadataRepositoryError) as error:
        create(repo, org, config("CONFIRMED"))
    assert error.value.reason_code == "REMOTE_CONFIRMATION_FORBIDDEN"
    result, _, _ = create(repo, org, config())
    assert result["value"]["remote_monitoring"]["ownership_status"] == "UNCONFIRMED"
    with psycopg.connect(db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(
            "SELECT admin_rpc.remote_monitoring_config(NULL,%s,111.9,21.73,%s)",
            (Jsonb(config()), str(uuid4())),
        )
    with psycopg.connect(db[0]) as c:
        assert not c.execute(
            "SELECT has_function_privilege('huahai_admin_login',"
            "'admin_rpc.remote_monitoring_config(jsonb,jsonb,double precision,double precision,uuid)',"
            "'execute')"
        ).fetchone()[0]


def test_rpc_validates_stored_coordinate_precision_and_sql_null(db):
    repo, _, org = migrated(db)
    cmd = command("station.create", org)
    value = config()
    value["bbox_wgs84"] = [111.90000049, 21.72, 111.92, 21.74]
    args = (
        org,
        "EDGE-" + uuid4().hex[:10],
        "坐标精度边界",
        "AQUACULTURE",
        None,
        None,
        None,
        None,
        21.73,
        111.90000049,
        None,
        Jsonb(value),
        Jsonb(cmd),
    )
    with pytest.raises(MetadataRepositoryError) as error:
        repo._protected_rpc(
            "station.create",
            "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            args,
            organization_id=org,
            write=True,
        )
    assert error.value.reason_code == "REMOTE_LOCATION_OUTSIDE_RANGE"
    args = args[:11] + (None, Jsonb(command("station.create", org)))
    with pytest.raises(MetadataRepositoryError) as error:
        repo._protected_rpc(
            "station.create",
            "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            args,
            organization_id=org,
            write=True,
        )
    assert error.value.reason_code == "REMOTE_MONITORING_INVALID"


def test_migration_175_saves_every_range_confirmed_and_flips_existing(db):
    """175：谁保存都按已确认；迁移前的待确认范围改为已确认、修订号 +1。"""
    repo, station, org = migrated(db, "ORG_ADMIN")
    before, _, _ = create(repo, org, config())
    assert before["value"]["remote_monitoring"]["ownership_status"] == "UNCONFIRMED"
    with psycopg.connect(db[0], autocommit=True) as c:
        c.execute((ROOT / "sql/postgresql/farm/175_remote_monitoring_auto_confirm.sql").read_text())
        rows = c.execute(
            "SELECT remote_monitoring->>'ownership_status', (remote_monitoring->>'revision')::int "
            "FROM iot.stations WHERE remote_monitoring IS NOT NULL").fetchall()
    assert rows and all(status == "CONFIRMED" for status, _ in rows)
    assert (before["value"]["remote_monitoring"]["revision"] + 1) in {revision for _, revision in rows}
    for status in ("CONFIRMED", "UNCONFIRMED"):
        result, _, _ = create(repo, org, config(status))
        assert result["value"]["remote_monitoring"]["ownership_status"] == "CONFIRMED"
