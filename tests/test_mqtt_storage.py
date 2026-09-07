"""Real PostgreSQL tests opt in with HUAI_MQTT_TEST_DSN (isolated DB only)."""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from huahai_iot.database import PostgresInbox
from huahai_iot.mqtt_storage import FrozenMQTTBindingResolver, MQTTStoreRejected, PostgresMQTTStore
from huahai_iot.protocol import SourceType, parse_jsonl_line


def test_receipt_limits_fail_before_connection():
    store = PostgresMQTTStore(lambda: pytest.fail("must not connect"))
    for limit in [0, 101, True, "2"]:
        with pytest.raises(ValueError):
            store.pending_receipts(limit)


@pytest.fixture
def database(request):
    dsn = os.getenv("HUAI_MQTT_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable HUAI_MQTT_TEST_DSN PostgreSQL database")
    from uuid import uuid4

    import psycopg
    from psycopg.conninfo import make_conninfo

    name = "mqtt_test_" + uuid4().hex
    lock = psycopg.connect(dsn, autocommit=True)
    request.addfinalizer(lock.close)
    lock.execute("SELECT pg_advisory_lock(8877001122)")
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("""DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles
            WHERE rolname='huahai_runtime') THEN CREATE ROLE huahai_runtime NOLOGIN;
            END IF; END $$""")
        connection.execute(f"CREATE DATABASE {name}")

    def cleanup():
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(f"DROP DATABASE {name} WITH (FORCE)")

    request.addfinalizer(cleanup)

    def factory():
        return psycopg.connect(make_conninfo(dsn, dbname=name))

    root = Path(__file__).parents[1]
    with factory() as connection:
        paths = [root / "sql/postgresql/001_schema.sql", root / "sql/postgresql/002_demo_seed.sql"]
        paths.extend(
            path
            for path in sorted((root / "sql/postgresql/migrations").glob("*.sql"))
            if not path.name.endswith("_rollback.sql")
        )
        for path in paths:
            connection.execute(
                "\n".join(
                    line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\")
                )
            )
        for path in sorted((root / "sql/postgresql/mqtt").glob("*.sql")):
            connection.execute(path.read_text())
        connection.execute("""UPDATE iot.gateways SET node_id='mqtt-node'
            WHERE gateway_id='00000000-0000-0000-0000-000000000101';
            UPDATE iot.stations SET station_code='mqtt-test'
            WHERE station_id='00000000-0000-0000-0000-000000000015';
            INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,
            credential_version,status,sync_status,expires_at)
            VALUES('00000000-0000-0000-0000-000000000101','mqtt-node',
            'mqtt-user','mqtt-client',1,'ACTIVE','SYNCED',now()+interval '1 day');""")
    lock.execute("SELECT pg_advisory_unlock(8877001122)")
    yield factory


def envelope(message_id="sample-1", value=6.8):
    import time

    payload = dict(
        code=41206,
        type="json",
        data=dict(node_id="mqtt-node", timestamp=int(time.time()) // 100 * 100, value=value),
    )
    raw = json.dumps(payload)
    return SimpleNamespace(
        node_id="mqtt-node",
        message_id=message_id,
        payload_hash=hashlib.sha256(raw.encode()).hexdigest(),
        message=parse_jsonl_line(raw + "\n", source_type=SourceType.TEST_GENERATOR),
    )


TOPIC = "huahai/v1/devices/mqtt-node/telemetry"


def test_atomic_inbox_snapshot_and_worker_receipts(database):
    def mqtt_factory():
        connection = database()
        connection.execute("SET ROLE huahai_mqtt")
        return connection

    store = PostgresMQTTStore(mqtt_factory)
    env = envelope()
    assert store.accept(env, TOPIC)["status"] == "QUEUED"
    assert store.accept(env, TOPIC)["duplicate"]
    assert store.accept(envelope("sample-2"), TOPIC)["duplicate"]

    # Existing worker role can fire security-definer trigger without outbox grants.
    def worker_factory():
        connection = database()
        connection.execute("SET ROLE huahai_worker")
        connection.execute("SET huahai.mqtt_worker='on'")
        return connection

    import psycopg

    with pytest.raises(psycopg.errors.RaiseException, match="snapshot-aware"):
        PostgresInbox(database).claim(limit=1, lease_seconds=30)
    claim = PostgresInbox(worker_factory).claim(limit=1, lease_seconds=30)[0]
    PostgresInbox(worker_factory).mark_processed(claim)
    pending = store.pending_receipts()
    assert sorted(r["payload"]["status"] for r in pending) == ["QUEUED", "QUEUED", "STORED", "STORED"]
    assert store.accept(env, TOPIC)["status"] == "STORED"
    for receipt in store.pending_receipts():
        store.mark_receipt_sent(receipt["outbox_id"], receipt["generation"])
    assert store.pending_receipts() == []
    with database() as connection:
        connection.execute("UPDATE iot.stations SET station_code='renamed' WHERE station_code='mqtt-test'")
    resolver = FrozenMQTTBindingResolver(database, lambda _: pytest.fail("must use snapshot"))
    assert resolver(env.message).station_code == "mqtt-test"


def test_conflicts_revoke_and_audit(database):
    store = PostgresMQTTStore(database)
    store.accept(envelope(), TOPIC)
    for candidate, reason in [
        (envelope(value=7), "MESSAGE_ID_CONFLICT"),
        (envelope("other", 7), "OBSERVATION_CONFLICT"),
    ]:
        with pytest.raises(MQTTStoreRejected, match=reason):
            store.accept(candidate, TOPIC)
    with database() as connection:
        connection.execute("UPDATE iot.mqtt_identities SET status='REVOKED'")
    with pytest.raises(MQTTStoreRejected, match="IDENTITY_OR_BINDING_INVALID"):
        store.accept(envelope(), TOPIC)
    store.reject(TOPIC, b"password=never-retain", "secret=bad")
    with database() as connection:
        reason = connection.execute("SELECT reason_code FROM iot.mqtt_rejections").fetchone()[0]
        assert reason == "INVALID_MESSAGE"
        assert connection.execute("SELECT count(*) FROM iot.mqtt_received").fetchone()[0] == 1


def test_preexisting_nonmqtt_binding_cannot_be_adopted(database):
    env = envelope()
    PostgresInbox(database).enqueue(env.message)
    with pytest.raises(MQTTStoreRejected, match="OBSERVATION_BINDING_CONFLICT"):
        PostgresMQTTStore(database).accept(env, TOPIC)
    with database() as connection:
        assert connection.execute("SELECT count(*) FROM iot.mqtt_bindings").fetchone()[0] == 0


def test_concurrent_duplicate_delivery(database):
    from concurrent.futures import ThreadPoolExecutor

    env = envelope()
    store = PostgresMQTTStore(database)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: store.accept(env, TOPIC), range(8)))
    assert sum(not result["duplicate"] for result in results) == 1
    with database() as connection:
        assert connection.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM iot.mqtt_received").fetchone()[0] == 1


