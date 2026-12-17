"""172显式当前读数；仅一次性本机审计库，实际IAM/归属/物理版本管线。"""
# ruff: noqa: F811 -- 显式导入受控fixture。
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import hashlib,json,os,time

import psycopg
from psycopg.types.json import Jsonb
import pytest
from test_collection_postgres import collection_scene  # noqa:F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_farm import collection_models as cm,collection_service as cs

ROOT=Path(__file__).resolve().parents[2]
ART=ROOT/'.local/pond-latest-fast-20261111'
SIGNATURE='admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'

@pytest.fixture(scope='module',autouse=True)
def installed_latest():
 owner,_=guarded_connections()
 if not os.environ.get('HUAI_POND_LATEST_ADMIN_DSN_FILE'):pytest.skip('需要显式隔离库admin登录DSN')
 ART.mkdir(parents=True,exist_ok=True)
 with owner() as c:
  assert c.execute('SELECT to_regprocedure(%s) IS NULL',(SIGNATURE,)).fetchone()[0]
  c.execute((ROOT/'sql/postgresql/farm/172_pond_channel_latest_telemetry.sql').read_text())
  assert c.execute("SELECT md5(pg_get_functiondef(%s::regprocedure))",(SIGNATURE,)).fetchone()[0]=='6351bcd714abe07fba4acc129b81f354'
 yield
 with owner() as c:
  c.execute((ROOT/'sql/postgresql/farm/rollback/172_pond_channel_latest_telemetry.sql').read_text())
  assert c.execute('SELECT to_regprocedure(%s) IS NULL',(SIGNATURE,)).fetchone()[0]

@pytest.fixture
def current_scene(collection_scene):
 scene=collection_scene;now=datetime.now(UTC)
 scene.deploy(scene.gateways[0],when=now-timedelta(days=4));scene.register(when=now-timedelta(days=4))
 _,admin,_=iam_client(scene.s,stations=('a','b'))
 path=Path(os.environ['HUAI_POND_LATEST_ADMIN_DSN_FILE']);options=psycopg.conninfo.conninfo_to_dict(path.read_text())
 assert options['host']=='127.0.0.1' and options['port']==os.environ['HUAI_FARM_REHEARSAL_PORT'] and options['dbname'].startswith('huahai_farm_audit_')
 def connect():return psycopg.connect(**options)
 repo=PostgresAdminRepository(connect_factory=connect);token=uuid4().hex*2
 version=scene.sql('SELECT version FROM iam.admin_users WHERE user_id=%s',(admin,))[0]['version']
 repo.create_session(AdminSession(str(uuid4()),str(uuid4()),admin,version,token,'a'*64,now,now,now+timedelta(hours=1),now+timedelta(hours=8),now,False))
 repo.bind_session_context(token)
 return SimpleNamespace(scene=scene,repo=repo,adapter=SensorWorkspaceRepository(repo),now=now)

def store(s,when,value,*,channel=0,quality='SUSPECT',binding=None,revision=1,asset=None):
 scene=s.scene;gw=scene.gateways[0];config=scene.payloads[gw]['config'];device=config['devices'][0];ch=device['channels'][channel];output=device['template']['outputs'][channel]
 event=str(uuid4());observed=int(when.timestamp()*1000)
 frozen={'gateway_id':gw,'station_id':scene.s.ids['a'],'node_id':config['node_id'],'config_epoch':1,'config_revision':revision,'binding_revision':binding if binding is not None else ch['binding_revision'],'asset_id':asset or device['asset_id'],'point_id':device['point_id'],'channel_id':ch['channel_id'],'metric_code':output['metric_code'],'unit':output['unit'],'value':value,'quality':quality,'calibration_state':'UNVERIFIED','control_eligible':False,'source_type':'TEST_GENERATOR','interval_seconds':30}
 scene.sql("INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",(event,gw,scene.s.ids['a'],event,'a'*64,Jsonb(frozen),hashlib.sha256((gw+ch['channel_id']+str(binding)).encode()).hexdigest(),observed,observed))
 return event

def read(s,*,latest=True,unit='ua',since=None,until=None):
 return s.adapter.observations(s.scene.gateways[0],None,since,200,until,s.scene.s.ids.get(unit,unit),latest_only=latest)

def selected(rows,config,reported):
 result={}
 for device in config['devices']:
  for channel in device['channels']:
   eligible=[r for r in rows if r['channel_id']==channel['channel_id'] and r['asset_id']==device['asset_id'] and r['point_id']==device['point_id'] and r['binding_revision']==channel['binding_revision'] and r['config_revision']==reported]
   if eligible:result[channel['channel_id']]=max(eligible,key=lambda r:r['observed_at_ms'])
 return result

