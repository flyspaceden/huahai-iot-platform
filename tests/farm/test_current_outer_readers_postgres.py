from pathlib import Path
from datetime import timedelta,datetime,UTC
from uuid import uuid4
from hashlib import sha256
import json,time,psycopg,pytest
from psycopg.types.json import Jsonb
from test_pond_latest_admin_postgres import current_scene,collection_scene,maps_scene,isolated_scene,store,new_version
from test_pond_maps_postgres import guarded_connections
ROOT=Path(__file__).resolve().parents[2]
H=ROOT/'.local/current-callers-fast-20261111'

@pytest.fixture(scope='module',autouse=True)
def prerequisites():
 owner,_=guarded_connections()
 if not __import__('os').environ.get('HUAI_POND_LATEST_ADMIN_DSN_FILE'):pytest.skip('需要显式隔离库admin登录DSN')
 H.mkdir(parents=True,exist_ok=True)
 made=[]
 with owner() as c:
  if c.execute("SELECT to_regprocedure('farm.screen_pond_current_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)') IS NOT NULL").fetchone()[0]:pytest.skip('需要尚未应用174的隔离审计库')
  for sig,name in [('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)','172_pond_channel_latest_telemetry.sql'),('farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)','173_current_channel_early_stop.sql')]:
   if c.execute('SELECT to_regprocedure(%s) IS NULL',(sig,)).fetchone()[0]:
    c.execute((ROOT/'sql/postgresql/farm'/name).read_text());made.append(name)
 yield
 with owner() as c:
  for name in reversed(made):c.execute((ROOT/'sql/postgresql/farm/rollback'/name).read_text())

def owner(scene):return scene.s.owner()
def run_schema(scene,name):
 with owner(scene) as c:
  path=ROOT/'sql/postgresql/farm'
  if name.endswith('.rollback.sql'):path=path/'rollback';name=name.replace('.rollback.sql','.sql')
  c.execute((path/name).read_text())