def test_transaction_rollback_if_receipt_insert_fails(database):
    class FailingStore(PostgresMQTTStore):
        @staticmethod
        def _receipt(*args):
            raise RuntimeError("injected outbox failure")

    with pytest.raises(RuntimeError, match="injected"):
        FailingStore(database).accept(envelope(), TOPIC)
    with database() as connection:
        for table in ["ingest_messages", "mqtt_bindings", "mqtt_received", "mqtt_receipts"]:
            assert connection.execute(f"SELECT count(*) FROM iot.{table}").fetchone()[0] == 0


def test_trusted_rejection_receipt_and_conflict_suppression(database):
    store = PostgresMQTTStore(database)
    env = envelope()
    store.reject(TOPIC, b"bad-data", "CALIBRATION_INVALID", envelope=env)
    receipt = store.pending_receipts()[0]
    assert receipt["payload"]["status"] == "REJECTED"
    assert receipt["payload"]["rejected_payload_hash"] == env.payload_hash
    assert store.pending_receipts()[0]["topic"].endswith("/receipts")
    store.mark_receipt_sent(receipt["outbox_id"], receipt["generation"])
    assert store.accept(env, TOPIC)["status"] == "REJECTED"
    receipt = store.pending_receipts()[0]
    store.mark_receipt_sent(receipt["outbox_id"], receipt["generation"])
    with pytest.raises(MQTTStoreRejected, match="MESSAGE_ID_CONFLICT"):
        store.accept(envelope(value=7), TOPIC)
    store.accept(envelope("accepted-1"), TOPIC)
    conflict = envelope("accepted-1", value=9)
    store.reject(TOPIC, b"conflict", "MESSAGE_ID_CONFLICT", envelope=conflict)
    assert [r["payload"]["status"] for r in store.pending_receipts()] == ["QUEUED"]
    with database() as connection:
        connection.execute("UPDATE iot.mqtt_identities SET status='REVOKED'")
    store.reject(TOPIC, b"bad", "IDENTITY_OR_BINDING_INVALID", envelope=envelope("other"))
    assert len(store.pending_receipts()) == 1


def test_metadata_lock_grants_cannot_mutate_identity(database):
    import psycopg

    with pytest.raises(psycopg.Error), database() as connection:
        connection.execute("SET ROLE huahai_mqtt")
        connection.execute("UPDATE iot.gateways SET gateway_id=gen_random_uuid() WHERE node_id='mqtt-node'")
    with pytest.raises(psycopg.Error), database() as connection:
        connection.execute("SET ROLE huahai_mqtt")
        connection.execute("UPDATE iot.mqtt_identities SET gateway_id=gen_random_uuid()")


def test_test_only_station_guard(database):
    with database() as connection:
        connection.execute("""UPDATE iot.stations SET data_truth='FIELD_UNVERIFIED',
            source_type='ADMIN_MANAGED' WHERE station_code='mqtt-test'""")
    with pytest.raises(MQTTStoreRejected, match="IDENTITY_OR_BINDING_INVALID"):
        PostgresMQTTStore(database).accept(envelope(), TOPIC)


def test_revoked_calibration_rejects_even_if_projection_still_current(database):
    with database() as connection:
        connection.execute("""UPDATE iot.sensor_calibrations SET revoked_at=now(),revoke_reason='test'
            WHERE sensor_id IN (SELECT s.sensor_id FROM iot.sensors s JOIN iot.gateways g USING(gateway_id)
            WHERE g.node_id='mqtt-node' AND s.metric_code=41206)""")
    with pytest.raises(MQTTStoreRejected, match="IDENTITY_OR_BINDING_INVALID"):
        PostgresMQTTStore(database).accept(envelope(), TOPIC)