def test_latest_matches_current_selector_preserves_bad_suspect_and_skips_wrong_binding(current_scene):
 s=current_scene
 store(s,s.now-timedelta(minutes=2),1.1,quality='GOOD')
 store(s,s.now-timedelta(minutes=1),2.2)
 temp=store(s,s.now-timedelta(seconds=40),28.0,channel=1)
 bad=store(s,s.now-timedelta(seconds=20),None,quality='BAD')
 store(s,s.now-timedelta(seconds=10),999,binding=999)
 old=read(s,latest=False,since=int((s.now-timedelta(days=1)).timestamp()*1000),until=int(s.now.timestamp()*1000));new=read(s)
 config=s.scene.payloads[s.scene.gateways[0]]['config']
 assert selected(old,config,1)==selected(new,config,1)
 assert {r['event_id'] for r in new}=={temp,bad}
 assert next(r for r in new if r['event_id']==bad)['value'] is None
 assert next(r for r in new if r['event_id']==bad)['quality']=='BAD'
 assert all(r['source_type']=='TEST_GENERATOR' and r['control_eligible'] is False for r in new)

def new_version(s,*,asset=None,reported=False):
 import copy
 scene=s.scene;gw=scene.gateways[0];config=copy.deepcopy(scene.payloads[gw]['config'])
 if asset:config['devices'][0]['asset_id']=asset
 raw=json.dumps(config,separators=(',',':'),ensure_ascii=False);digest=hashlib.sha256(raw.encode()).hexdigest()
 with scene.s.owner() as c:
  author=c.execute('SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1',(gw,)).fetchone()[0]
  c.execute('INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,2,%s,%s,%s,%s,%s)',(gw,config['node_id'],scene.s.ids['a'],raw,digest,author))
  c.execute("UPDATE iot.sensor_configuration_state SET desired_revision=2,reported_revision=%s,reported_hash=%s,sync_status=%s WHERE gateway_id=%s",(2 if reported else 1,digest if reported else scene.payloads[gw]['hash'],'APPLIED' if reported else 'WAITING_DEVICE',gw))
 return config

def test_desired_not_applied_uses_reported_then_no_new_sample_is_not_zero(current_scene):
 s=current_scene;event=store(s,s.now-timedelta(minutes=1),4.4)
 config=new_version(s)
 new=read(s);assert len(new)==1 and new[0]['event_id']==event and new[0]['config_revision']==1
 old=read(s,latest=False,since=int((s.now-timedelta(days=1)).timestamp()*1000),until=int(s.now.timestamp()*1000))
 assert selected(old,config,1)==selected(new,config,1)
 with s.scene.s.owner() as c:
  c.execute("UPDATE iot.sensor_configuration_state SET reported_revision=2,reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=2),sync_status='APPLIED' WHERE gateway_id=%s",(s.scene.gateways[0],s.scene.gateways[0]))
 assert read(s)==[]
 assert selected(old,config,2)=={}

def test_new_physical_asset_same_channel_cannot_reuse_old_probe(current_scene):
 s=current_scene;old=store(s,s.now-timedelta(minutes=2),7.7)
 config=new_version(s,asset='new-physical-synthetic',reported=True)
 body=s.scene.command(cm.SensorRegistration,[('GATEWAY',s.scene.gateways[0])],gateway_id=s.scene.gateways[0],config_revision=2,technical_asset_id='new-physical-synthetic',occurred_at=s.now-timedelta(minutes=1),name='另一只同通道探头')
 s.scene.run(lambda tx:cs.register(tx,body))
 assert read(s)==[]
 event=store(s,s.now-timedelta(seconds=20),3.3,revision=2,asset='new-physical-synthetic')
 new=read(s);assert len(new)==1 and new[0]['event_id']==event and new[0]['event_id']!=old
 history=read(s,latest=False,since=int((s.now-timedelta(days=1)).timestamp()*1000),until=int(s.now.timestamp()*1000))
 assert selected(new,config,2)==selected(history,config,2)

