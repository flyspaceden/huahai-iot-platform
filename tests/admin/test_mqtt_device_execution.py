import json
import time
from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401
from test_mqtt_device_requests import actors_and_field_base
from test_mqtt_provision_worker import FakeBroker, connect_worker

from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot.mqtt_storage import MQTTStoreRejected, PostgresMQTTStore


def enrolled(db, tmp_path, broker=None):  # noqa: F811
    applicant, reviewer, station, gateway = actors_and_field_base(db)
    payload = dict(
        station_id=station,
        gateway_id=gateway,
        action="ENROLL",
        expected_version=0,
        reason="isolated DEVICE integration fixture",
    )
    req = applicant.request(payload, "a" * 64, str(uuid4()))
    reviewer.review(req["id"], "APPROVE", 1, "fixture approval", "b" * 64, str(uuid4()))
    broker = broker if broker is not None else FakeBroker()
    worker = MQTTProvisionWorker(connect_worker(db[0]), broker, FileCredentialVault(tmp_path / "vault"))
    assert worker.process_once() == {"request_id": req["id"], "status": "APPLIED"}
    with psycopg.connect(db[0]) as c:
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
        assert c.execute("SELECT source_policy,status,sync_status FROM iot.mqtt_identities").fetchone() == (
            "DEVICE",
            "ACTIVE",
            "SYNCED",
        )
        assert c.execute("SELECT count(*) FROM iot.mqtt_device_admissions").fetchone()[0] == 1
    return applicant, reviewer, station, gateway, node, broker, worker


def test_device_worker_real_broker(db, tmp_path):  # noqa: F811
    import os
    import secrets
    import sys
    from pathlib import Path

    if os.getenv("HUAI_MQTT_BROKER_TEST") != "1":
        pytest.skip("requires isolated Docker Broker")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from test_mqtt_broker import Client, main

    from huahai_iot.mqtt_identity import DynamicSecurityBroker

    def hook(port, ca, **kwargs):
        control = kwargs["control"]
        password = secrets.token_urlsafe(32)
        control(
            {
                "command": "createRole",
                "rolename": "field-provision",
                "acls": [
                    {"acltype": "publishClientSend", "topic": "$CONTROL/dynamic-security/v1", "allow": True},
                    {
                        "acltype": "publishClientReceive",
                        "topic": "$CONTROL/dynamic-security/v1/response",
                        "allow": True,
                    },
                    {
                        "acltype": "subscribeLiteral",
                        "topic": "$CONTROL/dynamic-security/v1/response",
                        "allow": True,
                    },
                ],
            }
        )
        control(
            {
                "command": "createClient",
                "username": "field-provision",
                "clientid": "field-provision",
                "password": password,
                "roles": [{"rolename": "field-provision"}],
            }
        )
        broker = DynamicSecurityBroker("localhost", port, ca, "field-provision", password, "field-provision")
        client = None
        try:
            _, _, _, gateway, node, _, _ = enrolled(db, tmp_path, broker)
            with psycopg.connect(db[0]) as c:
                user, cid, request = c.execute(
                    "SELECT username,client_id,approval_id FROM iot.mqtt_identities WHERE gateway_id=%s",
                    (gateway,),
                ).fetchone()
            credential = json.loads((tmp_path / "vault" / (str(request) + ".json")).read_text())["credential"]
            client = Client(port, ca, user, credential, cid)
            assert client.reason == 0
            # MQTT5 may return 0x10 (accepted, no matching subscribers).
            assert client.publish("huahai/v1/devices/" + node + "/telemetry", "{}") in (0, 16)
            assert client.publish("huahai/v1/devices/unauthorized/telemetry", "{}") == 135
            assert client.subscribe("huahai/#") == [135]
        finally:
            if client is not None:
                client.close()
            broker.close()

    main(hook)


