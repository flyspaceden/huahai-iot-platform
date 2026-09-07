"""Opt-in TLS Broker + PostgreSQL + worker receipts, with fake and real TD variants."""

import importlib.util
import json
import os
import threading
import time
from pathlib import Path

import pytest
from test_mqtt_storage import database  # noqa: F401

from huahai_iot.database import PostgresInbox, TDengineRestQuery, TDengineRestWriter
from huahai_iot.mqtt_ingest import MQTTIngestRunner, create_client
from huahai_iot.mqtt_rate_limit import PostgresMQTTRateLimiter
from huahai_iot.mqtt_storage import FrozenMQTTBindingResolver, PostgresMQTTStore
from huahai_iot.worker import TelemetryWorker


@pytest.mark.parametrize("real_td", [False, True], ids=["recording-td", "real-td"])
def test_real_broker_pg_worker_receipt_loop(database, tmp_path, request, real_td):  # noqa: F811
    actual_writer = actual_query = None
    if real_td:
        import base64
        import urllib.parse
        import urllib.request
        from uuid import uuid4

        endpoint = os.getenv("HUAI_MQTT_TD_TEST_URL")
        password_file = os.getenv("HUAI_MQTT_TD_TEST_PASSWORD_FILE")
        if not endpoint or not password_file:
            pytest.skip("requires explicitly isolated loopback TDengine test instance")
        assert urllib.parse.urlsplit(endpoint).hostname in {"127.0.0.1", "localhost"}
        password = Path(password_file).read_text().strip()
        db = "mqtt_test_" + uuid4().hex

        def sql(statement):
            req = urllib.request.Request(
                endpoint + "/rest/sql",
                data=statement.encode(),
                headers={
                    "Authorization": "Basic " + base64.b64encode(("root:" + password).encode()).decode(),
                },
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                result = json.load(response)
                assert result["code"] == 0, result.get("desc")
                return result

        sql(f"CREATE DATABASE {db} PRECISION 'ms' BUFFER 16")
        request.addfinalizer(lambda: sql(f"DROP DATABASE {db}"))
        ddl = (Path(__file__).parents[1] / "sql/tdengine/001_schema.sql").read_text().splitlines()[2]
        sql(ddl.replace("telemetry_numeric", db + ".telemetry_numeric"))
        actual_writer = TDengineRestWriter(endpoint, auth=("root", password), database=db)
        actual_query = TDengineRestQuery(endpoint, auth=("root", password), database=db)
    with database() as conn:
        conn.execute("UPDATE iot.gateways SET node_id='node-a' WHERE node_id='mqtt-node'")
        conn.execute("UPDATE iot.mqtt_identities SET node_id='node-a',username='node-a',client_id='node-a'")

    def mqtt_factory():
        conn = database()
        conn.execute("SET ROLE huahai_mqtt")
        return conn

    def worker_factory():
        conn = database()
        conn.execute("SET ROLE huahai_worker")
        conn.execute("SET huahai.mqtt_worker='on'")
        return conn

    spec = importlib.util.spec_from_file_location(
        "mqtt_broker_fixture",
        Path(__file__).parents[1] / "scripts/test_mqtt_broker.py",
    )
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    writes = []

    class RecordingTDWriter:
        def write_numeric(self, message, **kwargs):
            if actual_writer is not None:
                actual_writer.write_numeric(message, **kwargs)
            writes.append((message.value, kwargs["tags"].station_code))

    def hook(port, cert_path, *, device_client, adapter_username, adapter_password, control):
        secret = tmp_path / "subscriber-token"
        secret.write_text(adapter_password)
        secret.chmod(0o600)
        client = create_client(
            host="localhost",
            port=port,
            client_id="adapter",
            username=adapter_username,
            password_file=str(secret),
            ca_file=str(cert_path),
        )
        runner = MQTTIngestRunner(
            client, PostgresMQTTStore(mqtt_factory), PostgresMQTTRateLimiter(mqtt_factory)
        )
        failures = []

        def serve():
            try:
                runner.run("localhost", port)
            except Exception as exc:
                failures.append(type(exc).__name__)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            assert runner.ready.wait(10), failures
            payload = json.dumps(
                {
                    "schema": "HH-MQTT-v1",
                    "message_id": "e2e-1",
                    "payload": {
                        "code": 41206,
                        "data": {"node_id": "node-a", "timestamp": int(time.time()), "value": 6.8},
                    },
                }
            )
            topic = "huahai/v1/devices/node-a/telemetry"
            assert device_client.publish(topic, payload) == 0

            def receipt(status):
                for _, raw in device_client.messages:
                    try:
                        r = json.loads(raw)
                        if (
                            isinstance(r, dict)
                            and r.get("message_id") == "e2e-1"
                            and r.get("status") == status
                        ):
                            return True
                    except (ValueError, UnicodeError):
                        pass
                return False

            fixture.wait(lambda: receipt("QUEUED"))
            worker = TelemetryWorker(
                PostgresInbox(worker_factory),
                RecordingTDWriter(),
                FrozenMQTTBindingResolver(worker_factory, lambda _: (_ for _ in ()).throw(AssertionError())),
            )
            assert worker.process_once().processed == 1
            fixture.wait(lambda: receipt("STORED"))
            assert writes == [(6.8, "mqtt-test")]
            if actual_query is not None:
                rows = actual_query.latest("mqtt-test")
                assert len(rows) == 1 and rows[0].value == 6.8
            assert device_client.publish(topic, payload) == 0
            time.sleep(0.3)
            with database() as conn:
                assert conn.execute("SELECT count(*) FROM iot.mqtt_received").fetchone()[0] == 1
                assert conn.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0] == 1
            assert not failures
        finally:
            runner.stopping.set()
            thread.join(10)
            assert not thread.is_alive()

    fixture.main(integration_hook=hook)
