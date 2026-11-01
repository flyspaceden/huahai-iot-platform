"""独占53425任务审计库：新UUID/新原件的实际HTTP、日期/发生组与历史回读。"""

import hashlib
import io
import json
import os
import stat
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
import test_photo_capture_dates as photo_fixture
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401

from huahai_iot_farm import overview
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import PERMISSION_CODES
from huahai_iot_farm.repository import PostgresFarmRepository, Tx
from huahai_iot_farm.service import FarmService

ARTIFACTS = Path(__file__).resolve().parents[2] / ".local/system-audit-20261031"


def now():
    return datetime.now(UTC).isoformat()


def checked_connections():
    if os.environ.get("HUAI_PHOTO_GROUP_PG") != "1" or not any(
        os.environ.get("HUAI_FARM_REHEARSAL_" + key + "_DSN_FILE") for key in ("OWNER", "RUNTIME")
    ):
        pytest.skip("仅Root明确给定独占窗口后运行")
    assert os.environ.get("HUAI_FARM_REHEARSAL_PORT") == "53425"
    for key in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"):
        assert not os.environ.get(key)
    assert os.environ.get("PGHOSTADDR") in {None, "127.0.0.1"}
    factories = []
    for key, role in (("OWNER", "postgres"), ("RUNTIME", "huahai_farm_runtime")):
        name = "HUAI_FARM_REHEARSAL_" + key + "_DSN_FILE"
        assert os.environ.get(name), "必须同时显式给定双DSN文件"
        path = Path(os.environ[name])
        metadata = path.lstat()
        assert stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.geteuid()
        assert stat.S_IMODE(metadata.st_mode) == 0o600
        dsn = path.read_text().strip()
        settings = conninfo_to_dict(dsn)
        assert settings.get("host") == "127.0.0.1" and settings.get("port") == "53425"
        assert settings.get("dbname") == "huahai_farm_audit_20261031_f8f0bead"
        assert settings.get("user") == role
        assert not settings.get("service") and not settings.get("options")
        assert settings.get("hostaddr") in {None, "", "127.0.0.1"}
        factory = lambda dsn=dsn: psycopg.connect(  # noqa: E731
            dsn,
            hostaddr="127.0.0.1",
            connect_timeout=3,
            application_name="photo-group-acceptance",
            row_factory=dict_row,
        )
        with factory() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            row = connection.execute(
                "SELECT current_user,session_user,current_database(),rolsuper,rolbypassrls "
                "FROM pg_roles WHERE rolname=current_user"
            ).fetchone()
            assert row["current_user"] == row["session_user"] == role
            assert row["current_database"] == "huahai_farm_audit_20261031_f8f0bead"
            if role == "huahai_farm_runtime":
                assert not row["rolsuper"] and not row["rolbypassrls"]
        factories.append(factory)
    return factories


def fingerprint(connection, organizations):
    result = {}
    for table in (
        "photo_records",
        "photo_content_revisions",
        "photo_assignment_revisions",
        "photo_batch_contexts",
        "photo_capture_date_revisions",
        "unit_group_history",
        "production_units",
        "unit_cycles",
        "business_records",
        "record_revisions",
    ):
        result[table] = connection.execute(
            f"SELECT count(*) AS n,md5(coalesce(string_agg(row_to_json(t)::text,'|' "
            f"ORDER BY row_to_json(t)::text),'')) AS digest FROM farm.{table} t "
            "WHERE organization_id=ANY(%s::uuid[])",
            (organizations,),
        ).fetchone()
    return result


