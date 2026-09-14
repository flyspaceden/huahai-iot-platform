import json

import pytest
from test_mqtt_ingest import message
from test_mqtt_storage import database, envelope  # noqa: F401

from huahai_iot.mqtt_ingest import DurableMQTTHandler
from huahai_iot.mqtt_storage import MQTTStoreRejected, PostgresMQTTStore


def wire():
    sample = envelope()
    return json.dumps({'schema': 'HH-MQTT-v1', 'message_id': sample.message_id,
                       'payload': json.loads(sample.message.raw_json)}).encode()


def test_raw_database_admission_preserves_test_source(database):  # noqa: F811
    store = PostgresMQTTStore(database)
    raw = wire()
    result = store.accept_raw('huahai/v1/devices/mqtt-node/telemetry', raw)
    assert result['status'] == 'QUEUED'
    assert store.accept_raw('huahai/v1/devices/mqtt-node/telemetry', raw)['duplicate']
    with database() as connection:
        rows = connection.execute("SELECT DISTINCT source_type FROM iot.ingest_messages").fetchall()
        assert rows == [('TEST_GENERATOR',)]


def test_device_mode_does_not_override_disabled_test_ingress(database):  # noqa: F811
    store = PostgresMQTTStore(database, allow_device=True, allow_test=False)
    with pytest.raises(MQTTStoreRejected, match='TEST_INGRESS_DISABLED'):
        store.accept_raw('huahai/v1/devices/mqtt-node/telemetry', wire())


def test_field_promotion_is_rejected_without_approved_migration(database):  # noqa: F811
    with database() as connection:
        connection.execute("""UPDATE iot.stations SET source_type='DEVICE',data_truth='FIELD_UNVERIFIED'
            WHERE station_id='00000000-0000-0000-0000-000000000015'""")
    with pytest.raises(MQTTStoreRejected, match='SOURCE_ADMISSION_DENIED'):
        PostgresMQTTStore(database).accept_raw('huahai/v1/devices/mqtt-node/telemetry', wire())
    with database() as connection:
        assert connection.execute('SELECT count(*) FROM iot.mqtt_received').fetchone()[0] == 0


def test_actual_handler_uses_transactional_store(database):  # noqa: F811
    sample = message(topic='huahai/v1/devices/mqtt-node/telemetry', payload=wire())
    assert DurableMQTTHandler(PostgresMQTTStore(database)).process(sample)['status'] == 'QUEUED'


def test_binding_failure_keeps_correlated_rejection(database):  # noqa: F811
    with database() as connection:
        connection.execute("""UPDATE iot.sensors SET calibration_due_at=now()-interval '1 day'
            WHERE gateway_id='00000000-0000-0000-0000-000000000101'""")
    sample = message(topic='huahai/v1/devices/mqtt-node/telemetry', payload=wire())
    result = DurableMQTTHandler(PostgresMQTTStore(database)).process(sample)
    assert result['status'] == 'REJECTED'
    with database() as connection:
        receipts = connection.execute("SELECT payload FROM iot.mqtt_receipts").fetchall()
        assert len(receipts) == 1
        assert receipts[0][0]['message_id'] == 'sample-1'
        assert receipts[0][0]['status'] == 'REJECTED'


def test_accept_holds_identity_lock_until_commit(database):  # noqa: F811
    import psycopg

    class CheckingStore(PostgresMQTTStore):
        def accept(self, envelope, topic, *, _cursor=None):
            assert _cursor is not None
            with database() as other:
                other.execute("SET LOCAL lock_timeout='50ms'")
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    other.execute("""UPDATE iot.mqtt_identities SET status='REVOKED'
                        WHERE node_id='mqtt-node'""")
                other.rollback()
            return super().accept(envelope, topic, _cursor=_cursor)

    assert CheckingStore(database).accept_raw(
        'huahai/v1/devices/mqtt-node/telemetry', wire())['status'] == 'QUEUED'
