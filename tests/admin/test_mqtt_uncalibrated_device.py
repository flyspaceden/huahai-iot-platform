"""Real PostgreSQL tests; disposable fixture, never production data."""
import json
import time

import psycopg
import pytest
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401
from test_mqtt_device_execution import enrolled

from huahai_iot.mqtt_storage import PostgresMQTTStore, MQTTStoreRejected, FrozenMQTTBindingResolver
from huahai_iot.protocol import SourceType, parse_jsonl_line


def test_uncalibrated_fact_is_stored_as_suspect_with_no_fake_calibration(db, tmp_path):
    _, _, _, gateway, node, _, _ = enrolled(db, tmp_path)
    with psycopg.connect(db[0]) as connection:
        # Seed's legacy calibration is not verified DEVICE calibration.
        code = connection.execute('SELECT metric_code FROM iot.sensors WHERE gateway_id=%s '
                                  'ORDER BY metric_code LIMIT 1', (gateway,)).fetchone()[0]

    def connect():
        connection = psycopg.connect(db[0])
        connection.execute('SET ROLE huahai_mqtt')
        return connection

    body = {'code': code, 'type': 'json', 'data': {
        'node_id': node, 'timestamp': int(time.time()), 'value': 25}}
    raw = json.dumps({'schema': 'HH-MQTT-v1', 'message_id': 'uncal-1', 'payload': body}).encode()
    topic = 'huahai/v1/devices/' + node + '/telemetry'
    with pytest.raises(MQTTStoreRejected):
        PostgresMQTTStore(connect, allow_device=True).accept_raw(topic, raw)
    store = PostgresMQTTStore(connect, allow_device=True, allow_uncalibrated_device=True)
    assert store.accept_raw(topic, raw)['status'] == 'QUEUED'
    assert store.accept_raw(topic, raw)['duplicate']
    with psycopg.connect(db[0]) as connection:
        assert connection.execute('SELECT source_type,quality FROM iot.ingest_messages').fetchall() == [('DEVICE', 'SUSPECT')]
        tags, snapshot = connection.execute('SELECT tags,metric_snapshot FROM iot.mqtt_bindings').fetchone()
        assert tags['calibration_version'] is None
        assert snapshot['calibration'] is None
        assert snapshot['calibration_state'] == 'UNVERIFIED'
        assert snapshot['control_eligible'] is False
    message = parse_jsonl_line(json.dumps(body) + '\n', source_type=SourceType.DEVICE)
    resolver = FrozenMQTTBindingResolver(lambda: psycopg.connect(db[0]), lambda _: pytest.fail('snapshot missing'))
    assert resolver(message).calibration_version is None


def test_uncalibrated_option_does_not_enable_device_ingress(db, tmp_path):
    _, _, _, _, node, _, _ = enrolled(db, tmp_path)
    raw = json.dumps({'schema': 'HH-MQTT-v1', 'message_id': 'blocked', 'payload': {
        'code': 41301, 'type': 'json', 'data': {
            'node_id': node, 'timestamp': int(time.time()), 'value': 25}}}).encode()
    with pytest.raises(MQTTStoreRejected, match='DEVICE_INGRESS_DISABLED'):
        PostgresMQTTStore(lambda: psycopg.connect(db[0]),
                         allow_uncalibrated_device=True).accept_raw(
                             'huahai/v1/devices/' + node + '/telemetry', raw)


def test_simple_mode_allows_activation_without_inventing_calibration(db, tmp_path):
    _, _, _, gateway, _, _, _ = enrolled(db, tmp_path)
    with psycopg.connect(db[0]) as c:
        sensor = c.execute('SELECT sensor_id FROM iot.sensors WHERE gateway_id=%s LIMIT 1',
                           (gateway,)).fetchone()[0]
        c.execute("UPDATE iot.sensors SET status='INACTIVE',calibration_version=NULL,"
                  'calibration_due_at=NULL WHERE sensor_id=%s', (sensor,))
    with pytest.raises(psycopg.Error, match='calibration'):
        with psycopg.connect(db[0]) as c:
            c.execute("UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_id=%s", (sensor,))
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.simple_device_management SET enabled=true,reason='isolated fixture'")
        count = c.execute('SELECT count(*) FROM iot.sensor_calibrations').fetchone()[0]
        c.execute("UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_id=%s", (sensor,))
        assert c.execute('SELECT calibration_version FROM iot.sensors WHERE sensor_id=%s',
                         (sensor,)).fetchone()[0] is None
        assert c.execute('SELECT count(*) FROM iot.sensor_calibrations').fetchone()[0] == count


def test_mqtt_role_cannot_enable_simple_mode(db):
    with psycopg.connect(db[0]) as c:
        c.execute('SET ROLE huahai_mqtt')
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute('UPDATE iot.simple_device_management SET enabled=true')