@pytest.fixture(scope="module")
def audit():
    owner, runtime = checked_connections()
    with owner() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        original_companies = [
            row["organization_id"]
            for row in connection.execute(
                "SELECT organization_id FROM iot.organizations ORDER BY organization_id"
            ).fetchall()
        ]
        before = fingerprint(connection, original_companies)
    value = SimpleNamespace(owner=owner, runtime=runtime, summaries=[], companies=[])
    yield value
    with owner() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        after = fingerprint(connection, original_companies)
    assert after == before, "本轮已有公司的照片/结构/作业内容应完全不变"
    (ARTIFACTS / "photo-group-pg-results.json").write_text(
        json.dumps(
            {
                "scope": "real PostgreSQL and ASGI; synthetic LocalSession, not real MFA/WeChat/device",
                "new_companies": value.companies,
                "cases": value.summaries,
                "original_company_fingerprints_unchanged": after == before,
                "before": before,
                "after": after,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )


@pytest.fixture
def pg_scene(audit, request, monkeypatch):
    original_app = photo_fixture.create_farm_app

    def local_app(*args, **kwargs):
        kwargs["load_alert_provider_from_environment"] = False
        return original_app(*args, **kwargs)

    monkeypatch.setattr(photo_fixture, "create_farm_app", local_app)
    ids, _, _, base_clients, _, _, _ = request.getfixturevalue("isolated_scene")
    assert base_clients[0].app.state.farm_service.alert_notification_provider is None
    ids.update(owner=ids["user"], worker=ids["peer"], iam=str(uuid4()), ga2=str(uuid4()))
    audit.companies.append(ids["org"])
    with audit.owner() as connection:
        connection.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,%s,'合成最高身份','$argon2id$synthetic-only','ACTIVE','ENROLLED')",
            (ids["iam"], "photo-group-" + ids["iam"]),
        )
        connection.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'synthetic-only',now())",
            (ids["iam"], b"x" * 32),
        )
        connection.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id "
            "FROM iam.roles WHERE role_code='VIEWER'",
            (ids["iam"],),
        )
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (ids["iam"], ids["org"]),
        )
        connection.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (ids["org"], ids["iam"], ids["iam"]),
        )
        connection.execute(
            "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s",
            (ids["iam"], ids["owner"]),
        )
        connection.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,'照片第二组')",
            (ids["ga2"], ids["org"], ids["a"]),
        )
        for code in PERMISSION_CODES:
            connection.execute(
                "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
                "allowed,updated_by) SELECT %s,membership_id,%s,%s,%s FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s",
                (
                    ids["org"],
                    code,
                    code in {"photos.read", "photos.submit", "photos.correct"},
                    ids["owner"],
                    ids["org"],
                    ids["worker"],
                ),
            )
    storage = ARTIFACTS / "photo-group-pg-storage" / ids["org"]
    repo = PostgresFarmRepository(audit.runtime)
    service = FarmService(
        repo,
        private_storage_root=storage,
        local_test_mode=True,
        local_profiles={"owner": ids["owner"], "worker": ids["worker"]},
        load_alert_provider_from_environment=False,
    )
    app = install_farm_routes(FastAPI(), service=service)
    clients = {}
    prefix = "/api/iot/farm/v1"
    base = prefix + "/organizations/" + ids["org"]
    for profile in ("owner", "worker"):
        client = TestClient(app)
        response = client.post(prefix + "/auth/local-session", json={"profile": profile})
        assert response.status_code == 200
        client.headers["Authorization"] = "Bearer " + response.json()["data"]["access_token"]
        response = client.post(prefix + "/auth/company-context", json={"organization_id": ids["org"]})
        assert response.status_code == 200
        client.headers["Authorization"] = "Bearer " + response.json()["data"]["access_token"]
        clients[profile] = client

    def post(path, body, expected=201, profile="owner"):
        response = clients[profile].post(base + path, json={"client_command_id": str(uuid4()), **body})
        assert response.status_code == expected, response.text
        return response.json()["data"]

    def get(path, profile="owner"):
        response = clients[profile].get(base + path)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def unit(name="照片塘", group="ga"):
        return post(
            "/units",
            {
                "group_id": ids[group],
                "name": name,
                "unit_type": "POND",
                "code": str(uuid4()),
                "area_value": "1",
                "area_unit": "亩",
            },
        )["unit_id"]

    def stock(unit_id):
        return post(
            "/production/events",
            {
                "event_type": "STOCK",
                "occurred_at": now(),
                "unit_id": unit_id,
                "species_id": ids["species"],
                "count": "100",
            },
        )

    def photo(captured, unit_id=None, cycle_id=None, profile="owner", **metadata):
        output = io.BytesIO()
        Image.new("RGB", (5, 5), "green").save(output, format="PNG")
        raw = output.getvalue()
        response = clients[profile].post(
            base + "/media/upload-tickets",
            json={
                "client_asset_id": str(uuid4()),
                "content_type": "image/png",
                "byte_size": len(raw),
            },
        )
        assert response.status_code == 201, response.text
        ticket = response.json()["data"]
        assert (
            clients[profile]
            .put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
            .status_code
            == 200
        )
        post(
            "/media/" + ticket["asset_id"] + "/complete",
            {"sha256": hashlib.sha256(raw).hexdigest()},
            200,
            profile,
        )
        created = post(
            "/photos",
            {
                "asset_id": ticket["asset_id"],
                "capture_kind": "ALBUM",
                "capture_at": captured,
                "time_source": "USER_REPORTED" if captured else "UNKNOWN",
                **metadata,
            },
            profile=profile,
        )
        if unit_id:
            post(
                "/photos/" + created["photo_id"] + "/corrections",
                {
                    "expected_version": 1,
                    "expected_assignment_version": 1,
                    "reason": "人工明确照片归属",
                    "unit_id": unit_id,
                    **({"cycle_id": cycle_id} if cycle_id else {}),
                },
                200,
            )
        assert (storage / ticket["asset_id"]).read_bytes() == raw
        return created["photo_id"], ticket["asset_id"], raw

    def correct(photo_id, **changes):
        current = get("/photos/" + photo_id)
        return post(
            "/photos/" + photo_id + "/corrections",
            {
                "expected_version": current["current_version"],
                "reason": "主动更正实际拍摄资料",
                **changes,
            },
            200,
        )

    def sql(query, params=()):
        with audit.owner() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            return connection.execute(query, params).fetchall()

    def snapshots(photo_id):
        return {
            "content": sql(
                "SELECT * FROM farm.photo_content_revisions WHERE organization_id=%s AND photo_id=%s "
                "ORDER BY revision_id",
                (ids["org"], photo_id),
            ),
            "assignment": sql(
                "SELECT * FROM farm.photo_assignment_revisions WHERE organization_id=%s AND photo_id=%s "
                "ORDER BY assignment_version",
                (ids["org"], photo_id),
            ),
            "dates": sql(
                "SELECT * FROM farm.photo_capture_date_revisions WHERE organization_id=%s AND photo_id=%s "
                "ORDER BY date_version",
                (ids["org"], photo_id),
            ),
            "batches": sql(
                "SELECT c.* FROM farm.photo_batch_contexts c JOIN farm.photo_assignment_revisions a "
                "USING(assignment_id) WHERE a.organization_id=%s AND a.photo_id=%s "
                "ORDER BY a.assignment_version,c.batch_id",
                (ids["org"], photo_id),
            ),
        }

    value = SimpleNamespace(
        ids=ids,
        owner=audit.owner,
        runtime=audit.runtime,
        repo=repo,
        service=service,
        clients=clients,
        base=base,
        post=post,
        get=get,
        unit=unit,
        stock=stock,
        photo=photo,
        correct=correct,
        sql=sql,
        snapshots=snapshots,
        storage=storage,
        summaries=audit.summaries,
        companies=audit.companies,
    )
    yield value
    for client in [*clients.values(), *base_clients]:
        client.close()


