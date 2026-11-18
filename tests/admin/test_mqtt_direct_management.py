from uuid import uuid4
import psycopg
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401
from test_mqtt_device_requests import actors_and_field_base
from test_mqtt_provision_worker import FakeBroker, connect_worker
from huahai_iot.mqtt_provision_worker import MQTTProvisionWorker, FileCredentialVault
import pytest
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def test_logged_in_operator_direct_authorization_and_worker(db, tmp_path):
    operator, _, station, gateway = actors_and_field_base(db)
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.simple_device_management SET enabled=true,reason='isolated fixture'")
    payload = dict(station_id=station, gateway_id=gateway, action='ENROLL',
                   expected_version=0, reason='logged-in direct management test')
    answer = operator.request(payload, 'd' * 64, str(uuid4()))
    assert answer['status'] == 'APPROVED'
    assert answer['review_policy'] == 'DIRECT_LOGIN'
    repeated = operator.request(payload, 'd' * 64, str(uuid4()))
    assert repeated['id'] == answer['id']
    assert repeated['version'] == answer['version']
    with psycopg.connect(db[0]) as c:
        actor, reviewer = c.execute('SELECT actor_id,reviewer_id FROM iot.mqtt_admin_requests '
                                   'WHERE id=%s', (answer['id'],)).fetchone()
        assert actor == reviewer
        assert c.execute('SELECT iot.mqtt_request_review_valid(%s)', (answer['id'],)).fetchone()[0]
    broker = FakeBroker()
    worker = MQTTProvisionWorker(connect_worker(db[0]), broker, FileCredentialVault(tmp_path / 'vault'))
    assert worker.process_once() == {'request_id': answer['id'], 'status': 'APPLIED'}
    with psycopg.connect(db[0]) as c:
        node = c.execute('SELECT node_id FROM iot.gateways WHERE gateway_id=%s', (gateway,)).fetchone()[0]
        assert c.execute('SELECT iot.mqtt_node_source(%s)', (node,)).fetchone()[0] == 'DEVICE'
        assert c.execute('SELECT count(*) FROM iot.mqtt_admin_requests').fetchone()[0] == 1


def test_pending_gateway_gets_explicit_platform_id_without_fake_generic_secret(db):
    operator, _, station, _ = actors_and_field_base(db)
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.simple_device_management SET enabled=true,reason='isolated fixture'")
        gateway = c.execute("INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status) "
                            "VALUES(%s,'new-field-box','new-field-box','PENDING') RETURNING gateway_id",
                            (station,)).fetchone()[0]
    answer = operator.request(dict(station_id=station, gateway_id=str(gateway), action='ENROLL',
                                   expected_version=0, reason='direct enroll'), 'e' * 64, str(uuid4()))
    assert answer['status'] == 'APPROVED'
    with psycopg.connect(db[0]) as c:
        assert c.execute('SELECT auth_status,serial_no,serial_number_origin FROM iot.gateways '
                         'WHERE gateway_id=%s', (gateway,)).fetchone() == (
                             'ACTIVE', 'platform:new-field-box', 'PLATFORM_ASSIGNED')
        assert c.execute('SELECT count(*) FROM iot.gateway_credentials WHERE gateway_id=%s',
                         (gateway,)).fetchone()[0] == 0


def test_invalid_request_rolls_back_gateway_activation(db):
    operator, _, station, _ = actors_and_field_base(db)
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.simple_device_management SET enabled=true,reason='isolated fixture'")
        gateway = c.execute("INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status) "
                            "VALUES(%s,'invalid-box','invalid-box','PENDING') RETURNING gateway_id",
                            (station,)).fetchone()[0]
    with pytest.raises(MetadataRepositoryError):
        operator.request(dict(station_id=station, gateway_id=str(gateway), action='ENROLL',
                              expected_version=5, reason='stale version'), 'f' * 64, str(uuid4()))
    with psycopg.connect(db[0]) as c:
        assert c.execute('SELECT auth_status,serial_no FROM iot.gateways WHERE gateway_id=%s',
                         (gateway,)).fetchone() == ('PENDING', None)
