from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401
from test_mqtt_approval_postgres import actor_repo

from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def actors_and_field_base(db, applicant_role='STATION_OPERATOR'):  # noqa: F811
    operator, station, gateway = actor_repo(db, applicant_role)
    reviewer, same_station, _ = actor_repo(db, 'ORG_ADMIN')
    assert same_station == station
    # Disposable fixture only: no telemetry exists for this base.
    with psycopg.connect(db[0]) as connection:
        connection.execute("""UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED'
            WHERE organization_id=(SELECT organization_id FROM iot.stations WHERE station_id=%s)""",
            (station,))
        connection.execute("""UPDATE iot.stations SET source_type='DEVICE',
            data_truth='FIELD_UNVERIFIED',field_telemetry_verified=false WHERE station_id=%s""", (station,))
    return operator, reviewer, station, gateway


def test_device_request_and_independent_approval(db):  # noqa: F811
    operator, reviewer, station, gateway = actors_and_field_base(db)
    assert operator.station(station)['actions']['request'] is True
    payload = dict(station_id=station, gateway_id=gateway, action='ENROLL', expected_version=0,
                   reason='真实土壤传感器联调')
    request = operator.request(payload, 'a' * 64, str(uuid4()))
    with psycopg.connect(db[0]) as connection:
        row = connection.execute('SELECT source_policy,status FROM iot.mqtt_admin_requests WHERE id=%s',
                                 (request['id'],)).fetchone()
        assert row == ('DEVICE', 'PENDING_REVIEW')
    answer = reviewer.review(request['id'], 'APPROVE', 1, '核验设备归属', 'b' * 64, str(uuid4()))
    assert answer['status'] == 'APPROVED'
    with psycopg.connect(db[0]) as connection:
        assert connection.execute('SELECT count(*) FROM iot.mqtt_identities').fetchone()[0] == 0
        assert connection.execute('SELECT count(*) FROM iot.mqtt_device_admissions').fetchone()[0] == 0


def test_source_change_between_request_and_review_denied(db):  # noqa: F811
    operator, reviewer, station, gateway = actors_and_field_base(db)
    payload = dict(station_id=station, gateway_id=gateway, action='ENROLL', expected_version=0,
                   reason='真实设备测试')
    request = operator.request(payload, 'a' * 64, str(uuid4()))
    with psycopg.connect(db[0]) as connection:
        connection.execute("""UPDATE iot.stations SET source_type='TEST_GENERATOR',data_truth='TEST_ONLY'
            WHERE station_id=%s""", (station,))
    with pytest.raises(MetadataRepositoryError) as exc:
        reviewer.review(request['id'], 'APPROVE', 1, '测试', 'b' * 64, str(uuid4()))
    assert exc.value.reason_code == 'MQTT_SOURCE_POLICY_FORBIDDEN'


def test_device_self_review_and_client_source_override_denied(db):  # noqa: F811
    operator, _, station, gateway = actors_and_field_base(db, 'ORG_ADMIN')
    payload = dict(station_id=station, gateway_id=gateway, action='ENROLL', expected_version=0,
                   reason='现场采集')
    with pytest.raises(MetadataRepositoryError):
        operator.request(payload | {'source_policy': 'DEVICE'}, 'f' * 64, str(uuid4()))
    request = operator.request(payload, 'a' * 64, str(uuid4()))
    with pytest.raises(MetadataRepositoryError) as exc:
        operator.review(request['id'], 'APPROVE', 1, '自己审核', 'b' * 64, str(uuid4()))
    assert exc.value.reason_code == 'MQTT_REVIEW_FORBIDDEN'