def test_same_round_time_correction_freezes_new_group_and_new_batch_without_changing_old_rows(pg_scene):
    s = pg_scene
    pond, source = s.unit(), s.unit("混入来源塘")
    first, second = s.stock(pond), s.stock(source)
    photo_id, asset_id, raw = s.photo(now(), pond, first["cycle_id"])
    old = s.snapshots(photo_id)
    unit = s.get("/units/" + pond)
    s.post(
        "/units/" + pond + "/group-moves",
        {
            "expected_version": unit["version"],
            "group_id": s.ids["ga2"],
            "reason": "实际转由第二组管理",
        },
    )
    s.post(
        "/production/events",
        {
            "event_type": "TRANSFER",
            "occurred_at": now(),
            "source": {"cycle_id": second["cycle_id"], "unit_id": source, "count": "10"},
            "destinations": [{"cycle_id": first["cycle_id"], "unit_id": pond, "count": "10"}],
        },
    )
    changed_at = now()
    command_id = str(uuid4())
    before = s.get("/photos/" + photo_id)
    body = {
        "client_command_id": command_id,
        "expected_version": before["current_version"],
        "expected_assignment_version": before["assignment_version"],
        "reason": "按换组混入后的实际拍摄时刻更正",
        "capture_at": changed_at,
        "time_source": "USER_REPORTED",
    }
    response = s.clients["owner"].post(s.base + "/photos/" + photo_id + "/corrections", json=body)
    assert response.status_code == 200, response.text
    current = s.get("/photos/" + photo_id)
    after = s.snapshots(photo_id)
    assert current["unit_id"] == pond and current["cycle_id"] == first["cycle_id"]
    assert current["frozen_group_id"] == s.ids["ga2"] and current["group_context_basis"] == "PERIOD_FROZEN"
    assert after["assignment"][:-1] == old["assignment"]
    assert after["dates"][:-1] == old["dates"]
    assert all(row in after["content"] for row in old["content"])
    assert all(row in after["batches"] for row in old["batches"])
    latest = after["assignment"][-1]["assignment_id"]
    batches = {str(row["batch_id"]) for row in after["batches"] if row["assignment_id"] == latest}
    assert batches == {first["batch_id"], second["batch_id"]}
    day = date.fromisoformat(current["capture_local_date"])
    group_counts = [
        s.repo.run(
            UUID(s.ids["owner"]),
            UUID(s.ids["org"]),
            lambda tx, group=group: overview._photos(tx, [UUID(pond)], day, True, UUID(group))[1],
        )
        for group in (s.ids["ga"], s.ids["ga2"])
    ]
    assert [row["today_count"] for row in group_counts] == [0, 1]
    assert (s.storage / asset_id).read_bytes() == raw
    blob = s.sql(
        "SELECT sha256 FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s",
        (s.ids["org"], asset_id),
    )[0]
    assert blob["sha256"] == hashlib.sha256(raw).hexdigest()
    replay = s.clients["owner"].post(s.base + "/photos/" + photo_id + "/corrections", json=body)
    assert replay.status_code == 200 and s.snapshots(photo_id) == after
    s.summaries.append(
        {
            "case": "same-cycle-group-lineage",
            "photo_id": photo_id,
            "old_group": s.ids["ga"],
            "new_group": current["frozen_group_id"],
            "group_counts": [row["today_count"] for row in group_counts],
            "new_batches": sorted(batches),
            "original_blob_unchanged": True,
            "old_history_unchanged": True,
            "uuid_replay_no_new_history": True,
        }
    )


def assert_history_retained(old, current):
    assert current["assignment"][: len(old["assignment"])] == old["assignment"]
    assert current["dates"][: len(old["dates"])] == old["dates"]
    assert all(row in current["content"] for row in old["content"])
    assert all(row in current["batches"] for row in old["batches"])


def test_cross_round_unknown_time_and_later_new_round_preserve_pond_only_history(pg_scene):
    s = pg_scene
    pond = s.unit()
    first = s.stock(pond)
    geometry(s, pond, 120, 30)
    photo_id, asset, raw = s.photo(
        now(), latitude=30, longitude=120, coordinate_system="WGS84", accuracy_m="1"
    )
    assert s.get("/photos/" + photo_id)["method"] == "AUTO"
    old = s.snapshots(photo_id)
    s.post(
        "/production/events",
        {"event_type": "CLOSE_CYCLE", "unit_id": pond, "cycle_id": first["cycle_id"], "occurred_at": now()},
    )
    second = s.stock(pond)
    s.correct(photo_id, capture_at=now(), time_source="USER_REPORTED")
    current = s.get("/photos/" + photo_id)
    assert current["cycle_id"] == second["cycle_id"] and current["unit_id"] == pond
    assert_history_retained(old, s.snapshots(photo_id))
    s.correct(photo_id, capture_at=None, time_source="UNKNOWN")
    unknown = s.get("/photos/" + photo_id)
    assert unknown["assignment_state"] == "UNIT_ONLY" and unknown["unit_id"] == pond
    assert unknown["cycle_id"] is None and unknown["capture_local_date"] is None
    assert unknown["frozen_group_id"] is None and unknown["group_context_basis"] == "UNPROVEN"
    assert "待核对" in unknown["assignment_reason"]
    frozen = s.snapshots(photo_id)
    s.post(
        "/production/events",
        {"event_type": "CLOSE_CYCLE", "unit_id": pond, "cycle_id": second["cycle_id"], "occurred_at": now()},
    )
    third = s.stock(pond)
    assert s.snapshots(photo_id) == frozen
    assert s.get("/photos/" + photo_id)["cycle_id"] is None
    s.correct(photo_id, capture_at=now(), time_source="USER_REPORTED")
    assert s.get("/photos/" + photo_id)["cycle_id"] == third["cycle_id"]
    assert_history_retained(frozen, s.snapshots(photo_id))
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "cross-round-unknown-future",
            "photo_id": photo_id,
            "first_cycle": first["cycle_id"],
            "second_cycle": second["cycle_id"],
            "explicit_third_cycle": third["cycle_id"],
            "unknown_date_and_group": True,
            "new_round_did_not_reattach": True,
        }
    )