def capture(s,*,legacy=False):
 scene=s.scene;ids=scene.s.ids;gw=scene.gateways[0];dev=scene.payloads[gw]['config']['devices'][0];channel=dev['channels'][0]['channel_id'];results={};plans=[];active_case={'name':None}
 with owner(scene) as c:
  try:
   c.execute("LOAD 'auto_explain'")
   def notice(diag):
    try:
     text=diag.message_primary;item=json.loads(text[text.index('{'):])
     if 'WITH gateway_scope' in item.get('Query Text','') or 'current_rows.*' in item.get('Query Text',''):
      plans.append({'case':active_case['name'],**item})
    except Exception:pass
   c.add_notice_handler(notice)
   foreign={key:str(uuid4()) for key in ('org','station','group','unit')}
   c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'隔离公司范围测试')",(foreign['org'],))
   c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",(foreign['org'],))
   c.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) VALUES(%s,%s,%s,'隔离公司基地','AQUACULTURE')",(foreign['station'],foreign['org'],'OUTER-'+uuid4().hex))
   c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s",(foreign['station'],))
   c.execute("INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'隔离公司管理组')",(foreign['group'],foreign['org'],foreign['station']))
   c.execute("INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) VALUES(%s,%s,%s,%s,'POND','隔离公司塘')",(foreign['unit'],foreign['org'],foreign['station'],foreign['group']))
   for setting in ("SET LOCAL auto_explain.log_min_duration=0","SET LOCAL auto_explain.log_analyze=on","SET LOCAL auto_explain.log_timing=off","SET LOCAL auto_explain.log_nested_statements=on","SET LOCAL auto_explain.log_buffers=on","SET LOCAL auto_explain.log_format=json","SET LOCAL auto_explain.log_level=notice","SET LOCAL log_min_messages=warning","SET LOCAL statement_timeout='15s'","SET LOCAL jit=off"):
    c.execute(setting)
   c.execute('SET LOCAL SESSION AUTHORIZATION huahai_farm_runtime')
   c.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",(ids['user'],ids['org']))
   cases={'screen_true':(None,None,True,None,None,None,None,None,None,False),'screen_false':(int((s.now-timedelta(hours=1)).timestamp()*1000),int(s.now.timestamp()*1000),False,gw,channel,41206,None,None,None,False),'screen_null':(None,None,None,None,None,None,None,None,None,False),'unregistered':(None,None,True,None,None,None,None,None,None,True)}
   for name,(start,end,latest,gateway,ch,metric,point,physical,asset,unreg) in cases.items():
    active_case['name']=name
    try:
     with c.transaction():
      t=time.monotonic();rows=c.execute('SELECT farm.screen_pond_telemetry(%s::uuid,%s::integer,%s::bigint,%s::bigint,%s::boolean,%s::uuid,%s::text,%s::uuid,%s::uuid,%s::text,48,NULL::text,%s::boolean)',(ids['ua'],metric,start,end,latest,gateway,ch,point,physical,asset,unreg)).fetchone()[0]
      results[name]={'data':rows,'seconds':round(time.monotonic()-t,4)}
    except psycopg.Error as e:results[name]={'error':e.sqlstate,'reason':e.diag.message_primary}
   for unit_name,unit in [('other_pond',ids['ub']),('foreign_pond',foreign['unit']),('missing_pond',str(uuid4()))]:
    try:
     with c.transaction():results[unit_name]={'data':c.execute('SELECT farm.screen_pond_telemetry(%s::uuid,NULL::integer,NULL::bigint,NULL::bigint,true,NULL::uuid,NULL::text,NULL::uuid,NULL::uuid,NULL::text,48,NULL::text,false)',(unit,)).fetchone()[0]}
    except psycopg.Error as e:results[unit_name]={'error':e.sqlstate,'reason':e.diag.message_primary}
   active_case['name']='overview'
   results['overview']={'data':c.execute('SELECT farm.overview_iot(%s::uuid[],%s::uuid[],%s::integer[])',([ids['ua']],[],[41206,41201])).fetchone()[0]}
   if not legacy:
    c.execute('SET LOCAL SESSION AUTHORIZATION DEFAULT');c.execute('SET LOCAL SESSION AUTHORIZATION huahai_admin_login')
    for action in ('gateway.read','sensor.read','telemetry.read'):
     active_case['name']='catalog_'+action
     c.execute('SELECT iam.authorize_request(%s,%s,NULL,NULL)',(s.repo._current_token_hash.get(),action)).fetchone()
     results['catalog_'+action]={'data':c.execute('SELECT admin_rpc.pond_gateway_catalog_for_action(%s::uuid,%s)',(ids['ua'],action)).fetchone()[0]}
  finally:c.rollback()
 return results,plans

def compare(old,new):
 for name in old:
  assert {k:v for k,v in old[name].items() if k!='seconds'}=={k:v for k,v in new[name].items() if k!='seconds'},name

def plan_scans(plans):
 def nodes(plan):
  yield plan
  for child in plan.get('Plans',[]):yield from nodes(child)
 return [{k:n.get(k) for k in ('Index Name','Actual Rows','Actual Loops','Shared Hit Blocks','Shared Read Blocks')} for p in plans for n in nodes(p['Plan']) if n.get('Index Name')=='collection_channel_latest_verified_scan' and n.get('Actual Loops',0)>0]

