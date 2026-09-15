from datetime import datetime, UTC
from uuid import uuid4
import psycopg
from psycopg.types.json import Jsonb
import pytest
from test_mqtt_admin_postgres import db  # noqa: F401
from test_mqtt_device_requests import actors_and_field_base
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def test_logged_in_sensor_activation_without_calibration(db):
    operator, _, station, gateway = actors_and_field_base(db)
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.sensors SET status='INACTIVE' WHERE metric_code=41301 "
                  'AND gateway_id IN (SELECT gateway_id FROM iot.gateways WHERE station_id=%s)', (station,))
        sensor, version = c.execute("INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) "
                                   "VALUES(%s,'field-temp-rpc',41301,'INACTIVE') RETURNING sensor_id,version",
                                   (gateway,)).fetchone()
        org = c.execute('SELECT organization_id FROM iot.stations WHERE station_id=%s', (station,)).fetchone()[0]
    now = datetime.now(UTC)
    command = dict(route_key='sensor.transition', idempotency_key_hash='1'*64, request_hash='2'*64,
                   audit_event=dict(trace_id=str(uuid4()), occurred_at=now.isoformat(),
                                    station_id=station, organization_id=str(org), reason_code='SENSOR_TRANSITIONED'))
    def invoke():
        return operator.repository._protected_rpc('sensor.transition',
            'SELECT admin_rpc.transition_sensor(%s,%s,%s,%s,%s)',
            (str(sensor),version,'ACTIVE',now,Jsonb(command)),
            organization_id=str(org),station_id=station,write=True)
    with pytest.raises(MetadataRepositoryError, match='.') as error:
        invoke()
    assert error.value.reason_code == 'SENSOR_VALID_CALIBRATION_REQUIRED'
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.simple_device_management SET enabled=true,reason='isolated fixture'")
    result = invoke()
    assert result['value']['status'] == 'ACTIVE'
    assert invoke()['replayed']
    with psycopg.connect(db[0]) as c:
        assert c.execute('SELECT count(*) FROM iot.sensor_calibrations WHERE sensor_id=%s', (sensor,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM iot.audit_logs WHERE object_id=%s AND action='sensor.transition'",
                         (str(sensor),)).fetchone()[0] == 1