def test_actual_close_correction_conflict_does_not_force_a_photo_into_either_round(pg_scene):
    s = pg_scene
    pond = s.unit()
    first = s.stock(pond)
    captured = now()
    photo_id, asset, raw = s.photo(captured, pond, first["cycle_id"])
    closed = s.post(
        "/production/events",
        {"event_type": "CLOSE_CYCLE", "unit_id": pond, "cycle_id": first["cycle_id"], "occurred_at": now()},
    )
    s.stock(pond)
    original = deepcopy(s.get("/records/" + closed["record_id"])["payload"])
    overlap = now()
    changed = {**original, "client_command_id": str(uuid4()), "occurred_at": overlap}
    s.post(
        "/records/" + closed["record_id"] + "/corrections",
        {
            "expected_version": 1,
            "reason": "实际结束时间与下一轮发生重叠",
            "production": changed,
        },
        200,
    )
    old = s.snapshots(photo_id)
    s.correct(photo_id, capture_at=overlap, time_source="USER_REPORTED")
    pending = s.get("/photos/" + photo_id)
    assert pending["assignment_state"] == "UNIT_ONLY" and pending["unit_id"] == pond
    assert pending["cycle_id"] is None and "冲突" in pending["assignment_reason"]
    assert_history_retained(old, s.snapshots(photo_id))
    restored = {**original, "client_command_id": str(uuid4())}
    s.post(
        "/records/" + closed["record_id"] + "/corrections",
        {
            "expected_version": 2,
            "reason": "核对后恢复正确结束时间",
            "production": restored,
        },
        200,
    )
    assert s.get("/photos/" + photo_id)["assignment_state"] == "UNIT_ONLY"
    s.correct(photo_id, capture_at=captured, time_source="USER_REPORTED")
    assert s.get("/photos/" + photo_id)["cycle_id"] == first["cycle_id"]
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "actual-production-date-conflict",
            "photo_id": photo_id,
            "conflict_kept_pond_only": True,
            "requires_explicit_time_to_restore": True,
        }
    )


def test_base_timezone_update_and_note_keep_frozen_day_but_explicit_time_gets_new_version(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, asset, raw = s.photo(now(), pond, stocked["cycle_id"])
    original = s.get("/photos/" + photo_id)
    before = s.snapshots(photo_id)
    settings = s.get("/stations/" + s.ids["a"] + "/settings")
    response = s.clients["owner"].put(
        s.base + "/stations/" + s.ids["a"] + "/settings",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": settings["version"],
            "business_timezone": "Pacific/Honolulu",
        },
    )

    assert response.status_code == 200, response.text
    s.correct(photo_id, note="仅补充现场说明")
    unchanged = s.get("/photos/" + photo_id)
    assert (unchanged["time_zone"], unchanged["capture_local_date"], unchanged["date_version"]) == (
        original["time_zone"],
        original["capture_local_date"],
        original["date_version"],
    )
    assert s.snapshots(photo_id)["dates"] == before["dates"]
    assert s.snapshots(photo_id)["assignment"] == before["assignment"]
    changed = now()
    s.correct(photo_id, capture_at=changed, time_source="USER_REPORTED")
    current = s.get("/photos/" + photo_id)
    assert current["time_zone"] == "Pacific/Honolulu"
    assert (
        current["capture_local_date"]
        == datetime.fromisoformat(changed).astimezone(ZoneInfo("Pacific/Honolulu")).date().isoformat()
    )
    assert current["date_version"] == original["date_version"] + 1
    assert_history_retained(before, s.snapshots(photo_id))
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "timezone-and-explicit-time",
            "photo_id": photo_id,
            "old_zone": original["time_zone"],
            "new_zone": current["time_zone"],
            "note_kept_old_date_version": True,
            "new_date": current["capture_local_date"],
        }
    )


@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_same_instant_echo_after_timezone_change_does_not_change_archived_date(pg_scene, method):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    if method == "AUTO":
        geometry(s, pond, 120, 30)
        photo_id, asset, raw = s.photo(
            now(), latitude=30, longitude=120, coordinate_system="WGS84", accuracy_m="1"
        )
    else:
        photo_id, asset, raw = s.photo(now(), pond, stocked["cycle_id"])
    original = s.get("/photos/" + photo_id)
    old = s.snapshots(photo_id)
    pointers = s.sql(
        "SELECT current_assignment_id,current_capture_date_id FROM farm.photo_records "
        "WHERE organization_id=%s AND photo_id=%s",
        (s.ids["org"], photo_id),
    )
    setting = s.get("/stations/" + s.ids["a"] + "/settings")
    reply = s.clients["owner"].put(
        s.base + "/stations/" + s.ids["a"] + "/settings",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": setting["version"],
            "business_timezone": "Pacific/Honolulu",
        },
    )
    assert reply.status_code == 200, reply.text
    same_time = (
        datetime.fromisoformat(original["capture_at"]).astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
    )
    s.correct(
        photo_id,
        capture_at=same_time,
        time_source=original["time_source"],
        note="只改说明并回送原瞬间",
        category_code="FEED",
    )
    current = s.get("/photos/" + photo_id)
    assert current["current_version"] == original["current_version"] + 1
    assert current["note"] == "只改说明并回送原瞬间" and current["category_code"] == "FEED"
    assert (current["time_zone"], current["capture_local_date"], current["date_version"]) == (
        original["time_zone"],
        original["capture_local_date"],
        original["date_version"],
    )
    assert s.snapshots(photo_id)["assignment"] == old["assignment"]
    assert s.snapshots(photo_id)["dates"] == old["dates"]
    assert (
        s.sql(
            "SELECT current_assignment_id,current_capture_date_id FROM farm.photo_records "
            "WHERE organization_id=%s AND photo_id=%s",
            (s.ids["org"], photo_id),
        )
        == pointers
    )
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "same-instant-timezone-echo-" + method,
            "photo_id": photo_id,
            "assignment_and_date_pointers_unchanged": True,
            "old_zone_retained": original["time_zone"],
        }
    )


