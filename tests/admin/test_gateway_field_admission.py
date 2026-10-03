"""New managed stations get bounded DEVICE admission, never historical/quality promotion."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_gateway_onboarding import setup as setup, detected, mutate, role_connect
from test_mqtt_admin_postgres import db as db
from test_mqtt_approval_postgres import actor_repo
from test_mqtt_provision_worker import FakeBroker

from huahai_iot.gateway_onboarding_service import OnboardingWorker
from huahai_iot.mqtt_admission import AdmissionSnapshot, resolve_source
from huahai_iot.protocol import SourceType
from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot_admin.gateway_onboarding import OnboardingRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError

ROOT = Path(__file__).resolve().parents[2]

@pytest.fixture
def field(db, setup, request):
    with psycopg.connect(db[0]) as c:
        c.execute((ROOT/'sql/postgresql/gateway_onboarding/003_field_source_admission.sql').read_text())
        org = c.execute("INSERT INTO iot.organizations(name,status,data_truth,source_type) VALUES('new field org','INACTIVE','FIELD_UNVERIFIED','ADMIN_MANAGED') RETURNING organization_id").fetchone()[0]
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",(org,))
        station = c.execute("INSERT INTO iot.stations(organization_id,station_code,name,station_type,status,data_truth,source_type,field_telemetry_verified) VALUES(%s,%s,'new managed base','AQUACULTURE','INACTIVE','FIELD_UNVERIFIED','ADMIN_MANAGED',false) RETURNING station_id",(org,'FIELD-'+uuid4().hex)).fetchone()[0]
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s",(station,))
    role=getattr(request,'param','PLATFORM_SUPER_ADMIN')
    mqtt,_,_ = actor_repo(db,role)
    if role!='PLATFORM_SUPER_ADMIN':
        with psycopg.connect(db[0]) as c:
            uid=c.execute('SELECT user_id FROM iam.admin_sessions WHERE token_hash=%s',(mqtt.repository._current_token_hash.get(),)).fetchone()[0]
            c.execute('INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)',(uid,org))
            c.execute('INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)',(uid,station))
    repo = OnboardingRepository(mqtt.repository)
    return repo,str(station),setup[2]


def source(db, station):
    with psycopg.connect(db[0]) as c:
        return c.execute('SELECT source_type,data_truth,field_telemetry_verified,version FROM iot.stations WHERE station_id=%s',(station,)).fetchone()


def test_new_field_station_full_device_provision_and_replay(db, field, tmp_path):
    repo,station,bid = field
    state=detected(repo,station);before=source(db,station)
    key=secrets.token_hex(32)
    prepared=mutate(repo,state,'prepare',{'bundle_id':bid},key)
    replay=mutate(repo,state,'prepare',{'bundle_id':bid},key)
    assert prepared==replay
    assert source(db,station)==('DEVICE','FIELD_UNVERIFIED',False,before[3]+1)
    with psycopg.connect(db[0]) as c:
        q=c.execute('SELECT source_policy,status FROM iot.mqtt_admin_requests WHERE id=%s',(prepared['mqtt_request_id'],)).fetchone() if 'mqtt_request_id' in prepared else c.execute('SELECT source_policy,status FROM iot.mqtt_admin_requests WHERE gateway_id=%s',(prepared['gateway_id'],)).fetchone()
        assert q==('DEVICE','APPROVED')
        assert c.execute("SELECT count(*) FROM iot.audit_logs WHERE object_id=%s AND action='gateway.onboarding.field_source_admission'",(station,)).fetchone()[0]==1
    broker=FakeBroker();vault=FileCredentialVault(tmp_path/'vault')
    worker=MQTTProvisionWorker(role_connect(db[0],'huahai_mqtt_provisioner'),broker,vault,control_enabled=True)
    assert worker.process_once()['status']=='APPLIED'
    keys=tmp_path/'keys';keys.mkdir(mode=0o700)
    assert OnboardingWorker(role_connect(db[0],'huahai_gateway_onboarding_worker'),control_directory=keys).process_once()['phase']=='INSTALL_READY'
    with role_connect(db[0],'huahai_mqtt')() as c:
        node=c.execute('SELECT node_id FROM iot.mqtt_identities WHERE gateway_id=%s',(state['gateway_id'],)).fetchone()[0]
        assert c.execute('SELECT iot.mqtt_node_source(%s)',(node,)).fetchone()[0]=='DEVICE'
        row=c.execute('SELECT i.source_policy,i.node_id,g.node_id,i.status,i.sync_status,i.expires_at,g.auth_status,s.status,o.status,s.data_truth,s.source_type,s.field_telemetry_verified,o.data_truth,i.credential_version,a.request_id,a.approved_at,a.revoked_at,a.credential_version FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id) JOIN iot.stations s USING(station_id) JOIN iot.organizations o USING(organization_id) JOIN iot.mqtt_device_admissions a USING(gateway_id) WHERE i.gateway_id=%s',(state['gateway_id'],)).fetchone()
        snapshot=AdmissionSnapshot(*row[:13],credential_version=row[13],approval_id=row[14],approved_at=row[15],revoked_at=row[16],approved_credential_version=row[17])
        assert resolve_source(snapshot,node_id=node,now=datetime.now(UTC)) is SourceType.DEVICE

@pytest.mark.parametrize('history',['credential','active_gateway','queued_ingest','queued_channel','sensor_config','test_identity','stored_observation'])
def test_historical_managed_base_is_not_relabelled(db, field, history):
    repo,station,bid=field;state=detected(repo,station)
    with psycopg.connect(db[0]) as c:
        g=c.execute('SELECT node_id FROM iot.gateways WHERE gateway_id=%s',(state['gateway_id'],)).fetchone()[0]
        if history=='test_identity':
            c.execute("INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,status,sync_status,expires_at,source_policy) VALUES(%s,%s,%s,%s,1,'PENDING','PENDING',now()+interval '1 day','TEST_ONLY')",(state['gateway_id'],g,'u-'+uuid4().hex,'c-'+uuid4().hex))
        elif history=='stored_observation':
            message=c.execute("INSERT INTO iot.ingest_messages(gateway_id,node_id,fingerprint,observation_key,source_type,quality,time_source,raw_json,status) VALUES(%s,%s,%s,%s,'MANUAL','SUSPECT','SERVER_RECEIVE','{}','RECEIVED') RETURNING message_id",(state['gateway_id'],g,uuid4().hex*2,uuid4().hex*2)).fetchone()[0]
            c.execute("INSERT INTO iot.observation_events(ingest_message_id,station_id,metric_code,value_text,observed_at,source_type,quality,time_source) VALUES(%s,%s,41201,'12.3',now(),'MANUAL','SUSPECT','SERVER_RECEIVE')",(message,station))
        elif history=='credential':
            c.execute("INSERT INTO iot.gateway_credentials(gateway_id,credential_hash,version_no,hash_key_version) VALUES(%s,%s,1,'test-only')",(state['gateway_id'],'a'*64))
        elif history=='active_gateway':
            other=c.execute("INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) VALUES(%s,%s,%s,'old serial','PENDING') RETURNING gateway_id",(station,'OLD-'+uuid4().hex,'old-'+uuid4().hex)).fetchone()[0]
            c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s",(other,))
        elif history=='queued_ingest':
            c.execute("INSERT INTO iot.ingest_messages(gateway_id,node_id,fingerprint,observation_key,source_type,quality,time_source,raw_json,status) VALUES(%s,%s,%s,%s,'MANUAL','SUSPECT','SERVER_RECEIVE','{}','RECEIVED')",(state['gateway_id'],g,uuid4().hex*2,uuid4().hex*2))
        elif history=='queued_channel':
            c.execute("INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms) VALUES(%s,%s,'queued',%s,'{}','{}',%s,1,1)",(state['gateway_id'],station,'b'*64,'c'*64))
        else:
            uid=c.execute('SELECT actor_id FROM iot.gateway_onboardings WHERE id=%s',(state['id'],)).fetchone()[0]
            c.execute("INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,'{}',%s,%s)",(state['gateway_id'],g,station,'d'*64,uid))
    before=source(db,station)
    with pytest.raises(MetadataRepositoryError) as rejected:
        mutate(repo,state,'prepare',{'bundle_id':bid})
    assert rejected.value.reason_code in {'ONBOARDING_FIELD_SOURCE_HAS_HISTORY','ONBOARDING_FIELD_SOURCE_NOT_ELIGIBLE','ONBOARDING_EXISTING_GATEWAY'}
    assert source(db,station)==before


def test_mqtt_failure_rolls_back_source_and_audit(db, field):
    repo,station,bid=field;state=detected(repo,station);before=source(db,station)
    with psycopg.connect(db[0]) as c:
        c.execute("CREATE OR REPLACE FUNCTION admin_rpc.mqtt_submit(body jsonb,idempotency_hash text,trace uuid) RETURNS jsonb LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_PENDING'; END $$")
    with pytest.raises(MetadataRepositoryError):mutate(repo,state,'prepare',{'bundle_id':bid})
    assert source(db,station)==before
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.audit_logs WHERE object_id=%s AND action='gateway.onboarding.field_source_admission'",(station,)).fetchone()[0]==0


def test_two_gateways_prepare_serializes_single_source_admission(db,field):
    repo,station,bid=field;states=[detected(repo,station),detected(repo,station)]
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(copy_context().run,mutate,repo,s,'prepare',{'bundle_id':bid}) for s in states]
        values=[future.result(timeout=20) for future in futures]
    assert all(v['phase']=='PROVISIONING' for v in values)
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.audit_logs WHERE object_id=%s AND action='gateway.onboarding.field_source_admission'",(station,)).fetchone()[0]==1


def test_foreign_actor_cannot_admit_station(db, field):
    repo,station,bid=field;state=detected(repo,station);before=source(db,station)
    other,_,_=actor_repo(db,'ORG_ADMIN')
    foreign=OnboardingRepository(other.repository)
    with pytest.raises(MetadataRepositoryError):mutate(foreign,state,'prepare',{'bundle_id':bid})
    assert source(db,station)==before


def test_inactive_station_cannot_be_admitted(db,field):
    repo,station,bid=field;state=detected(repo,station)
    with psycopg.connect(db[0]) as c:c.execute("UPDATE iot.stations SET status='INACTIVE' WHERE station_id=%s",(station,))
    before=source(db,station)
    with pytest.raises(MetadataRepositoryError) as denied:mutate(repo,state,'prepare',{'bundle_id':bid})
    assert denied.value.reason_code=='ONBOARDING_FIELD_SOURCE_NOT_ELIGIBLE'
    assert source(db,station)==before


@pytest.mark.parametrize('field',['ORG_ADMIN','STATION_OPERATOR'],indirect=True)
def test_scoped_roles_can_admit_their_own_field_station(db,field,tmp_path):
    test_new_field_station_full_device_provision_and_replay(db,field,tmp_path)


@pytest.mark.parametrize('field',['STATION_OPERATOR'],indirect=True)
def test_scoped_role_sees_other_gateway_legacy_credentials(db,field):
    repo,station,bid=field;state=detected(repo,station)
    with psycopg.connect(db[0]) as c:
        other=c.execute("INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status) VALUES(%s,%s,%s,'PENDING') RETURNING gateway_id",(station,'OLD-'+uuid4().hex,'old-'+uuid4().hex)).fetchone()[0]
        c.execute("INSERT INTO iot.gateway_credentials(gateway_id,credential_hash,version_no,hash_key_version) VALUES(%s,%s,1,'test')",(other,'a'*64))
    before=source(db,station)
    with pytest.raises(MetadataRepositoryError) as denied:mutate(repo,state,'prepare',{'bundle_id':bid})
    assert denied.value.reason_code=='ONBOARDING_FIELD_SOURCE_HAS_HISTORY'
    assert source(db,station)==before
