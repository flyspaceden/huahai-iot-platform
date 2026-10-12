"""Disposable PostgreSQL first-STORED activation, isolation and manual-state guards."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_gateway_onboarding import setup as setup, detected, mutate, role_connect
from test_gateway_field_admission import field
from test_mqtt_admin_postgres import db as db
from test_mqtt_provision_worker import FakeBroker

from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot.screen_auto_publication import process_once
from huahai_iot_admin.screens import ScreenConfig

ROOT = Path(__file__).resolve().parents[2]

def apply_schema(db):
    with psycopg.connect(db[0]) as connection:
        for name in ('000_iam_isolation.sql','001_screens.sql','002_channel_trend_summary.sql','003_session_activity_monotonic.sql','004_first_stored_auto_publication.sql','005_unified_channel_telemetry.sql','006_channel_query_generic_plan.sql','007_channel_query_no_jit.sql'):
            path=ROOT/'sql/postgresql/screens'/name
            connection.execute('\n'.join(line for line in path.read_text().splitlines() if not line.lstrip().startswith('\\')))
    return db

@pytest.fixture
def schema(db, setup):
    return apply_schema(db)

@pytest.fixture
def accepted(db, setup, tmp_path):
    repo, station, bid = field.__wrapped__(db, setup, SimpleNamespace(param='PLATFORM_SUPER_ADMIN'))
    record=detected(repo,station)
    prepared=mutate(repo,record,'prepare',{'bundle_id':bid})
    worker=MQTTProvisionWorker(role_connect(db[0],'huahai_mqtt_provisioner'),FakeBroker(),FileCredentialVault(tmp_path/'private-vault'),control_enabled=True)
    assert worker.process_once()['status']=='APPLIED'
    gateway=record['gateway_id']
    point,asset,channel=str(uuid4()),str(uuid4()),str(uuid4())
    with psycopg.connect(db[0]) as connection:
        node=connection.execute('SELECT node_id FROM iot.gateways WHERE gateway_id=%s',(gateway,)).fetchone()[0]
        actor=connection.execute('SELECT actor_id FROM iot.gateway_onboardings WHERE id=%s',(record['id'],)).fetchone()[0]
        payload=json.dumps({'devices':[{'asset_id':asset,'point_id':point,'enabled':True,'bus_id':'rs485-1','modbus_address':1,'channels':[{'channel_id':channel,'channel_key':'do','binding_revision':1,'enabled':True}],'template':{'outputs':[{'channel_key':'do','metric_code':41206,'unit':'mg/L'}]}}]})
        digest=hashlib.sha256(payload.encode()).hexdigest()
        connection.execute('INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)',(gateway,node,station,payload,digest,actor))
        connection.execute("INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')",(gateway,digest))
    # Like the real current gateway, enrollment precedes the new screen
    # migration. Existing session fixtures hard-code user_version=1 and do
    # not support the later persistent station-scope version bump.
    apply_schema(db)
    with psycopg.connect(db[0]) as connection:
        connection.execute("INSERT INTO iot.screen_auto_publication_policy(station_id,reason) VALUES(%s,'Explicit existing field station activation')",(station,))
    return station,gateway,point,asset,channel

def sample(db, accepted, *, state='QUEUED', source='DEVICE', binding=1):
    station,gateway,point,asset,channel=accepted
    with psycopg.connect(db[0]) as connection:
        timestamp=connection.execute('SELECT (extract(epoch FROM clock_timestamp())*1000)::bigint').fetchone()[0]
        frozen={'channel_id':channel,'asset_id':asset,'point_id':point,'metric_code':41206,'value':4.19,'unit':'mg/L','quality':'SUSPECT','source_type':source,'config_revision':1,'binding_revision':binding,'calibration_state':'UNVERIFIED','control_eligible':False,'observed_at_ms':timestamp}
        event=connection.execute("INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,%s,CASE WHEN %s='STORED' THEN now() ELSE NULL END) RETURNING event_id",(gateway,station,uuid4().hex,'a'*64,Jsonb(frozen),uuid4().hex*2,timestamp,timestamp,state,state)).fetchone()[0]
    return event

def screen_state(db, station):
    with psycopg.connect(db[0]) as connection:
        row=connection.execute("SELECT state FROM iot.screen_configuration_state WHERE kind='station' AND target_id=%s",(station,)).fetchone()
        return row[0] if row else None

def test_first_durable_real_data_publishes_internal_screen_once(db, accepted):
    event=sample(db,accepted)
    assert process_once(role_connect(db[0],'huahai_worker')) is None
    assert screen_state(db,accepted[0]) is None
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.channel_ingest SET state='STORED',stored_at=now() WHERE event_id=%s",(event,))
    result=process_once(role_connect(db[0],'huahai_worker'))
    assert result['status']=='PUBLISHED'
    state=screen_state(db,accepted[0])
    assert state['screen']['slug']==accepted[0] and state['screen']['publication_source']=='FIRST_STORED'
    assert state['revisions'][0]['publisher_kind']=='SYSTEM' and state['revisions'][0]['published_by'] is None
    config=state['revisions'][0]['config']
    ScreenConfig.model_validate(config)
    assert config['refresh_seconds']==30 and config['channel_refs']==[]
    with psycopg.connect(db[0]) as connection:
        frozen=connection.execute('SELECT frozen FROM iot.channel_ingest WHERE event_id=%s',(event,)).fetchone()[0]
        assert frozen['quality']=='SUSPECT' and frozen['calibration_state']=='UNVERIFIED' and frozen['control_eligible'] is False
        assert connection.execute("SELECT count(*) FROM iot.audit_logs WHERE action='screen.auto_publish' AND object_id=%s",(accepted[0],)).fetchone()[0]==1
    sample(db,accepted,state='STORED')
    assert process_once(role_connect(db[0],'huahai_worker')) is None
    assert screen_state(db,accepted[0])==state

def test_test_data_and_wrong_binding_never_publish(db,accepted):
    sample(db,accepted,state='STORED',source='TEST_GENERATOR')
    assert process_once(role_connect(db[0],'huahai_worker')) is None
    event=sample(db,accepted,state='STORED',binding=99)
    result=process_once(role_connect(db[0],'huahai_worker'))
    assert result['status']=='WAITING_DEVICE_PROOF' and screen_state(db,accepted[0]) is None

@pytest.mark.parametrize('manual',['DISABLED','PUBLISHED','DRAFT'])
def test_manual_screen_is_not_reactivated_or_draft_published(db,accepted,manual):
    station=accepted[0]
    config=ScreenConfig(title='Unreviewed private draft',theme='forest').model_dump()
    state={'storage_version':1,'screen':{'station_id':station,'organization_id':None,'station_name':'private','slug':station,'status':'DISABLED' if manual=='DISABLED' else 'ACTIVE','version':1,'published_revision_id':'original-published' if manual=='PUBLISHED' else None},'draft':{'version':9,'config':config},'revisions':[],'idempotency':{'keep':'unchanged'}}
    with psycopg.connect(db[0]) as connection:
        state['screen']['organization_id']=str(connection.execute('SELECT organization_id FROM iot.stations WHERE station_id=%s',(station,)).fetchone()[0])
        connection.execute("INSERT INTO iot.screen_configuration_state(kind,target_id,station_id,version,state) VALUES('station',%s,%s,1,%s)",(station,station,Jsonb(state)))
    sample(db,accepted,state='STORED')
    result=process_once(role_connect(db[0],'huahai_worker'))
    after=screen_state(db,station)
    if manual=='DRAFT':
        assert result['status']=='PUBLISHED'
        assert after['draft']==state['draft'] and after['idempotency']==state['idempotency']
        assert after['revisions'][0]['config']['title']!='Unreviewed private draft'
    else:
        assert result['status']=='SKIPPED' and after==state

def test_existing_base_is_not_enrolled_or_backfilled(schema,db):
    with psycopg.connect(db[0]) as connection:
        stations=[r[0] for r in connection.execute("SELECT station_id FROM iot.stations WHERE source_type='TEST_GENERATOR'").fetchall()]
        assert stations
        assert connection.execute('SELECT count(*) FROM iot.screen_auto_publication_policy WHERE station_id=ANY(%s::uuid[])',(stations,)).fetchone()[0]==0

def test_new_station_is_enrolled_after_migration(schema,db):
    with psycopg.connect(db[0]) as connection:
        organization=connection.execute('SELECT organization_id FROM iot.organizations LIMIT 1').fetchone()[0]
        station=connection.execute("INSERT INTO iot.stations(organization_id,station_code,name,station_type,status) VALUES(%s,%s,'new future station','AQUACULTURE','INACTIVE') RETURNING station_id",(organization,'NEW-'+uuid4().hex)).fetchone()[0]
        assert connection.execute('SELECT enabled FROM iot.screen_auto_publication_policy WHERE station_id=%s',(station,)).fetchone()[0] is True
        assert connection.execute('SELECT count(*) FROM iot.screen_auto_publication_jobs WHERE station_id=%s',(station,)).fetchone()[0]==0

def test_concurrent_workers_publish_only_once(db,accepted):
    sample(db,accepted,state='STORED')
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:process_once(role_connect(db[0],'huahai_worker')),range(2)))
    assert sum(result is not None and result['status']=='PUBLISHED' for result in results)==1
    assert len(screen_state(db,accepted[0])['revisions'])==1

def test_app_role_cannot_publish_or_query_auto_tables(db,accepted):
    with psycopg.connect(db[0]) as connection:
        procedure=connection.execute("SELECT 'service_rpc.screen_auto_publish_once()'::regprocedure::oid").fetchone()[0]
        screen_table=connection.execute("SELECT 'iot.screen_configuration_state'::regclass::oid").fetchone()[0]
        policy_table=connection.execute("SELECT 'iot.screen_auto_publication_policy'::regclass::oid").fetchone()[0]
    with role_connect(db[0],'huahai_admin_login')() as connection:
        assert connection.execute("SELECT has_function_privilege(current_user,%s::oid,'EXECUTE')",(procedure,)).fetchone()[0] is False
        assert connection.execute("SELECT has_table_privilege(current_user,%s::oid,'INSERT,UPDATE')",(screen_table,)).fetchone()[0] is False
        assert connection.execute("SELECT has_table_privilege(current_user,%s::oid,'SELECT,INSERT,UPDATE')",(policy_table,)).fetchone()[0] is False
    with psycopg.connect(db[0]) as connection:
        assert connection.execute("SELECT rolcanlogin,rolsuper,rolbypassrls FROM pg_roles WHERE rolname='huahai_screen_activation_owner'").fetchone()==(False,False,False)