def geometry(s, pond, x, y, version=1, valid_from=None):
    return s.post(
        "/units/" + pond + "/geometry",
        {
            "expected_version": version,
            "coordinate_system": "WGS84",
            "accuracy_m": "0",
            "polygon": [
                [x - 0.01, y - 0.01],
                [x + 0.01, y - 0.01],
                [x + 0.01, y + 0.01],
                [x - 0.01, y + 0.01],
                [x - 0.01, y - 0.01],
            ],
            "source": "仅合成GPS范围，不来自塘图像素",
            "valid_from": valid_from or now(),
        },
        200,
    )


def test_actual_auto_position_and_time_change_to_b_refreezes_b_date_and_keeps_original_blob(pg_scene):
    s = pg_scene
    a, b = s.unit(), s.unit("另一基地塘", "gb")
    first, second = s.stock(a), s.stock(b)
    ga, gb = geometry(s, a, 120, 30), geometry(s, b, 113, 23)
    photo_id, asset, raw = s.photo(
        now(), latitude=30, longitude=120, coordinate_system="WGS84", accuracy_m="1"
    )
    original = s.get("/photos/" + photo_id)
    assert original["method"] == "AUTO" and original["cycle_id"] == first["cycle_id"]
    before = s.snapshots(photo_id)
    changed = now()
    s.correct(
        photo_id,
        capture_at=changed,
        time_source="USER_REPORTED",
        latitude=23,
        longitude=113,
        coordinate_system="WGS84",
        accuracy_m="1.000",
    )
    current = s.get("/photos/" + photo_id)
    assert current["unit_id"] == b and current["station_id"] == s.ids["b"]
    assert current["cycle_id"] == second["cycle_id"] and current["frozen_group_id"] == s.ids["gb"]
    after = s.snapshots(photo_id)
    assert str(after["assignment"][-1]["geometry_version_id"]) == gb["geometry_id"]
    assert str(after["assignment"][0]["geometry_version_id"]) == ga["geometry_id"]
    assert current["time_zone"] == "America/New_York"
    assert (
        current["capture_local_date"]
        == datetime.fromisoformat(changed).astimezone(ZoneInfo("America/New_York")).date().isoformat()
    )
    assert_history_retained(before, after)
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "auto-time-gps-to-correct-base",
            "photo_id": photo_id,
            "original_unit": a,
            "correct_unit": b,
            "old_zone": original["time_zone"],
            "new_zone": current["time_zone"],
            "original_blob_sha256": hashlib.sha256(raw).hexdigest(),
        }
    )


def test_metadata_assignment_cas_rejects_without_partial_history_and_legacy_omission_works(pg_scene):
    s = pg_scene
    pond = s.unit()
    s.stock(pond)
    first_geometry_at = now()
    geometry(s, pond, 120, 30, valid_from=first_geometry_at)
    photo_id, _, _ = s.photo(now(), latitude=30, longitude=120, coordinate_system="WGS84", accuracy_m="1")
    original = s.get("/photos/" + photo_id)
    geometry(s, pond, 120, 30, 2, first_geometry_at)
    # 几何入口仅重试未归档图；正常放养回调会重核已有AUTO采集证明。
    s.stock(s.unit("触发正常后台归档重试"))
    latest = s.get("/photos/" + photo_id)
    assert latest["current_version"] == original["current_version"]
    assert latest["assignment_version"] == original["assignment_version"] + 1
    frozen = s.snapshots(photo_id)
    for metadata in (
        {"capture_at": now(), "time_source": "USER_REPORTED"},
        {"latitude": 30.001, "longitude": 120, "coordinate_system": "WGS84"},
    ):
        response = s.clients["owner"].post(
            s.base + "/photos/" + photo_id + "/corrections",
            json={
                "client_command_id": str(uuid4()),
                "expected_version": latest["current_version"],
                "expected_assignment_version": original["assignment_version"],
                "reason": "旧归属快照不能覆盖新版",
                **metadata,
            },
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["reason_code"] == "VERSION_CONFLICT"
        assert s.snapshots(photo_id) == frozen
        assert s.get("/photos/" + photo_id)["current_version"] == latest["current_version"]
    s.correct(photo_id, capture_at=now(), time_source="USER_REPORTED")
    assert s.get("/photos/" + photo_id)["current_version"] == latest["current_version"] + 1
    s.summaries.append(
        {
            "case": "actual-background-assignment-and-cas",
            "photo_id": photo_id,
            "old_assignment": original["assignment_version"],
            "background_assignment": latest["assignment_version"],
            "both_metadata_rejections_left_no_rows": True,
            "legacy_omission_succeeded": True,
        }
    )


def test_photo_author_with_only_photo_actions_can_correct_time_without_production_or_rearchive(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    # 准备阶段合法指定复核人，不把它当作“最高非复核人”SQL缺陷已修复。
    reviewer = s.clients["owner"].put(
        s.base + "/reviewers", json={"client_command_id": str(uuid4()), "user_ids": [s.ids["owner"]]}
    )
    assert reviewer.status_code == 200, reviewer.text
    photo_id, _, _ = s.photo(now(), pond, stocked["cycle_id"], "worker")
    assert s.clients["worker"].get(s.base + "/units/" + pond + "/workspace").status_code == 403
    current = s.get("/photos/" + photo_id, "worker")
    response = s.clients["worker"].post(
        s.base + "/photos/" + photo_id + "/corrections",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": current["current_version"],
            "reason": "本人仅更正拍摄时刻",
            "capture_at": now(),
            "time_source": "USER_REPORTED",
        },
    )
    assert response.status_code == 200, response.text
    corrected = s.get("/photos/" + photo_id, "worker")
    assert corrected["unit_id"] == pond and corrected["cycle_id"] == stocked["cycle_id"]
    s.summaries.append(
        {
            "case": "minimal-photo-author",
            "photo_id": photo_id,
            "production_detail_denied": True,
            "time_only_correction_succeeded": True,
            "preparation": "owner explicitly appointed reviewer via actual HTTP",
        }
    )


def test_company_highest_without_reviewer_can_archive_another_author_photo(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), profile="worker")
    assert (
        s.sql(
            "SELECT count(*) AS n FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], s.ids["owner"]),
        )[0]["n"]
        == 0
    )
    assert s.repo.run(UUID(s.ids["owner"]), UUID(s.ids["org"]), lambda tx: tx.is_company_permission_owner())
    s.correct(photo_id, expected_assignment_version=1, unit_id=pond, cycle_id=stocked["cycle_id"])
    photo = s.get("/photos/" + photo_id)
    assert photo["assignment_state"] == "UNIT_CYCLE" and photo["time_zone"] == "Asia/Shanghai"
    s.summaries.append(
        {
            "case": "highest-without-reviewer",
            "photo_id": photo_id,
            "original_author_is_another_user": True,
            "archive_succeeded": True,
        }
    )


