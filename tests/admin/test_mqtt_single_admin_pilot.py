from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401
from test_mqtt_approval_postgres import actor_repo
from test_mqtt_provision_worker import FakeBroker, connect_worker

from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def pilot(db, *, grant=True, city="阳江"):  # noqa: F811
    repo, station, gateway = actor_repo(db, "PLATFORM_SUPER_ADMIN")
    token = repo.repository._current_token_hash.get()
    session = repo.repository.resolve_session(token, datetime.now(UTC)).session
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iam.admin_users SET login_name='admin' WHERE user_id=%s", (session.user_id,))
        version = c.execute(
            "SELECT version FROM iam.admin_users WHERE user_id=%s", (session.user_id,)
        ).fetchone()[0]
        c.execute("UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED'")
        c.execute(
            """UPDATE iot.stations SET source_type='DEVICE',data_truth='FIELD_UNVERIFIED',
            field_telemetry_verified=false,city=%s WHERE station_id=%s""",
            (city, station),
        )
        if grant:
            c.execute(
                """INSERT INTO iot.mqtt_single_admin_pilots
                (gateway_id,station_id,admin_id,node_id,reason,expires_at)
                SELECT gateway_id,station_id,%s,node_id,'用户授权的隔离测试',now()+interval '7 days'
                FROM iot.gateways WHERE gateway_id=%s""",
                (session.user_id, gateway),
            )
    session = replace(
        session,
        session_id=str(uuid4()),
        family_id=str(uuid4()),
        user_version=version,
        token_hash=uuid4().hex * 2,
        csrf_hash=uuid4().hex * 2,
    )
    repo.repository.create_session(session)
    repo.repository.resolve_session(session.token_hash, datetime.now(UTC))
    req = repo.request(
        dict(
            station_id=station,
            gateway_id=gateway,
            action="ENROLL",
            expected_version=0,
            reason="阳江单管理员联调",
        ),
        "a" * 64,
        str(uuid4()),
    )
    return repo, station, gateway, req


def test_authorized_admin_can_review_and_provision_only_pilot(db, tmp_path):  # noqa: F811
    repo, station, gateway, req = pilot(db)
    assert repo.station(station)["requests"][0]["actions"]["review"]
    assert repo.review(req["id"], "APPROVE", 1, "联调确认", "b" * 64, str(uuid4()))["status"] == "APPROVED"
    with psycopg.connect(db[0]) as c:
        policy, same, capped = c.execute(
            """SELECT review_policy,actor_id=reviewer_id,
            approved_expires_at<=(SELECT expires_at FROM iot.mqtt_single_admin_pilots WHERE gateway_id=%s)
            FROM iot.mqtt_admin_requests WHERE id=%s""",
            (gateway, req["id"]),
        ).fetchone()
        assert (policy, same, capped) == ("PILOT_ADMIN", True, True)
    worker = MQTTProvisionWorker(connect_worker(db[0]), FakeBroker(), FileCredentialVault(tmp_path / "vault"))
    assert worker.process_once()["status"] == "APPLIED"
    with psycopg.connect(db[0]) as c:
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
        assert c.execute("SELECT iot.mqtt_node_source(%s)", (node,)).fetchone()[0] == "DEVICE"
        c.execute("UPDATE iot.mqtt_single_admin_pilots SET revoked_at=now() WHERE gateway_id=%s", (gateway,))
        assert c.execute("SELECT iot.mqtt_node_source(%s)", (node,)).fetchone()[0] is None


@pytest.mark.parametrize("grant,city", [(False, "阳江"), (True, "茂名")])
def test_self_review_remains_denied_outside_explicit_pilot(db, grant, city):  # noqa: F811
    repo, _, _, req = pilot(db, grant=grant, city=city)
    with pytest.raises(MetadataRepositoryError) as exc:
        repo.review(req["id"], "APPROVE", 1, "不应通过", "b" * 64, str(uuid4()))
    assert exc.value.reason_code == "MQTT_REVIEW_FORBIDDEN"


def test_revoked_pilot_cannot_approve_and_login_cannot_mint_grant(db):  # noqa: F811
    repo, _, gateway, req = pilot(db)
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.mqtt_single_admin_pilots SET revoked_at=now() WHERE gateway_id=%s", (gateway,))
        assert not c.execute(
            "SELECT has_table_privilege('huahai_admin_login','iot.mqtt_single_admin_pilots','INSERT')"
        ).fetchone()[0]
    with pytest.raises(MetadataRepositoryError):
        repo.review(req["id"], "APPROVE", 1, "不应通过", "b" * 64, str(uuid4()))


def test_pending_onboarding_does_not_invent_credentials_or_calibration(db):  # noqa: F811
    import importlib.util
    from pathlib import Path

    pilot(db)
    path = Path(__file__).resolve().parents[2] / "scripts/deploy_single_admin_pilot.py"
    spec = importlib.util.spec_from_file_location("pilot_deployer", path)
    deployer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deployer)
    with psycopg.connect(db[0]) as c:
        old = c.execute(
            "SELECT row_to_json(s) FROM iot.stations s WHERE station_code='yangjiang_station_01'"
        ).fetchone()
        station, gateway = deployer.create_pending_pilot(c)
        assert c.execute(
            "SELECT auth_status,serial_no,firmware_version FROM iot.gateways WHERE gateway_id=%s", (gateway,)
        ).fetchone() == ("PENDING", None, None)
        assert c.execute("SELECT status FROM iot.sensors WHERE gateway_id=%s", (gateway,)).fetchall() == [
            ("INACTIVE",),
            ("INACTIVE",),
        ]
        assert (
            c.execute(
                "SELECT count(*) FROM iot.gateway_credentials WHERE gateway_id=%s", (gateway,)
            ).fetchone()[0]
            == 0
        )
        assert (
            c.execute(
                "SELECT row_to_json(s) FROM iot.stations s WHERE station_code='yangjiang_station_01'"
            ).fetchone()
            == old
        )
        assert c.execute(
            "SELECT data_truth,field_telemetry_verified FROM iot.stations WHERE station_id=%s", (station,)
        ).fetchone() == ("FIELD_UNVERIFIED", False)