def test_move_preserves_technical_identity_and_denies_old_or_foreign_pond(current_scene):
 s=current_scene;store(s,s.now-timedelta(minutes=2),7.7)
 s.scene.allow_cross_base()
 s.scene.deploy(s.scene.gateways[0],s.scene.s.ids['ub'],s.now-timedelta(minutes=1))
 assert read(s,unit='ub')==[]
 new_event=store(s,s.now-timedelta(seconds=20),2.5)
 rows=read(s,unit='ub');assert len(rows)==1 and rows[0]['event_id']==new_event
 assert rows[0]['station_id']==s.scene.s.ids['b'] and rows[0]['technical_station_id']==s.scene.s.ids['a']
 with pytest.raises(MetadataRepositoryError) as old:read(s,unit='ua')
 assert old.value.status_code in (403,404)
 with pytest.raises(MetadataRepositoryError) as foreign:read(s,unit=str(uuid4()))
 assert foreign.value.status_code in (403,404)

def test_current_index_is_bounded_when_historical_pipeline_has_many_rows(current_scene):
 s=current_scene;scene=s.scene;gw=scene.gateways[0]
 # 合法历史远多于当前通道；所有样本均为此隔离公司的TEST_GENERATOR。
 event=store(s,s.now-timedelta(seconds=20),5.5)
 with scene.s.owner() as c:
  base=c.execute('SELECT frozen FROM iot.channel_ingest WHERE event_id=%s',(event,)).fetchone()[0]
  values=[]
  for n in range(3000):
   identifier=str(uuid4());observed=int((s.now-timedelta(seconds=30+n)).timestamp()*1000);frozen={**base,'observed_at_ms':observed,'value':n/100}
   values.append((identifier,gw,scene.s.ids['a'],identifier,'b'*64,Jsonb(frozen),'synthetic-history-'+identifier,observed,observed))
  with c.cursor() as cur:cur.executemany("INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",values)
 t=time.monotonic();rows=read(s);latest_seconds=time.monotonic()-t
 assert len(rows)==1 and rows[0]['event_id']==event and latest_seconds<6
 # 嵌套EXPLAIN仅在这个隔离连接启用，不写全局配置或生产日志。
 notices=[]
 with scene.s.owner() as c:
  c.add_notice_handler(lambda diagnostic:notices.append(diagnostic.message_primary))
  c.execute("LOAD 'auto_explain'")
  for setting in ("SET LOCAL auto_explain.log_min_duration=0","SET LOCAL auto_explain.log_analyze=on","SET LOCAL auto_explain.log_nested_statements=on","SET LOCAL auto_explain.log_buffers=on","SET LOCAL auto_explain.log_format=json","SET LOCAL auto_explain.log_level=notice","SET LOCAL statement_timeout='6000ms'"):
   c.execute(setting)
  c.execute('SET LOCAL SESSION AUTHORIZATION huahai_admin_login')
  c.execute("SELECT iam.authorize_request(%s,'telemetry.read',NULL,NULL)",(s.repo._current_token_hash.get(),)).fetchone()
  explained=c.execute('SELECT admin_rpc.pond_channel_latest_telemetry(%s,%s,NULL,200)',(scene.s.ids['ua'],gw)).fetchone()[0]
  assert explained==rows
  c.rollback()
 plans=[]
 def nodes(plan):
  yield {key:plan[key] for key in ('Node Type','Index Name','Relation Name','Actual Rows','Actual Loops','Shared Hit Blocks','Shared Read Blocks') if key in plan}
  for child in plan.get('Plans',[]):yield from nodes(child)
 for notice in notices:
  if '{' not in notice:continue
  try:detail=json.loads(notice[notice.index('{'):])
  except json.JSONDecodeError:continue
  if isinstance(detail,dict) and 'Plan'in detail:
   selected_nodes=list(nodes(detail['Plan']))
   if any(node.get('Relation Name')=='channel_ingest' for node in selected_nodes):plans.append(selected_nodes)
 assert any(node.get('Index Name')=='collection_channel_latest_verified_scan' for plan in plans for node in plan)
 (ART/'explain-index.json').write_text(json.dumps({'nested_plans':plans,'verified_latest_index_used':True,'production_access':False},indent=2)+'\n')
 t=time.monotonic();history_timeout=False
 try:
  s.repo._protected_rpc('telemetry.read','SELECT admin_rpc.pond_channel_telemetry(%s::uuid,%s::uuid,NULL,NULL,200,NULL)',(scene.s.ids['ua'],gw),statement_timeout_ms=1500)
 except MetadataRepositoryError as error:
  assert isinstance(error.__cause__,psycopg.errors.QueryCanceled);history_timeout=True
 proof={'samples':3001,'latest_seconds':round(latest_seconds,4),'history_seconds':round(time.monotonic()-t,4),'history_timeout_at_ms':1500 if history_timeout else None,'latest_event_preserved':True,'synthetic_only':True}
 (ART/'performance.json').write_text(json.dumps(proof,indent=2)+'\n');print(json.dumps(proof))