def test_platform_admin_without_farm_membership_can_archive_another_author_photo(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), profile="worker")
    user, admin = str(uuid4()), str(uuid4())
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,"
            "mfa_status) VALUES(%s,%s,'合成平台身份','$argon2id$synthetic','ACTIVE','ENROLLED')",
            (admin, "photo-platform-" + admin),
        )
        connection.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,"
            "confirmed_at) VALUES(%s,%s,'synthetic',now())",
            (admin, b"x" * 32),
        )
        connection.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
            "WHERE role_code='PLATFORM_SUPER_ADMIN'",
            (admin,),
        )
        connection.execute(
            "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) "
            "VALUES(%s,'合成平台人员',%s)",
            (user, admin),
        )
    assert (
        s.sql(
            "SELECT count(*) AS n FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], user),
        )[0]["n"]
        == 0
    )
    s.service.local_profiles["platform"] = user
    client = TestClient(s.clients["owner"].app)
    s.clients["platform"] = client
    prefix = "/api/iot/farm/v1"
    login = client.post(prefix + "/auth/local-session", json={"profile": "platform"})
    assert login.status_code == 200
    client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
    selected = client.post(prefix + "/auth/company-context", json={"organization_id": s.ids["org"]})
    assert selected.status_code == 200
    client.headers["Authorization"] = "Bearer " + selected.json()["data"]["access_token"]
    response = client.post(
        s.base + "/photos/" + photo_id + "/corrections",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "expected_assignment_version": 1,
            "unit_id": pond,
            "cycle_id": stocked["cycle_id"],
            "reason": "平台最高合法处理公司照片",
        },
    )
    assert response.status_code == 200, response.text
    assert s.get("/photos/" + photo_id)["assignment_state"] == "UNIT_CYCLE"
    s.summaries.append(
        {
            "case": "platform-without-membership",
            "photo_id": photo_id,
            "physical_farm_membership_absent": True,
            "archive_succeeded": True,
        }
    )


def direct_freeze_denial(s, photo_id, actor, before_freeze=None, caller=None, qualified=False):
    """绕过HTTP上层，构造同事务CORRECT供日期函数独立验权；全部强制回滚。"""
    old_rows = s.snapshots(photo_id)
    photo_record = s.sql(
        "SELECT record_id FROM farm.photo_records WHERE organization_id=%s AND photo_id=%s",
        (s.ids["org"], photo_id),
    )[0]["record_id"]
    with s.runtime() as connection:
        try:
            connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            connection.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                (actor, s.ids["org"]),
            )
            tx = Tx(connection, UUID(actor), UUID(s.ids["org"]))
            old = tx.record(photo_record, True)
            photo = tx.photo(UUID(photo_id))
            tx.require("photos.correct")
            record, revision = tx.new_revision(
                "PHOTO",
                old["occurred_at"],
                {"probe": "rollback-only"},
                record_id=photo_record,
                old=old,
                operation="CORRECT",
                reason="仅回滚事务验证日期函数边界",
            )
            tx.insert(
                "photo_content_revisions",
                {
                    "revision_id": revision["revision_id"],
                    "organization_id": tx.org,
                    "photo_id": UUID(photo_id),
                    "category_code": photo["category_code"],
                    "note": photo["note"],
                    "effective_capture_at": photo["capture_at"],
                    "time_basis": photo["time_source"],
                    "location_override": Jsonb(photo["location_override"])
                    if photo.get("location_override")
                    else None,
                },
            )
            tx.finish(record, revision)
            if before_freeze:
                before_freeze(connection, tx)
            if caller:
                connection.execute("SELECT set_config('farm.actor_id',%s,true)", (caller,))
            header = connection.execute(
                "SELECT r.operation,r.submitted_by,r.xmin=pg_current_xact_id()::xid AS same_xid "
                "FROM farm.business_records b JOIN farm.record_revisions r "
                "ON r.revision_id=b.current_revision_id "
                "WHERE b.organization_id=%s AND b.record_id=%s",
                (s.ids["org"], photo_record),
            ).fetchone()
            assert header["operation"] == "CORRECT" and header["same_xid"]
            assert str(header["submitted_by"]) == actor
            if caller:
                assert caller != actor
            allowed = connection.execute("SELECT farm.current_actor_is_company_permission_owner() AS allowed")
            assert allowed.fetchone()["allowed"] is qualified
            with pytest.raises(psycopg.errors.RaiseException) as denied:
                connection.execute(
                    "SELECT farm.freeze_photo_capture_date(%s,'EXPLICIT_CORRECTION')", (photo_id,)
                )
            assert denied.value.diag.message_primary == "HUAI_REASON:SCOPE_FORBIDDEN"
        finally:
            connection.rollback()
    assert s.snapshots(photo_id) == old_rows