@pytest.mark.parametrize("real_td", [False, True])
def test_device_approval_execution_and_rls_inbox(db, tmp_path, real_td):  # noqa: F811
    import os

    if real_td and not os.getenv("HUAI_ED1_TEST_TD_URL"):
        pytest.skip("requires isolated loopback TDengine")
    _, _, _, gateway, node, broker, _ = enrolled(db, tmp_path)
    with psycopg.connect(db[0]) as c:
        sensor, code = c.execute(
            "SELECT sensor_id,metric_code FROM iot.sensors WHERE gateway_id=%s ORDER BY metric_code LIMIT 1",
            (gateway,),
        ).fetchone()
        change = c.execute(
            """INSERT INTO iam.change_requests(action,object_type,object_id,payload,
            payload_hash,scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
            SELECT 'sensor:calibrate','sensor',%s,'{}',repeat('a',64),repeat('b',64),repeat('c',64),
            '{"required_approvals":1}',now()+interval '1 day',actor_id,reviewer_id
            FROM iot.mqtt_admin_requests LIMIT 1 RETURNING request_id""",
            (str(sensor),),
        ).fetchone()[0]
        c.execute(
            """INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,
            calibrated_by,calibrated_at,valid_from,due_at,source_type,quality_status,evidence_hash,change_request_id)
            VALUES(%s,100,'device-test','{}','isolated fixture',now(),now(),now()+interval '1 day',
            'LAB','VERIFIED',repeat('a',64),%s)""",
            (sensor, change),
        )
        c.execute(
            "UPDATE iot.sensors SET calibration_version='device-test',"
            "calibration_due_at=now()+interval '1 day' WHERE sensor_id=%s",
            (sensor,),
        )

    def connection():
        c = psycopg.connect(db[0])
        c.execute("SET ROLE huahai_mqtt")
        return c

    store = PostgresMQTTStore(connection, allow_device=True)
    raw = json.dumps(
        {
            "schema": "HH-MQTT-v1",
            "message_id": "field-1",
            "payload": {
                "code": code,
                "type": "json",
                "data": {"node_id": node, "timestamp": int(time.time()), "value": 25},
            },
        }
    ).encode()
    topic = "huahai/v1/devices/" + node + "/telemetry"
    with pytest.raises(MQTTStoreRejected, match="DEVICE_INGRESS_DISABLED"):
        PostgresMQTTStore(connection).accept_raw(topic, raw)
    assert store.accept_raw(topic, raw)["status"] == "QUEUED"
    assert store.accept_raw(topic, raw)["duplicate"]
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT source_type FROM iot.ingest_messages").fetchall() == [("DEVICE",)]
    assert "enableClient" in broker.commands
    if real_td:
        import base64
        import urllib.parse
        import urllib.request
        from pathlib import Path

        from huahai_iot.database import PostgresInbox, TDengineRestQuery, TDengineRestWriter
        from huahai_iot.mqtt_storage import FrozenMQTTBindingResolver
        from huahai_iot.worker import TelemetryWorker

        endpoint = os.environ["HUAI_ED1_TEST_TD_URL"]
        assert urllib.parse.urlsplit(endpoint).hostname == "127.0.0.1"

        # Factory credential of this fresh, isolated test container only.
        def sql(statement):
            req = urllib.request.Request(
                endpoint + "/rest/sql",
                data=statement.encode(),
                headers={"Authorization": "Basic " + base64.b64encode(b"root:taosdata").decode()},
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                result = json.load(response)
            assert result["code"] == 0, result.get("desc")
            return result

        name = "ed1_test_" + uuid4().hex
        sql("CREATE DATABASE " + name + " PRECISION 'ms' BUFFER 16")
        try:
            ddl = (
                (Path(__file__).resolve().parents[2] / "sql/tdengine/001_schema.sql")
                .read_text()
                .splitlines()[2]
            )
            sql(ddl.replace("telemetry_numeric", name + ".telemetry_numeric"))

            def worker_connection():
                c = psycopg.connect(db[0])
                c.execute("SET ROLE huahai_worker")
                c.execute("SET huahai.mqtt_worker='on'")
                return c

            writer = TDengineRestWriter(endpoint, auth=("root", "taosdata"), database=name)
            resolver = FrozenMQTTBindingResolver(worker_connection, lambda _: pytest.fail("missing snapshot"))
            worker = TelemetryWorker(PostgresInbox(worker_connection), writer, resolver)
            assert worker.process_once().processed == 1
            with psycopg.connect(db[0]) as c:
                station_code = c.execute(
                    "SELECT station_code FROM iot.stations s JOIN iot.gateways g USING(station_id) "
                    "WHERE g.gateway_id=%s",
                    (gateway,),
                ).fetchone()[0]
            rows = TDengineRestQuery(endpoint, auth=("root", "taosdata"), database=name).latest(station_code)
            assert len(rows) == 1 and rows[0].value == 25
            assert rows[0].source_type == "DEVICE"
            assert store.accept_raw(topic, raw)["status"] == "STORED"
        finally:
            sql("DROP DATABASE " + name)


def test_device_rotate_revoke(db, tmp_path):  # noqa: F811
    applicant, reviewer, station, gateway, node, broker, worker = enrolled(db, tmp_path)
    for action, version, key in [("ROTATE", 1, "c"), ("REVOKE", 1, "e")]:
        req = applicant.request(
            dict(
                station_id=station,
                gateway_id=gateway,
                action=action,
                expected_version=version,
                reason="fixture lifecycle",
            ),
            key * 64,
            str(uuid4()),
        )
        reviewer.review(req["id"], "APPROVE", 1, "fixture approval", chr(ord(key) + 1) * 64, str(uuid4()))
        assert worker.process_once()["status"] == ("FAILED" if action == "ROTATE" else "APPLIED")
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT iot.mqtt_node_source(%s)", (node,)).fetchone()[0] is None
        assert c.execute("SELECT count(*) FROM iot.mqtt_device_admissions").fetchone()[0] == 1
    assert all(client["disabled"] for client in broker.clients.values())
    with pytest.raises(MQTTStoreRejected):
        PostgresMQTTStore(lambda: psycopg.connect(db[0])).accept_raw(
            "huahai/v1/devices/" + node + "/telemetry", b"{}"
        )


def test_device_crash_before_final_approval_blocks_ingress_and_recovers(db, tmp_path):  # noqa: F811
    applicant, reviewer, station, gateway = actors_and_field_base(db)
    req = applicant.request(
        dict(
            station_id=station,
            gateway_id=gateway,
            action="ENROLL",
            expected_version=0,
            reason="failure recovery fixture",
        ),
        "a" * 64,
        str(uuid4()),
    )
    reviewer.review(req["id"], "APPROVE", 1, "fixture approval", "b" * 64, str(uuid4()))
    broker = FakeBroker()
    worker = MQTTProvisionWorker(
        connect_worker(db[0], fail_final=[False]), broker, FileCredentialVault(tmp_path / "vault")
    )
    assert worker.process_once()["status"] == "RETRY"
    with psycopg.connect(db[0]) as c:
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
        assert c.execute("SELECT iot.mqtt_node_source(%s)", (node,)).fetchone()[0] is None
        assert c.execute("SELECT count(*) FROM iot.mqtt_device_admissions").fetchone()[0] == 0
        c.execute("SET ROLE huahai_mqtt_provisioner")
        c.execute("UPDATE iot.mqtt_admin_requests SET next_attempt_at=now() WHERE id=%s", (req["id"],))
    assert worker.process_once()["status"] == "APPLIED"
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT iot.mqtt_node_source(%s)", (node,)).fetchone()[0] == "DEVICE"
        assert c.execute("SELECT count(*) FROM iot.mqtt_device_admissions").fetchone()[0] == 1
