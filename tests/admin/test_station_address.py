"""Additive station address persistence, unchanged metadata permissions and legacy RPC."""
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from test_mqtt_admin_postgres import db as db  # noqa: F401
from test_mqtt_approval_postgres import actor_repo

ROOT = Path(__file__).resolve().parents[2]


def test_address_create_replay_patch_and_legacy_json(db):
    mqtt, station, _ = actor_repo(db, 'PLATFORM_SUPER_ADMIN')
    repo = mqtt.repository
    with psycopg.connect(db[0], autocommit=True) as conn:
        conn.execute((ROOT / 'sql/postgresql/gateway_onboarding/002_station_address.sql').read_text())
        org = conn.execute('SELECT organization_id FROM iot.stations WHERE station_id=%s', (station,)).fetchone()[0]
        legacy = conn.execute('SELECT admin_rpc.station_json(s) FROM iot.stations s WHERE station_id=%s', (station,)).fetchone()[0]
        assert 'address_detail' not in legacy
    key, trace = uuid4().hex, str(uuid4())
    command = {'route_key': 'station.create', 'idempotency_key_hash': key.ljust(64,'a'), 'request_hash': 'b'*64,
        'audit_event': {'occurred_at': '2026-10-02T00:00:00Z', 'trace_id': trace, 'reason_code': 'STATION_CREATED', 'organization_id': str(org)}}
    args = (str(org), 'ADDR-'+key[:12], '地址测试基地', 'AQUACULTURE', None, '广东省', '阳江市', '阳东区', None, None, '大沟镇海边村一号塘', Jsonb(command))
    statement = 'SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)'
    result = repo._protected_rpc('station.create', statement, args, organization_id=str(org), write=True)
    again = repo._protected_rpc('station.create', statement, args, organization_id=str(org), write=True)
    assert result['value'] == again['value']
    value = result['value'];assert value['address_detail'] == args[10];assert value['status']=='INACTIVE';assert value['source_type']=='ADMIN_MANAGED'
    listed = next(s for s in repo.list_stations() if s.station_id == value['station_id'])
    assert listed.address_detail == args[10]
    with psycopg.connect(db[0]) as conn:
        row = conn.execute('SELECT address_detail,latitude,longitude FROM iot.stations WHERE station_id=%s',(value['station_id'],)).fetchone()
        assert row == (args[10],None,None)
    patch = {'route_key':'station.update','idempotency_key_hash':'c'*64,'request_hash':'d'*64,
        'audit_event':{'occurred_at':'2026-10-02T00:00:00Z','trace_id':str(uuid4()),'reason_code':'STATION_UPDATED','station_id':value['station_id'],'organization_id':str(org)}}
    changed = repo._protected_rpc('station.update','SELECT admin_rpc.update_station(%s,%s,%s,%s)',
        (value['station_id'],value['version'],Jsonb({'address_detail':'二号塘路9号'}),Jsonb(patch)),organization_id=str(org),station_id=value['station_id'],write=True)
    assert changed['value']['address_detail']=='二号塘路9号'