@pytest.mark.parametrize("override", [False, True])
def test_direct_date_function_rejects_non_author_photo_editor_even_with_ordinary_permission_override(
    pg_scene,
    override,
):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), pond, stocked["cycle_id"])

    def change(connection, tx):
        if override:
            connection.execute(
                "UPDATE farm.member_permission_overrides p SET allowed=true "
                "FROM farm.company_memberships m WHERE p.membership_id=m.membership_id "
                "AND m.organization_id=%s AND m.user_id=%s AND p.permission_code='members.permission_manage'",
                (s.ids["org"], s.ids["worker"]),
            )
            connection.execute("SELECT set_config('farm.platform_super_admin','true',true)")
        assert "members.permission_manage" not in tx.permissions()

    direct_freeze_denial(s, photo_id, s.ids["worker"], before_freeze=change)
    s.summaries.append(
        {
            "case": "direct-editor-override-" + str(override),
            "photo_id": photo_id,
            "current_correction_same_xid_reached_sql_guard": True,
            "all_probe_rows_rolled_back": True,
        }
    )


def test_direct_date_function_rejects_company_highest_after_non_platform_membership_suspension(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), pond, stocked["cycle_id"])

    def suspend(connection, _tx):
        result = connection.execute(
            "UPDATE farm.company_memberships SET status='SUSPENDED',version=version+1 "
            "WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], s.ids["owner"]),
        )
        assert result.rowcount == 1

    direct_freeze_denial(s, photo_id, s.ids["owner"], before_freeze=suspend)
    s.summaries.append(
        {
            "case": "direct-suspended-company-highest",
            "photo_id": photo_id,
            "cached_highest_cannot_bypass_current_member_gate": True,
            "suspension_rolled_back": True,
        }
    )


def test_direct_date_function_rejects_person_highest_only_in_another_company(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), pond, stocked["cycle_id"])
    foreign_company, admin = str(uuid4()), str(uuid4())
    s.companies.append(foreign_company)
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'仅新建的另一合成公司')",
            (foreign_company,),
        )
        connection.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (foreign_company,)
        )
        connection.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,"
            "mfa_status) VALUES(%s,%s,'仅他公司最高','$argon2id$synthetic','ACTIVE','ENROLLED')",
            (admin, "photo-foreign-" + admin),
        )
        connection.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'synthetic',now())",
            (admin, b"x" * 32),
        )
        connection.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
            "WHERE role_code='VIEWER'",
            (admin,),
        )
        connection.execute(
            "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s",
            (admin, s.ids["worker"]),
        )
        connection.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','ALL_COMPANY')",
            (foreign_company, s.ids["worker"]),
        )
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (admin, foreign_company),
        )
        connection.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (foreign_company, admin, admin),
        )

    def check_foreign(connection, _tx):
        connection.execute("SELECT set_config('farm.organization_id',%s,true)", (foreign_company,))
        assert connection.execute(
            "SELECT farm.current_actor_is_company_permission_owner() AS allowed"
        ).fetchone()["allowed"]
        connection.execute("SELECT set_config('farm.organization_id',%s,true)", (s.ids["org"],))

    direct_freeze_denial(s, photo_id, s.ids["worker"], before_freeze=check_foreign)
    s.summaries.append(
        {
            "case": "direct-highest-in-another-company",
            "photo_id": photo_id,
            "other_company_qualification_proven": True,
            "target_company_rejected": True,
        }
    )


def test_direct_date_function_rejects_highest_when_current_correction_was_submitted_by_another_actor(
    pg_scene,
):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), pond, stocked["cycle_id"], "worker")
    direct_freeze_denial(s, photo_id, s.ids["worker"], caller=s.ids["owner"], qualified=True)
    s.summaries.append(
        {
            "case": "direct-submitter-mismatch",
            "photo_id": photo_id,
            "highest_true_and_same_xid_but_submitter_mismatch_rejected": True,
        }
    )


def test_direct_date_function_rejects_highest_reusing_a_committed_old_correction_transaction(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, _, _ = s.photo(now(), pond, stocked["cycle_id"])
    before = s.snapshots(photo_id)
    with s.runtime() as connection:
        try:
            connection.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                (s.ids["owner"], s.ids["org"]),
            )
            check = connection.execute(
                "SELECT r.operation='CORRECT' AS correction,r.submitted_by=%s AS same_submitter,"
                "r.xmin<>pg_current_xact_id()::xid AS old_xid FROM farm.photo_records p "
                "JOIN farm.business_records b USING(record_id) JOIN farm.record_revisions r "
                "ON r.revision_id=b.current_revision_id WHERE p.organization_id=%s AND p.photo_id=%s",
                (s.ids["owner"], s.ids["org"], photo_id),
            ).fetchone()
            assert check == {"correction": True, "same_submitter": True, "old_xid": True}
            assert connection.execute(
                "SELECT farm.current_actor_is_company_permission_owner() AS allowed"
            ).fetchone()["allowed"]
            with pytest.raises(psycopg.errors.RaiseException) as denied:
                connection.execute(
                    "SELECT farm.freeze_photo_capture_date(%s,'EXPLICIT_CORRECTION')", (photo_id,)
                )
            assert denied.value.diag.message_primary == "HUAI_REASON:SCOPE_FORBIDDEN"
        finally:
            connection.rollback()
    assert s.snapshots(photo_id) == before
    s.summaries.append(
        {
            "case": "direct-old-transaction",
            "photo_id": photo_id,
            "highest_and_same_submitter_but_old_xid_rejected": True,
        }
    )