def test_current_wrappers_false_null_scope_and_plan(current_scene):
 s=current_scene;scene=s.scene
 first=store(s,s.now-timedelta(seconds=20),6.6);second=store(s,s.now-timedelta(seconds=20),None,channel=1,quality='BAD');store(s,s.now-timedelta(seconds=5),999,binding=999)
 with owner(scene) as c:
  frozen=c.execute('SELECT frozen FROM iot.channel_ingest WHERE event_id=ANY(%s::uuid[])',( [first,second],)).fetchall();values=[]
  for base, in frozen:
   for n in range(600):
    event=str(uuid4());when=int((s.now-timedelta(seconds=30+n)).timestamp()*1000);values.append((event,scene.gateways[0],scene.s.ids['a'],event,'a'*64,Jsonb({**base,'value':n/100}),'wrappers-'+event,when,when))
  with c.cursor() as cur:cur.executemany("INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",values)
 old,oldplans=capture(s)
 assert old['screen_true']['data'] and any(r.get('original',{}).get('quality')=='BAD' and r['original']['value_text'] is None for r in old['screen_true']['data'])
 for case in ('foreign_pond','missing_pond'):
  assert old[case].get('reason')=='HUAI_REASON:RESOURCE_NOT_FOUND',old[case]
 try:
  run_schema(scene,'174_current_outer_readers.sql');new,newplans=capture(s);compare(old,new)
  scans=plan_scans(newplans);assert scans and max(row['Actual Rows'] for row in scans)<12,scans
  assert len(new['screen_true']['data'])==2
  for case,expected in [('screen_true',(True,False)),('screen_false',(False,True))]:
   plans=[p for p in newplans if p['case']==case and 'current_rows.*' in p.get('Query Text','')]
   assert len(plans)==1,(case,len(plans))
   def branch_nodes(node):
    yield node
    for child in node.get('Plans',[]):yield from branch_nodes(child)
   branches={n.get('Alias'):n.get('Actual Loops',0)>0 for n in branch_nodes(plans[0]['Plan']) if n.get('Node Type')=='Function Scan' and n.get('Alias') in {'current_rows','original_rows'}}
   assert (branches.get('current_rows'),branches.get('original_rows'))==expected,(case,branches)
  result={'equivalent_cases':list(old),'before_scans':plan_scans(oldplans),'after_scans':scans,'before_current_seconds':old['screen_true']['seconds'],'after_current_seconds':new['screen_true']['seconds'],'bad_null_kept':True,'full_history_false_unchanged':True,'null_validation_unchanged':True}
  (H/'fixture-proof.json').write_text(json.dumps(result,indent=2)+'\n');(H/'after-plans.json').write_text(json.dumps(newplans,indent=2)+'\n');print(json.dumps(result),flush=True)
 finally:run_schema(scene,'174_current_outer_readers.rollback.sql')

def test_legacy_explicit_binding_and_no_cross_pond(collection_scene):
 from types import SimpleNamespace
 scene=collection_scene;s=SimpleNamespace(scene=scene,now=datetime.now(UTC));gw=scene.gateways[0];point=scene.payloads[gw]['config']['devices'][0]['point_id']
 with owner(scene) as c:
  c.execute("INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) SELECT %s,%s,'legacy synthetic',created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",(point,scene.s.ids['a'],gw))
  c.execute('INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)',(scene.s.ids['org'],scene.s.ids['a'],scene.s.ids['ua'],point,s.now-timedelta(days=1)))
 store(s,s.now-timedelta(seconds=20),2.2)
 old,_=capture(s,legacy=True);assert old['screen_true']['data'],old
 try:
  run_schema(scene,'174_current_outer_readers.sql');new,_=capture(s,legacy=True);compare(old,new)
  assert new['other_pond']['data']==[]
  (H/'legacy-proof.json').write_text(json.dumps({'equivalent_cases':list(old),'legacy_positive_rows':len(new['screen_true']['data']),'other_pond_empty':True},indent=2)+'\n')
 finally:run_schema(scene,'174_current_outer_readers.rollback.sql')


def test_reported_phase_and_missing_current_sample_preserved(current_scene):
 s=current_scene;store(s,s.now-timedelta(seconds=20),4.4)
 new_version(s)
 old,_=capture(s)
 try:
  run_schema(s.scene,'174_current_outer_readers.sql');new,_=capture(s);compare(old,new)
  assert old['screen_true']['data']
 finally:run_schema(s.scene,'174_current_outer_readers.rollback.sql')
 with owner(s.scene) as c:
  c.execute("UPDATE iot.sensor_configuration_state SET reported_revision=2,reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=2),sync_status='APPLIED' WHERE gateway_id=%s",(s.scene.gateways[0],s.scene.gateways[0]))
 old,_=capture(s)
 try:
  run_schema(s.scene,'174_current_outer_readers.sql');new,_=capture(s);compare(old,new)
  assert new['screen_true']['data']==[]
  (H/'phase-proof.json').write_text(json.dumps({'desired_not_applied_equal':True,'reported_without_new_sample_equal':True,'missing_value_not_zero':True},indent=2)+'\n')
 finally:run_schema(s.scene,'174_current_outer_readers.rollback.sql')