def test_legacy_original_explicit_rearchive_confirmation_still_builds_its_first_date_basis(pg_scene, request):
    # 原旧测试原样运行；最后同时显式选塘/轮，changes_assignment仍应允许确认日期。
    scene = request.getfixturevalue("isolated_scene")
    photo_fixture.test_legacy_photo_is_not_backfilled_and_explicit_time_confirmation_is_a_new_basis(scene)
    pg_scene.summaries.append(
        {"case": "legacy-original-explicit-rearchive", "original_test_ran_unchanged": True}
    )


def test_original_actual_time_correction_case_keeps_precision_date_history_and_idempotency(pg_scene, request):
    scene = request.getfixturevalue("isolated_scene")
    photo_fixture.test_capture_day_freezes_and_only_explicit_correction_versions_it(scene)
    pg_scene.summaries.append(
        {
            "case": "original-real-time-correction",
            "original_time_precision_and_history_assertions_retained": True,
        }
    )


def test_equivalent_reliable_label_echo_on_manual_pond_only_updates_content_without_refreezing(pg_scene):
    s = pg_scene
    pond = s.unit("可靠来源标签归塘照片，无养殖轮次")
    photo_id, asset, raw = s.photo(now(), unit_id=pond, time_source="EXIF")
    original = s.get("/photos/" + photo_id)
    assert original["method"] == "MANUAL" and original["assignment_state"] == "UNIT_ONLY"
    old = s.snapshots(photo_id)
    same_time = (
        datetime.fromisoformat(original["capture_at"]).astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
    )
    response = s.clients["owner"].post(
        s.base + "/photos/" + photo_id + "/corrections",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": original["current_version"],
            "reason": "仅更新说明，回送同一可靠拍摄时刻",
            "capture_at": same_time,
            "time_source": "USER_REPORTED",
            "note": "可靠来源等价标签，不重归档",
        },
    )
    assert response.status_code == 200, response.text
    current = s.get("/photos/" + photo_id)
    assert current["time_source"] == "USER_REPORTED" and current["note"] == "可靠来源等价标签，不重归档"
    assert current["current_version"] == original["current_version"] + 1
    assert s.snapshots(photo_id)["assignment"] == old["assignment"]
    assert s.snapshots(photo_id)["dates"] == old["dates"]
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "equivalent-reliable-label-on-manual-unit-only",
            "photo_id": photo_id,
            "content_only_no_assignment_or_date": True,
        }
    )


@pytest.mark.parametrize(
    "old_source,new_source", [("UNKNOWN", "USER_REPORTED"), ("USER_REPORTED", "UNKNOWN")]
)
def test_capture_time_reliability_transition_rejudges_the_manual_pond_and_keeps_raw_time(
    pg_scene, old_source, new_source
):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, asset, raw = s.photo(now(), pond, stocked["cycle_id"], time_source=old_source)
    original = s.get("/photos/" + photo_id)
    assert original["assignment_state"] == "UNIT_CYCLE" and original["time_source"] == old_source
    old = s.snapshots(photo_id)
    s.correct(photo_id, capture_at=original["capture_at"], time_source=new_source)
    current = s.get("/photos/" + photo_id)
    assert current["unit_id"] == pond and current["method"] == "MANUAL"
    assert current["capture_at"] == original["capture_at"] and current["time_source"] == new_source
    if new_source == "UNKNOWN":
        assert current["assignment_state"] == "UNIT_ONLY" and current["cycle_id"] is None
        assert "待核对" in current["assignment_reason"]
    else:
        assert current["assignment_state"] == "UNIT_CYCLE" and current["cycle_id"] == stocked["cycle_id"]
    assert current["assignment_version"] == original["assignment_version"] + 1
    assert current["date_version"] == original["date_version"] + 1
    assert_history_retained(old, s.snapshots(photo_id))
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "same-raw-time-reliability-transition",
            "photo_id": photo_id,
            "old_source": old_source,
            "new_source": new_source,
            "raw_time_preserved_and_context_rejudged": True,
        }
    )


def test_unknown_source_raw_time_change_outside_round_does_not_preserve_the_old_manual_round(pg_scene):
    s = pg_scene
    pond = s.unit()
    stocked = s.stock(pond)
    photo_id, asset, raw = s.photo(now(), pond, stocked["cycle_id"], time_source="UNKNOWN")
    original = s.get("/photos/" + photo_id)
    assert original["assignment_state"] == "UNIT_CYCLE" and original["time_source"] == "UNKNOWN"
    old = s.snapshots(photo_id)
    s.post(
        "/production/events",
        {"event_type": "CLOSE_CYCLE", "unit_id": pond, "cycle_id": stocked["cycle_id"], "occurred_at": now()},
    )
    changed_at = now()
    s.correct(photo_id, capture_at=changed_at, time_source="UNKNOWN")
    current = s.get("/photos/" + photo_id)
    assert current["assignment_state"] == "UNIT_ONLY" and current["unit_id"] == pond
    assert current["cycle_id"] is None and current["time_source"] == "UNKNOWN"
    assert datetime.fromisoformat(current["capture_at"]) == datetime.fromisoformat(changed_at)
    assert current["capture_at"] != original["capture_at"]
    assert current["assignment_version"] == original["assignment_version"] + 1
    assert_history_retained(old, s.snapshots(photo_id))
    assert (s.storage / asset).read_bytes() == raw
    s.summaries.append(
        {
            "case": "raw-unknown-time-change-outside-round",
            "photo_id": photo_id,
            "both_effective_times_unknown_but_raw_change_rejudged": True,
        }
    )
