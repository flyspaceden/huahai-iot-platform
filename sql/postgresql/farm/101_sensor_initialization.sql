-- 本人本次新探头的窄配置权。无历史回填、实际安装、设备发送或旧权限扩张。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
GRANT USAGE ON SCHEMA farm TO huahai_config_dispatch_owner;
CREATE TABLE farm.sensor_initializations (
 initialization_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 organization_id uuid NOT NULL REFERENCES iot.organizations,station_id uuid NOT NULL REFERENCES iot.stations,
 unit_id uuid NOT NULL REFERENCES farm.production_units,gateway_id uuid NOT NULL REFERENCES iot.gateways,
 owner_id uuid NOT NULL REFERENCES iam.admin_users,asset_id text NOT NULL UNIQUE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 120),point_id uuid NOT NULL REFERENCES iot.measurement_points,
 point_name text NOT NULL,template_id text NOT NULL,template_version bigint NOT NULL,
 template jsonb NOT NULL,model jsonb NOT NULL,channel_ids jsonb NOT NULL,
 version bigint NOT NULL DEFAULT 1 CHECK(version>0),phase text NOT NULL DEFAULT 'DRAFT' CHECK(phase IN('DRAFT','CONFIGURED','COMPLETE')),
 base_revision bigint NOT NULL,target_revision bigint,target_hash text,new_device jsonb,new_device_config jsonb,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),configured_at timestamptz,
 create_key text NOT NULL CHECK(create_key~'^[0-9a-f]{64}$'),create_hash text NOT NULL CHECK(create_hash~'^[0-9a-f]{64}$'),
 UNIQUE(owner_id,create_key)
);
CREATE INDEX sensor_initial_pending ON farm.sensor_initializations(gateway_id,initialization_id) WHERE phase='CONFIGURED';
CREATE INDEX sensor_initial_owner ON farm.sensor_initializations(owner_id,unit_id,initialization_id);
CREATE TABLE farm.sensor_initial_submissions (
 initialization_id uuid NOT NULL REFERENCES farm.sensor_initializations,owner_id uuid NOT NULL REFERENCES iam.admin_users,
 key_hash text NOT NULL CHECK(key_hash~'^[0-9a-f]{64}$'),request_hash text NOT NULL CHECK(request_hash~'^[0-9a-f]{64}$'),
 summary jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),PRIMARY KEY(owner_id,key_hash)
);
CREATE TABLE farm.sensor_initial_completions (
 initialization_id uuid PRIMARY KEY REFERENCES farm.sensor_initializations,
 submission_revision bigint NOT NULL,submission_hash text NOT NULL,applied_revision bigint NOT NULL,applied_hash text NOT NULL,
 ack_id uuid NOT NULL REFERENCES iot.sensor_control_acks,ingest_id uuid NOT NULL REFERENCES iot.channel_ingest,
 physical_asset_id uuid NOT NULL REFERENCES farm.physical_sensor_assets,channel_instance_id uuid NOT NULL REFERENCES farm.sensor_channel_instances,
 ack_at timestamptz NOT NULL,sample_observed_at timestamptz NOT NULL,completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 source_type text NOT NULL CHECK(source_type IN('DEVICE','TEST_GENERATOR')),test_only boolean NOT NULL,
 CHECK((source_type='TEST_GENERATOR')=test_only)
);
DO $$ DECLARE t text;BEGIN
 FOREACH t IN ARRAY ARRAY['sensor_initializations','sensor_initial_submissions','sensor_initial_completions'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_admin_login,huahai_farm_runtime',t);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner',t);
  EXECUTE format('CREATE POLICY sensor_initial_internal ON farm.%I TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner USING(true) WITH CHECK(true)',t);
 END LOOP;
END $$;
GRANT UPDATE(version,phase,target_revision,target_hash,new_device,new_device_config,configured_at) ON farm.sensor_initializations
 TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner;
CREATE FUNCTION farm.sensor_initial_immutable() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF TG_OP='DELETE' OR TG_TABLE_NAME<>'sensor_initializations' THEN RAISE EXCEPTION 'HUAI_REASON:IMMUTABLE_EVIDENCE'; END IF;
 IF (to_jsonb(NEW)-ARRAY['version','phase','target_revision','target_hash','new_device','new_device_config','configured_at'])
  IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['version','phase','target_revision','target_hash','new_device','new_device_config','configured_at'])
  OR NEW.version<>OLD.version+1 OR OLD.phase='COMPLETE' THEN RAISE EXCEPTION 'HUAI_REASON:IMMUTABLE_EVIDENCE'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION farm.sensor_initial_immutable() FROM PUBLIC;
CREATE TRIGGER sensor_initial_immutable BEFORE UPDATE OR DELETE ON farm.sensor_initializations FOR EACH ROW EXECUTE FUNCTION farm.sensor_initial_immutable();
CREATE TRIGGER sensor_initial_immutable BEFORE UPDATE OR DELETE ON farm.sensor_initial_submissions FOR EACH ROW EXECUTE FUNCTION farm.sensor_initial_immutable();
CREATE TRIGGER sensor_initial_immutable BEFORE UPDATE OR DELETE ON farm.sensor_initial_completions FOR EACH ROW EXECUTE FUNCTION farm.sensor_initial_immutable();

-- 只供固定内部函数锁定这一盒；调用者登录角色不可调用，也不返回盒子字段。
CREATE FUNCTION farm.sensor_initial_lock_gateway(target uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN PERFORM 1 FROM iot.gateways WHERE gateway_id=target FOR UPDATE; END $$;
ALTER FUNCTION farm.sensor_initial_lock_gateway(uuid) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION farm.sensor_initial_lock_gateway(uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.sensor_initial_lock_gateway(uuid) TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner;
CREATE FUNCTION farm.sensor_initial_ack(target uuid,revision_value bigint,hash_value text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT jsonb_build_object('ack_id',a.ack_id,'ack_at',a.received_at,'revision',a.revision,'payload_hash',a.payload_hash)
 FROM iot.sensor_control_acks a WHERE a.gateway_id=target AND a.revision=revision_value AND a.payload_hash=hash_value
  AND a.accepted AND a.advanced AND a.status IN('APPLIED','APPLIED_WITH_WARNINGS') ORDER BY a.received_at,a.ack_id LIMIT 1
$$;
ALTER FUNCTION farm.sensor_initial_ack(uuid,bigint,text) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION farm.sensor_initial_ack(uuid,bigint,text) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.sensor_initial_ack(uuid,bigint,text) TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner;

CREATE FUNCTION admin_rpc.sensor_initial_begin(selected_unit uuid,target uuid,task uuid DEFAULT NULL,writing boolean DEFAULT false) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam AS $$
DECLARE actor uuid;item jsonb;identity jsonb;job farm.sensor_initializations%ROWTYPE;
BEGIN
 actor:=iam.require_capability('sensor.create');item:=admin_rpc.require_pond(selected_unit,'sensor.create');
 IF writing AND item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF task IS NOT NULL THEN
  SELECT * INTO job FROM farm.sensor_initializations WHERE initialization_id=task AND owner_id=actor AND unit_id=selected_unit;
  IF job.initialization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF target IS NOT NULL AND target<>job.gateway_id THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  target:=job.gateway_id;
 END IF;
 IF writing THEN PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0)); END IF;
 identity:=farm.pond_configuration_identity(target,selected_unit);
 IF identity IS NULL OR identity->>'organization_id' IS DISTINCT FROM item->>'organization_id'
  OR identity->>'station_id' IS DISTINCT FROM item->>'station_id' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM set_config('farm.organization_id',item->>'organization_id',true),
  set_config('huai.sensor_initial_gateway',target::text,true),set_config('huai.sensor_initial_unit',selected_unit::text,true),
  set_config('huai.sensor_initial_actor',actor::text,true),set_config('huai.sensor_initial_task',coalesce(task::text,''),true);
 IF writing THEN
  PERFORM farm.sensor_initial_lock_gateway(target);
  IF farm.pond_configuration_identity(target,selected_unit) IS DISTINCT FROM identity THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_CONTEXT_CHANGED'; END IF;
  IF task IS NOT NULL THEN PERFORM 1 FROM farm.sensor_initializations WHERE initialization_id=task FOR UPDATE; END IF;
 END IF;
 RETURN identity;
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_allowed(target uuid,writing boolean) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam AS $$
DECLARE actor uuid;selected_unit uuid;identity jsonb;job farm.sensor_initializations%ROWTYPE;
BEGIN
 IF target::text IS DISTINCT FROM current_setting('huai.sensor_initial_gateway',true) THEN RETURN false; END IF;
 actor:=iam.require_capability('sensor.create');selected_unit:=nullif(current_setting('huai.sensor_initial_unit',true),'')::uuid;
 IF actor::text IS DISTINCT FROM current_setting('huai.sensor_initial_actor',true) THEN RETURN false; END IF;
 PERFORM admin_rpc.require_pond(selected_unit,'sensor.create');identity:=farm.pond_configuration_identity(target,selected_unit);
 IF identity IS NULL THEN RETURN false; END IF;
 IF writing THEN
  SELECT * INTO job FROM farm.sensor_initializations WHERE initialization_id=nullif(current_setting('huai.sensor_initial_task',true),'')::uuid;
  IF job.initialization_id IS NULL OR job.owner_id<>actor OR job.unit_id<>selected_unit OR job.gateway_id<>target OR job.phase='COMPLETE' THEN RETURN false; END IF;
 END IF;
 RETURN true;
EXCEPTION WHEN raise_exception OR invalid_text_representation THEN RETURN false;
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_technical_station(target uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE gateway uuid;selected_unit uuid;identity jsonb;
BEGIN
 gateway:=nullif(current_setting('huai.sensor_initial_gateway',true),'')::uuid;
 selected_unit:=nullif(current_setting('huai.sensor_initial_unit',true),'')::uuid;
 IF gateway IS NULL OR NOT admin_rpc.sensor_initial_allowed(gateway,false) THEN RETURN false; END IF;
 identity:=farm.pond_configuration_identity(gateway,selected_unit);
 RETURN identity->>'technical_station_id'=target::text;
EXCEPTION WHEN invalid_text_representation THEN RETURN false;
END $$;
DO $$ DECLARE s text;BEGIN FOREACH s IN ARRAY ARRAY['admin_rpc.sensor_initial_begin(uuid,uuid,uuid,boolean)',
 'admin_rpc.sensor_initial_allowed(uuid,boolean)','admin_rpc.sensor_initial_technical_station(uuid)'] LOOP
 EXECUTE 'ALTER FUNCTION '||s||' OWNER TO huahai_admin_data_rpc_owner';
 EXECUTE 'REVOKE ALL ON FUNCTION '||s||' FROM PUBLIC,huahai_admin_login,huahai_farm_runtime';END LOOP;END $$;
CREATE POLICY sensor_initial_gateway ON iot.gateways TO huahai_admin_data_rpc_owner USING(admin_rpc.sensor_initial_allowed(gateway_id,false)) WITH CHECK(false);
CREATE POLICY sensor_initial_station ON iot.stations TO huahai_admin_data_rpc_owner USING(admin_rpc.sensor_initial_technical_station(station_id)) WITH CHECK(false);
CREATE POLICY sensor_initial_baseline ON iot.sensor_app_gateway_baselines FOR SELECT TO huahai_admin_data_rpc_owner USING(admin_rpc.sensor_initial_allowed(gateway_id,false));
DO $$ DECLARE t text;BEGIN
 FOREACH t IN ARRAY ARRAY['sensor_configuration_versions','sensor_configuration_state','sensor_configuration_writes','sensor_configuration_channel_identity'] LOOP
  EXECUTE format('CREATE POLICY sensor_initial_row ON iot.%I TO huahai_admin_data_rpc_owner USING(admin_rpc.sensor_initial_allowed(gateway_id,false)) WITH CHECK(admin_rpc.sensor_initial_allowed(gateway_id,true))',t);
 END LOOP;
END $$;

-- 原journal的精确受限副本；原CAS/幂等/模板/指标/绑定/审计逻辑保留，默认路径不改。
DO $$ DECLARE item record;definition text;marker text;replacement text;BEGIN
 FOR item IN SELECT * FROM (VALUES
 ('admin_rpc.sensor_configuration_get_pond_core_097(uuid)','admin_rpc','sensor_configuration_get_pond_core_097','sensor_initial_get_core'),
 ('admin_rpc.sensor_configuration_replay_pond_core_097(uuid,text,text)','admin_rpc','sensor_configuration_replay_pond_core_097','sensor_initial_replay_core'),
 ('admin_rpc.sensor_configuration_save_pond_core_097(uuid,bigint,text,text,text,text,uuid)','admin_rpc','sensor_configuration_save_pond_core_097','sensor_initial_save_core'),
 ('iot.sensor_configuration_metric_check_pond_core_097(uuid,jsonb)','iot','sensor_configuration_metric_check_pond_core_097','sensor_initial_metric_core'),
 ('farm.collection_reconcile_saved_configuration_pond_core_097(uuid,bigint)','farm','collection_reconcile_saved_configuration_pond_core_097','sensor_initial_lineage_core')) x(signature,schema_name,old_name,new_name) LOOP
  IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=to_regprocedure(item.signature)
   AND p.prosecdef AND r.rolname='huahai_admin_data_rpc_owner') THEN RAISE EXCEPTION '101 core owner/signature mismatch'; END IF;
  definition:=pg_get_functiondef(to_regprocedure(item.signature));
  marker:=format('CREATE OR REPLACE FUNCTION %s.%s(',item.schema_name,item.old_name);
  IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '101 header mismatch'; END IF;
  definition:=replace(definition,marker,format('CREATE OR REPLACE FUNCTION %s.%s(',item.schema_name,item.new_name));
  marker:='admin_rpc.pond_configuration_allowed(target,';
  IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '101 gate mismatch'; END IF;
  definition:=replace(definition,marker,'admin_rpc.sensor_initial_allowed(target,');
  definition:=replace(replace(definition,$m$iam.require_capability('gateway.read')$m$,$m$iam.require_capability('sensor.create')$m$),
   $m$iam.require_capability('gateway.update')$m$,$m$iam.require_capability('sensor.create')$m$);
  IF item.schema_name='farm' THEN
   marker:=$m$transaction_id=txid_current() AND action='gateway.update'$m$;
   IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '101 lineage actor mismatch'; END IF;
   definition:=replace(definition,marker,$m$transaction_id=txid_current() AND action='sensor.create'$m$);
  END IF;
  IF item.new_name='sensor_initial_save_core' THEN
   FOREACH marker IN ARRAY ARRAY['admin_rpc.sensor_configuration_replay_pond_core_097','iot.sensor_configuration_metric_check_pond_core_097'] LOOP
    IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '101 journal dependency mismatch'; END IF;
   END LOOP;
   definition:=replace(replace(definition,'admin_rpc.sensor_configuration_replay_pond_core_097','admin_rpc.sensor_initial_replay_core'),
    'iot.sensor_configuration_metric_check_pond_core_097','iot.sensor_initial_metric_core');
  END IF;
  EXECUTE definition;
  EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_admin_data_rpc_owner',replace(item.signature,item.old_name,item.new_name));
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC,huahai_admin_login,huahai_farm_runtime',replace(item.signature,item.old_name,item.new_name));
 END LOOP;
END $$;
CREATE OR REPLACE FUNCTION farm.collection_saved_configuration_lineage() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,admin_rpc AS $$
BEGIN
 IF admin_rpc.sensor_initial_allowed(NEW.gateway_id,true) THEN PERFORM farm.sensor_initial_lineage_core(NEW.gateway_id,NEW.revision);
 ELSIF admin_rpc.pond_configuration_allowed(NEW.gateway_id,true) THEN PERFORM farm.collection_reconcile_saved_configuration_pond_core_097(NEW.gateway_id,NEW.revision);
 ELSE PERFORM farm.collection_reconcile_saved_configuration(NEW.gateway_id,NEW.revision); END IF;
 RETURN NEW;
END $$;

CREATE FUNCTION admin_rpc.sensor_initial_job(task uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot,admin_rpc AS $$
DECLARE j farm.sensor_initializations%ROWTYPE;c farm.sensor_initial_completions%ROWTYPE;state iot.sensor_configuration_state%ROWTYPE;
DECLARE editable boolean;identity jsonb;ack jsonb;current_body jsonb;current_device jsonb;identity_current boolean:=true;
BEGIN
 SELECT * INTO j FROM farm.sensor_initializations WHERE initialization_id=task;
 IF j.initialization_id IS NULL THEN RETURN NULL; END IF;
 SELECT * INTO c FROM farm.sensor_initial_completions WHERE initialization_id=task;
 identity:=farm.pond_configuration_identity(j.gateway_id,j.unit_id);
 editable:=c.initialization_id IS NULL AND identity IS NOT NULL;
 -- 不读取全盒runtime；终态仅冻结证据，不成为遥测入口。
 IF c.initialization_id IS NULL AND identity IS NOT NULL THEN
  SELECT * INTO state FROM iot.sensor_configuration_state WHERE gateway_id=j.gateway_id;
  SELECT canonical_payload::jsonb INTO current_body FROM iot.sensor_configuration_versions WHERE gateway_id=j.gateway_id AND revision=state.desired_revision;
  SELECT d INTO current_device FROM jsonb_array_elements(current_body->'devices') d WHERE d->>'asset_id'=j.asset_id;
  IF j.target_revision IS NOT NULL THEN
   identity_current:=current_device IS NOT NULL AND current_device->>'point_id'=j.point_id::text AND current_device->'template'=j.template
    AND (SELECT jsonb_object_agg(c->>'channel_key',c->>'channel_id') FROM jsonb_array_elements(current_device->'channels') c)=j.channel_ids;
   editable:=editable AND identity_current;
  END IF;
  IF current_device=j.new_device AND state.reported_revision=state.desired_revision THEN
   ack:=farm.sensor_initial_ack(j.gateway_id,state.reported_revision,state.reported_hash::text);
  END IF;
 END IF;
 RETURN jsonb_build_object('mode','SENSOR_INITIALIZATION','organization_id',j.organization_id,'station_id',j.station_id,
  'unit_id',j.unit_id,'gateway_id',j.gateway_id,'control_eligible',false,'initialization_id',task,'asset_id',j.asset_id,
  'name',j.name,'point',jsonb_build_object('point_id',j.point_id,'name',j.point_name),'model',j.model,
  'phase',j.phase,'version',j.version,'can_edit',editable,'read_only',NOT editable,'created_at',j.created_at,
  'new_device_config',j.new_device_config,'configuration',jsonb_build_object('base_revision',j.base_revision,
   'target_revision',j.target_revision,'reported_revision',CASE WHEN c.initialization_id IS NOT NULL THEN c.applied_revision ELSE state.reported_revision END,
   'sync_status',CASE WHEN c.initialization_id IS NOT NULL THEN 'APPLIED' ELSE coalesce(state.sync_status,'UNAVAILABLE') END,
   'application_state',CASE WHEN c.initialization_id IS NOT NULL OR ack IS NOT NULL THEN 'APPLIED' WHEN NOT identity_current THEN 'CONTEXT_CHANGED' ELSE 'PENDING' END),
  'acceptance',jsonb_build_object('state',CASE WHEN c.initialization_id IS NOT NULL THEN 'COMPLETE' ELSE 'PENDING' END,
   'accepted_ack',c.initialization_id IS NOT NULL OR ack IS NOT NULL,'valid_sample',c.initialization_id IS NOT NULL,
   'ack_at',coalesce(to_jsonb(c.ack_at),ack->'ack_at'),'sample_observed_at',c.sample_observed_at,
   'completed_at',c.completed_at,'source_type',c.source_type,'test_only',c.test_only));
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_get(task uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,admin_rpc,iam AS $$
DECLARE actor uuid;j farm.sensor_initializations%ROWTYPE;
BEGIN
 actor:=iam.require_capability('sensor.create');PERFORM admin_rpc.require_pond(selected_unit,'sensor.create');
 SELECT * INTO j FROM farm.sensor_initializations WHERE initialization_id=task AND owner_id=actor AND unit_id=selected_unit;
 IF j.initialization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 -- 当前归属变化只使本人任务只读，绝不读取新塘设备资料。
 IF farm.pond_configuration_identity(j.gateway_id,selected_unit) IS NOT NULL THEN
  PERFORM admin_rpc.sensor_initial_begin(selected_unit,j.gateway_id,task,false);
 END IF;
 RETURN admin_rpc.sensor_initial_job(task);
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_list(selected_unit uuid,target uuid,maximum integer,after_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,admin_rpc,iam AS $$
DECLARE actor uuid;items jsonb;more boolean;last_id uuid;
BEGIN
 actor:=iam.require_capability('sensor.create');PERFORM admin_rpc.require_pond(selected_unit,'sensor.create');
 IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 200 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 WITH page AS(SELECT initialization_id FROM farm.sensor_initializations WHERE owner_id=actor AND unit_id=selected_unit
  AND (target IS NULL OR gateway_id=target) AND (after_id IS NULL OR initialization_id>after_id) ORDER BY initialization_id LIMIT maximum+1)
 SELECT coalesce(jsonb_agg(admin_rpc.sensor_initial_get(initialization_id,selected_unit) ORDER BY initialization_id) FILTER(WHERE n<=maximum),'[]'),
  coalesce(bool_or(n>maximum),false),(array_agg(initialization_id ORDER BY initialization_id) FILTER(WHERE n<=maximum))[maximum]
 INTO items,more,last_id FROM(SELECT *,row_number() OVER(ORDER BY initialization_id) n FROM page) p;
 RETURN jsonb_build_object('unit_id',selected_unit,'items',items,'has_more',more,'next_cursor',CASE WHEN more THEN last_id ELSE NULL END);
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_bundle(selected_unit uuid,target uuid,task uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot,admin_rpc,iam AS $$
DECLARE identity jsonb;snapshot jsonb;points jsonb;models jsonb;buses jsonb;baseline jsonb;options jsonb;j farm.sensor_initializations%ROWTYPE;
DECLARE initial_allowed boolean;ready boolean;reason text;
BEGIN
 identity:=admin_rpc.sensor_initial_begin(selected_unit,target,task,false);target:=(identity->>'gateway_id')::uuid;
 snapshot:=admin_rpc.sensor_initial_get_core(target);
 points:=farm.pond_point_options(selected_unit,clock_timestamp());
 IF jsonb_array_length(points)>1000 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_LIMIT'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('template_id',v.template_id,'version',v.version,'model_name',v.model_name,'manufacturer',v.manufacturer,
  'outputs',(SELECT jsonb_agg(jsonb_build_object('channel_key',o->>'channel_key','metric_code',(o->>'metric_code')::int,
   'metric_name',coalesce(m.name,o->>'channel_key'),'unit',o->>'unit') ORDER BY o->>'channel_key')
   FROM jsonb_array_elements(v.canonical_template->'outputs') o LEFT JOIN iot.metric_definitions m ON m.code=(o->>'metric_code')::int)) ORDER BY v.template_id,v.version),'[]')
 INTO models FROM(SELECT * FROM iot.sensor_template_versions WHERE organization_id=(identity->>'organization_id')::uuid ORDER BY template_id,version LIMIT 201) v;
 IF jsonb_array_length(models)>200 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_LIMIT'; END IF;
 initial_allowed:=(snapshot->>'desired_revision')::bigint=0 AND snapshot->>'payload' IS NULL
  AND NOT EXISTS(SELECT 1 FROM iot.sensor_configuration_versions WHERE gateway_id=target);
 ready:=initial_allowed OR (snapshot->>'sync_status'='APPLIED' AND snapshot->>'desired_revision'=snapshot->>'reported_revision');
 reason:=CASE WHEN ready THEN NULL ELSE 'SENSOR_INITIAL_BASE_NOT_READY' END;
 -- 旧探头必须已有可追溯的实物/归属，不借新任务补登记旧资产。
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(coalesce(snapshot->>'payload','{"devices":[]}')::jsonb->'devices') d
  WHERE NOT EXISTS(SELECT 1 FROM farm.physical_sensor_assets a WHERE a.origin_gateway_id=target AND a.origin_technical_asset_id=d->>'asset_id')) THEN
  ready:=false;reason:='EXISTING_SOURCE_UNPROVEN'; END IF;
 SELECT coalesce(jsonb_agg(b||jsonb_build_object('read_only',true,'occupied_addresses',
  (SELECT coalesce(jsonb_agg((d->>'modbus_address')::int ORDER BY (d->>'modbus_address')::int),'[]') FROM jsonb_array_elements(coalesce(snapshot->>'payload','{"devices":[]}')::jsonb->'devices') d
   WHERE d->>'bus_id'=b->>'bus_id')) ORDER BY b->>'bus_id'),'[]') INTO buses
 FROM jsonb_array_elements(CASE WHEN initial_allowed THEN '[{"bus_id":"rs485-1","baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}]'::jsonb
  ELSE coalesce(snapshot->>'payload','{"buses":[]}')::jsonb->'buses' END) b;
 SELECT jsonb_build_object('node_id',node_id,'technical_station_id',station_id,'organization_id',organization_id,
  'max_devices',max_devices,'max_channels',max_channels) INTO baseline FROM iot.sensor_app_gateway_baselines WHERE gateway_id=target;
 options:=jsonb_build_object('mode','SENSOR_INITIALIZATION','organization_id',identity->'organization_id','station_id',identity->'station_id',
  'unit_id',selected_unit,'gateway_id',target,'control_eligible',false,'can_create',ready,
  'readiness',jsonb_build_object('state',CASE WHEN ready THEN 'READY' ELSE 'BLOCKED' END,'reason_code',reason),
  'configuration',jsonb_build_object('revision',(snapshot->>'desired_revision')::bigint,'reported_revision',snapshot->'reported_revision','sync_status',snapshot->>'sync_status'),
  'buses',buses,'points',(SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',p->>'point_id','name',p->>'name')),'[]') FROM jsonb_array_elements(points) p),'models',models);
 IF task IS NOT NULL THEN SELECT * INTO j FROM farm.sensor_initializations WHERE initialization_id=task;
  IF j.target_revision IS NULL AND NOT ready THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_BASE_NOT_READY'; END IF;
 END IF;
 RETURN identity||jsonb_build_object('snapshot',snapshot,'baseline',baseline,'options',options,'initial_bus_allowed',initial_allowed,
  'job',CASE WHEN task IS NULL THEN NULL ELSE to_jsonb(j)||jsonb_build_object('can_edit',j.phase<>'COMPLETE') END,
  'public_job',CASE WHEN task IS NULL THEN NULL ELSE admin_rpc.sensor_initial_job(task) END);
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_create(body jsonb,key_value text,digest_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot,admin_rpc,iam AS $$
DECLARE actor uuid;identity jsonb;bundle jsonb;j farm.sensor_initializations%ROWTYPE;template_value iot.sensor_template_versions%ROWTYPE;
DECLARE model_value jsonb;point_value jsonb;ids jsonb;new_id uuid:=gen_random_uuid();
BEGIN
 actor:=iam.require_capability('sensor.create');
 IF jsonb_typeof(body)<>'object' OR body-ARRAY['unit_id','gateway_id','point_id','name','template_id','template_version']<>'{}'
  OR NOT body ?& ARRAY['unit_id','gateway_id','point_id','name','template_id','template_version']
  OR key_value IS NULL OR key_value !~ '^[0-9a-f]{64}$' OR digest_value IS NULL OR digest_value !~ '^[0-9a-f]{64}$'
  OR length(btrim(body->>'name')) NOT BETWEEN 1 AND 120 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 identity:=admin_rpc.sensor_initial_begin((body->>'unit_id')::uuid,(body->>'gateway_id')::uuid,NULL,true);
 PERFORM pg_advisory_xact_lock(hashtextextended(actor::text||':'||key_value,73101));
 SELECT * INTO j FROM farm.sensor_initializations WHERE owner_id=actor AND create_key=key_value;
 IF j.initialization_id IS NOT NULL THEN
  IF j.create_hash<>digest_value OR j.unit_id::text<>body->>'unit_id' OR j.gateway_id::text<>body->>'gateway_id' THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  RETURN admin_rpc.sensor_initial_job(j.initialization_id);
 END IF;
 bundle:=admin_rpc.sensor_initial_bundle((body->>'unit_id')::uuid,(body->>'gateway_id')::uuid,NULL);
 IF bundle#>>'{options,readiness,state}'<>'READY' THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_BASE_NOT_READY'; END IF;
 SELECT * INTO template_value FROM iot.sensor_template_versions WHERE organization_id=(identity->>'organization_id')::uuid
  AND template_id=body->>'template_id' AND version=(body->>'template_version')::bigint;
 SELECT p INTO point_value FROM jsonb_array_elements(bundle#>'{options,points}') p WHERE p->>'point_id'=body->>'point_id';
 SELECT m INTO model_value FROM jsonb_array_elements(bundle#>'{options,models}') m WHERE m->>'template_id'=body->>'template_id' AND m->>'version'=body->>'template_version';
 IF template_value.template_id IS NULL OR model_value IS NULL OR point_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT jsonb_object_agg(o->>'channel_key','ch-'||replace(gen_random_uuid()::text,'-','')) INTO ids FROM jsonb_array_elements(template_value.canonical_template->'outputs') o;
 INSERT INTO farm.sensor_initializations(initialization_id,organization_id,station_id,unit_id,gateway_id,owner_id,asset_id,name,
  point_id,point_name,template_id,template_version,template,model,channel_ids,base_revision,create_key,create_hash)
 VALUES(new_id,(identity->>'organization_id')::uuid,(identity->>'station_id')::uuid,(body->>'unit_id')::uuid,(body->>'gateway_id')::uuid,
  actor,'probe-'||replace(new_id::text,'-',''),btrim(body->>'name'),(body->>'point_id')::uuid,point_value->>'name',template_value.template_id,
  template_value.version,template_value.canonical_template,model_value,ids,(bundle#>>'{snapshot,desired_revision}')::bigint,key_value,digest_value);
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','sensor.initial.create','idempotency_key_hash',key_value,
  'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',clock_timestamp(),'organization_id',identity->'organization_id',
   'station_id',identity->'station_id','reason_code','SENSOR_INITIAL_CREATED')),'sensor_initialization',new_id::text,NULL,jsonb_build_object('initialization_id',new_id));
 RETURN admin_rpc.sensor_initial_job(new_id);
END $$;

CREATE FUNCTION admin_rpc.sensor_initial_validate(task uuid,selected_unit uuid,expected_task bigint,expected_config bigint,body jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE j farm.sensor_initializations%ROWTYPE;snapshot jsonb;prior jsonb;device jsonb;old_device jsonb;others jsonb;old_others jsonb;
DECLARE ch jsonb;old_ch jsonb;expected_binding bigint;initial_bus jsonb:='[{"bus_id":"rs485-1","baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}]';
BEGIN
 PERFORM admin_rpc.sensor_initial_begin(selected_unit,NULL,task,false);
 SELECT * INTO j FROM farm.sensor_initializations WHERE initialization_id=task;
 IF j.phase='COMPLETE' THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_CLOSED'; END IF;
 IF j.version IS DISTINCT FROM expected_task THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_VERSION_CONFLICT'; END IF;
 snapshot:=admin_rpc.sensor_initial_get_core(j.gateway_id);
 IF (snapshot->>'desired_revision')::bigint IS DISTINCT FROM expected_config THEN RAISE EXCEPTION 'HUAI_REASON:CONFIG_VERSION_CONFLICT'; END IF;
 prior:=(snapshot->>'payload')::jsonb;
 IF jsonb_typeof(body)<>'object' OR body->>'schema' IS DISTINCT FROM 'HH-CONFIG-v1'
  OR body->>'node_id' IS DISTINCT FROM snapshot->>'node_id' OR body-ARRAY['schema','revision','node_id','buses','devices']<>'{}'
  OR jsonb_typeof(body->'devices') IS DISTINCT FROM 'array' OR jsonb_typeof(body->'buses') IS DISTINCT FROM 'array'
  OR coalesce((body->>'revision')::bigint NOT IN(expected_config,expected_config+1),true) THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_APPEND_ONLY'; END IF;
 IF prior IS NULL THEN
  IF expected_config<>0 OR body->'buses'<>initial_bus OR jsonb_array_length(body->'devices')<>1
   OR EXISTS(SELECT 1 FROM iot.sensor_configuration_versions WHERE gateway_id=j.gateway_id) THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_BASE_NOT_READY'; END IF;
 ELSE
  IF body->'buses' IS DISTINCT FROM prior->'buses' THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_APPEND_ONLY'; END IF;
 END IF;
 SELECT d INTO device FROM jsonb_array_elements(body->'devices') d WHERE d->>'asset_id'=j.asset_id;
 SELECT d INTO old_device FROM jsonb_array_elements(prior->'devices') d WHERE d->>'asset_id'=j.asset_id;
 IF device IS NULL OR (SELECT count(*) FROM jsonb_array_elements(body->'devices') d WHERE d->>'asset_id'=j.asset_id)<>1
  OR device-ARRAY['asset_id','point_id','bus_id','modbus_address','interval_seconds','enabled','template','channels']<>'{}'
  OR device->>'point_id' IS DISTINCT FROM j.point_id::text OR device->'template' IS DISTINCT FROM j.template
  OR device->'enabled' IS DISTINCT FROM 'true'::jsonb
  OR (SELECT jsonb_object_agg(c->>'channel_key',c->>'channel_id') FROM jsonb_array_elements(device->'channels') c) IS DISTINCT FROM j.channel_ids
  OR jsonb_array_length(device->'channels')<>(SELECT count(*) FROM jsonb_object_keys(j.channel_ids)) THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_APPEND_ONLY'; END IF;
 IF j.target_revision IS NOT NULL AND (old_device IS NULL
  OR old_device->>'point_id' IS DISTINCT FROM j.point_id::text OR old_device->'template' IS DISTINCT FROM j.template
  OR (SELECT jsonb_object_agg(c->>'channel_key',c->>'channel_id') FROM jsonb_array_elements(old_device->'channels') c) IS DISTINCT FROM j.channel_ids)
 THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_CONTEXT_CHANGED'; END IF;
 IF j.target_revision IS NULL AND old_device IS NOT NULL THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_CONTEXT_CHANGED'; END IF;
 SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'),'[]') INTO others FROM jsonb_array_elements(body->'devices') d WHERE d->>'asset_id'<>j.asset_id;
 SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'),'[]') INTO old_others FROM jsonb_array_elements(prior->'devices') d WHERE d->>'asset_id'<>j.asset_id;
 IF others IS DISTINCT FROM old_others THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_APPEND_ONLY'; END IF;
 IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(device->'channels') c WHERE c->'enabled'='true') THEN RAISE EXCEPTION 'HUAI_REASON:INVALID_CHANNEL_SELECTION'; END IF;
 FOR ch IN SELECT c FROM jsonb_array_elements(device->'channels') c LOOP
  SELECT c INTO old_ch FROM jsonb_array_elements(old_device->'channels') c WHERE c->>'channel_key'=ch->>'channel_key';
  expected_binding:=1;
  IF old_ch IS NOT NULL THEN
   expected_binding:=(old_ch->>'binding_revision')::bigint;
   IF old_device->'bus_id' IS DISTINCT FROM device->'bus_id' OR old_device->'modbus_address' IS DISTINCT FROM device->'modbus_address' THEN
    expected_binding:=expected_binding+1;
   END IF;
  END IF;
  IF (ch->>'binding_revision')::bigint IS DISTINCT FROM expected_binding
   OR ch-ARRAY['channel_id','channel_key','binding_revision','enabled']<>'{}' OR jsonb_typeof(ch->'enabled') IS DISTINCT FROM 'boolean' THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_APPEND_ONLY'; END IF;
 END LOOP;
 IF NOT EXISTS(SELECT 1 FROM farm.pond_measurement_points WHERE unit_id=selected_unit AND point_id=j.point_id)
  AND NOT EXISTS(SELECT 1 FROM farm.unit_point_bindings WHERE unit_id=selected_unit AND point_id=j.point_id AND valid_from<=clock_timestamp()
   AND (valid_until IS NULL OR valid_until>clock_timestamp())) THEN RAISE EXCEPTION 'HUAI_REASON:POND_POINT_CONFLICT'; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(body->'devices') d WHERE NOT EXISTS(SELECT 1 FROM iot.sensor_template_versions t
  WHERE t.organization_id=j.organization_id AND t.template_id=d#>>'{template,template_id}' AND t.version=(d#>>'{template,version}')::bigint
   AND t.canonical_template=d->'template')) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
 PERFORM iot.sensor_initial_metric_core(j.gateway_id,body);
 RETURN true;
END $$;

-- 一次有效输入也必须结案：所有入口固定 gateway→job，绝不try-lock跳过。
-- 不锁原ACK/ingest行、不请求公司锁；原ACK已持gateway，采样只持自身ingest，不形成反向环。
CREATE INDEX sensor_initial_sample_lookup ON iot.channel_ingest(gateway_id,(frozen->>'asset_id'),(frozen->>'config_revision'),observed_at_ms)
 WHERE state='STORED';
CREATE FUNCTION farm.sensor_initial_complete_gateway(target uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE j farm.sensor_initializations%ROWTYPE;v iot.sensor_configuration_versions%ROWTYPE;state iot.sensor_configuration_state%ROWTYPE;
DECLARE identity jsonb;ack jsonb;d jsonb;e iot.channel_ingest%ROWTYPE;proof jsonb;ch jsonb;count_value integer:=0;site iot.stations%ROWTYPE;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM farm.sensor_initializations WHERE gateway_id=target AND phase='CONFIGURED') THEN RETURN 0; END IF;
 PERFORM farm.sensor_initial_lock_gateway(target);
 SELECT * INTO state FROM iot.sensor_configuration_state WHERE gateway_id=target;
 SELECT * INTO v FROM iot.sensor_configuration_versions WHERE gateway_id=target AND revision=state.reported_revision AND payload_hash=state.reported_hash;
 IF v.gateway_id IS NULL OR state.reported_revision IS DISTINCT FROM state.desired_revision OR state.sync_status<>'APPLIED' THEN RETURN 0; END IF;
 ack:=farm.sensor_initial_ack(target,v.revision,v.payload_hash::text);
 IF ack IS NULL THEN RETURN 0; END IF;
 FOR j IN SELECT job.* FROM jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
  JOIN farm.sensor_initializations job ON job.asset_id=device->>'asset_id' AND job.gateway_id=target AND job.phase='CONFIGURED'
  ORDER BY job.initialization_id FOR UPDATE OF job LOOP
  IF EXISTS(SELECT 1 FROM farm.sensor_initial_completions WHERE initialization_id=j.initialization_id) THEN CONTINUE; END IF;
  identity:=farm.pond_configuration_identity(target,j.unit_id);
  IF identity IS NULL OR identity->>'organization_id'<>j.organization_id::text OR identity->>'station_id'<>j.station_id::text THEN CONTINUE; END IF;
  SELECT * INTO site FROM iot.stations WHERE station_id=j.station_id;
  SELECT value INTO d FROM jsonb_array_elements(v.canonical_payload::jsonb->'devices') WHERE value->>'asset_id'=j.asset_id;
  -- 无关第三probe升版可继续；本probe全部对象必须与最近一次本人提交逐字一致。
  IF d IS NULL OR d IS DISTINCT FROM j.new_device OR d->>'enabled'<>'true' THEN CONTINUE; END IF;
  FOR e IN SELECT * FROM iot.channel_ingest WHERE gateway_id=target AND state='STORED' AND stored_at IS NOT NULL
   AND frozen->>'asset_id'=j.asset_id AND frozen->>'config_revision'=v.revision::text
   AND observed_at_ms>=ceil(extract(epoch FROM greatest(v.created_at,j.configured_at))*1000)::bigint
   ORDER BY observed_at_ms,event_id LOOP
   IF e.observed_at_ms>floor(extract(epoch FROM clock_timestamp())*1000)::bigint
    OR e.observed_at_ms<floor(extract(epoch FROM e.received_at)*1000)::bigint-greatest(90000,(d->>'interval_seconds')::bigint*3000)
    OR jsonb_typeof(e.frozen->'value') IS DISTINCT FROM 'number' OR length(e.frozen->>'value')>64
    OR NOT coalesce(e.frozen->>'quality' IN('GOOD','SUSPECT'),false) OR e.frozen->>'point_id' IS DISTINCT FROM j.point_id::text
    OR (site.source_type='TEST_GENERATOR' AND (site.data_truth<>'TEST_ONLY' OR e.frozen->>'source_type' IS DISTINCT FROM 'TEST_GENERATOR'))
    OR (site.source_type='DEVICE' AND (site.data_truth NOT IN('FIELD_UNVERIFIED','FIELD_VERIFIED') OR e.frozen->>'source_type' IS DISTINCT FROM 'DEVICE'))
    OR site.source_type NOT IN('DEVICE','TEST_GENERATOR') THEN CONTINUE; END IF;
   SELECT c INTO ch FROM jsonb_array_elements(d->'channels') c WHERE c->>'channel_id'=e.frozen->>'channel_id'
    AND c->>'binding_revision'=e.frozen->>'binding_revision' AND c->>'enabled'='true';
   IF ch IS NULL THEN CONTINUE; END IF;
   proof:=farm.resolve_collection_source(target,(e.frozen->>'config_epoch')::bigint,v.revision,v.payload_hash::text,j.asset_id,
    ch->>'channel_id',(ch->>'binding_revision')::bigint,to_timestamp(e.observed_at_ms/1000.0),(e.frozen->>'metric_code')::int);
   IF proof->>'resolution_state' IS DISTINCT FROM 'RESOLVED' OR proof->>'unit_id' IS DISTINCT FROM j.unit_id::text
    OR proof->>'organization_id' IS DISTINCT FROM j.organization_id::text OR proof->>'business_station_id' IS DISTINCT FROM j.station_id::text
    OR e.frozen#>>'{collection_provenance,resolution_state}' IS DISTINCT FROM 'RESOLVED'
    OR e.frozen#>>'{collection_provenance,physical_asset_id}' IS DISTINCT FROM proof->>'physical_asset_id'
    OR e.frozen#>>'{collection_provenance,channel_instance_id}' IS DISTINCT FROM proof->>'channel_instance_id'
    OR e.frozen#>>'{collection_provenance,unit_id}' IS DISTINCT FROM j.unit_id::text THEN CONTINUE; END IF;
   INSERT INTO farm.sensor_initial_completions(initialization_id,submission_revision,submission_hash,applied_revision,applied_hash,
    ack_id,ingest_id,physical_asset_id,channel_instance_id,ack_at,sample_observed_at,source_type,test_only)
   VALUES(j.initialization_id,j.target_revision,j.target_hash,v.revision,v.payload_hash,(ack->>'ack_id')::uuid,e.event_id,
    (proof->>'physical_asset_id')::uuid,(proof->>'channel_instance_id')::uuid,(ack->>'ack_at')::timestamptz,
    to_timestamp(e.observed_at_ms/1000.0),e.frozen->>'source_type',site.data_truth='TEST_ONLY');
   UPDATE farm.sensor_initializations SET phase='COMPLETE',version=version+1 WHERE initialization_id=j.initialization_id;
   count_value:=count_value+1;EXIT;
  END LOOP;
 END LOOP;
 RETURN count_value;
END $$;
ALTER FUNCTION farm.sensor_initial_complete_gateway(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_initial_complete_gateway(uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.sensor_initial_complete_gateway(uuid) TO huahai_admin_data_rpc_owner,huahai_config_dispatch_owner;
CREATE FUNCTION farm.sensor_initial_ack_input() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF NEW.accepted AND NEW.advanced AND NEW.status IN('APPLIED','APPLIED_WITH_WARNINGS') THEN PERFORM farm.sensor_initial_complete_gateway(NEW.gateway_id); END IF;
 RETURN NEW;
END $$;
CREATE FUNCTION farm.sensor_initial_stored_input() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF NEW.state='STORED' AND OLD.state IS DISTINCT FROM 'STORED' THEN PERFORM farm.sensor_initial_complete_gateway(NEW.gateway_id); END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION farm.sensor_initial_ack_input() OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION farm.sensor_initial_stored_input() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_initial_ack_input(),farm.sensor_initial_stored_input() FROM PUBLIC;
CREATE TRIGGER sensor_initial_ack_input AFTER INSERT ON iot.sensor_control_acks FOR EACH ROW EXECUTE FUNCTION farm.sensor_initial_ack_input();
CREATE TRIGGER sensor_initial_stored_input AFTER UPDATE OF state ON iot.channel_ingest FOR EACH ROW EXECUTE FUNCTION farm.sensor_initial_stored_input();

CREATE FUNCTION admin_rpc.sensor_initial_replay(task uuid,selected_unit uuid,key_value text,digest_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,admin_rpc,iam AS $$
DECLARE actor uuid;s farm.sensor_initial_submissions%ROWTYPE;j jsonb;
BEGIN
 actor:=iam.require_capability('sensor.create');j:=admin_rpc.sensor_initial_get(task,selected_unit);
 SELECT * INTO s FROM farm.sensor_initial_submissions WHERE owner_id=actor AND key_hash=key_value;
 IF s.initialization_id IS NULL THEN RETURN NULL; END IF;
 IF s.initialization_id<>task OR s.request_hash IS DISTINCT FROM digest_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
 RETURN jsonb_build_object('job',j,'replayed',true,'submission',s.summary);
END $$;
CREATE FUNCTION admin_rpc.sensor_initial_save(task uuid,settings jsonb,raw text,payload_digest text,key_value text,digest_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot,admin_rpc,iam AS $$
DECLARE actor uuid;j farm.sensor_initializations%ROWTYPE;identity jsonb;cached jsonb;result jsonb;summary jsonb;
DECLARE config iot.sensor_configuration_versions%ROWTYPE;device jsonb;own_settings jsonb;plan farm.gateway_pond_targets%ROWTYPE;
BEGIN
 actor:=iam.require_capability('sensor.create');
 IF settings IS NULL OR jsonb_typeof(settings)<>'object' OR settings-ARRAY['unit_id','expected_task_version','expected_revision','bus_id','modbus_address','interval_seconds','enabled_channel_keys']<>'{}'
  OR NOT settings ?& ARRAY['unit_id','expected_task_version','expected_revision','bus_id','modbus_address','interval_seconds','enabled_channel_keys']
  OR key_value IS NULL OR key_value !~ '^[0-9a-f]{64}$' OR digest_value IS NULL OR digest_value !~ '^[0-9a-f]{64}$'
  OR jsonb_typeof(settings->'modbus_address')<>'number' OR (settings->>'modbus_address')::int NOT BETWEEN 1 AND 247
  OR jsonb_typeof(settings->'interval_seconds')<>'number' OR (settings->>'interval_seconds')::int NOT BETWEEN 10 AND 86400
  OR jsonb_typeof(settings->'enabled_channel_keys')<>'array' OR jsonb_array_length(settings->'enabled_channel_keys') NOT BETWEEN 1 AND 64
  THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 -- 原key重放不重新编译旧payload；fresh job可已完成/只读，原submission不变。
 cached:=admin_rpc.sensor_initial_replay(task,(settings->>'unit_id')::uuid,key_value,digest_value);
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 identity:=admin_rpc.sensor_initial_begin((settings->>'unit_id')::uuid,NULL,task,true);
 PERFORM farm.sensor_initial_complete_gateway((identity->>'gateway_id')::uuid);
 SELECT * INTO j FROM farm.sensor_initializations WHERE initialization_id=task FOR UPDATE;
 IF j.phase='COMPLETE' THEN RETURN jsonb_build_object('closed',true); END IF;
 cached:=admin_rpc.sensor_initial_replay(task,j.unit_id,key_value,digest_value);
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 PERFORM admin_rpc.sensor_initial_validate(task,j.unit_id,(settings->>'expected_task_version')::bigint,(settings->>'expected_revision')::bigint,raw::jsonb);
 SELECT d INTO device FROM jsonb_array_elements(raw::jsonb->'devices') d WHERE d->>'asset_id'=j.asset_id;
 own_settings:=jsonb_build_object('bus_id',device->'bus_id','modbus_address',device->'modbus_address','interval_seconds',device->'interval_seconds',
  'enabled_channel_keys',(SELECT jsonb_agg(c->>'channel_key' ORDER BY c->>'channel_key') FROM jsonb_array_elements(device->'channels') c WHERE c->'enabled'='true'));
 IF own_settings-ARRAY['enabled_channel_keys'] IS DISTINCT FROM settings-ARRAY['unit_id','expected_task_version','expected_revision','enabled_channel_keys']
  OR own_settings->'enabled_channel_keys' IS DISTINCT FROM (SELECT jsonb_agg(x ORDER BY x) FROM jsonb_array_elements(settings->'enabled_channel_keys') x)
 THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INITIAL_APPEND_ONLY'; END IF;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=j.gateway_id;
 IF plan.target_id IS NULL OR plan.organization_id<>j.organization_id THEN RAISE EXCEPTION 'HUAI_REASON:EXISTING_SOURCE_UNPROVEN'; END IF;
 result:=admin_rpc.sensor_initial_save_core(j.gateway_id,(settings->>'expected_revision')::bigint,raw,payload_digest,key_value,digest_value,trace);
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=j.gateway_id AND revision=(result->>'revision')::bigint;
 IF NOT coalesce((result->>'noop')::boolean,false) THEN
  -- 保留旧已登记物理身份；新实物仅TARGET_PLAN，没有实际安装或校准声明。
  PERFORM admin_rpc.pond_declare_configuration_snapshot(j.gateway_id,j.unit_id,actor,clock_timestamp(),to_jsonb(config));
  UPDATE farm.collection_resources SET version=version+1,control_generation=control_generation+1,control_paused=true,updated_at=clock_timestamp()
   WHERE organization_id=j.organization_id AND kind='GATEWAY' AND id=j.gateway_id;
 END IF;
 UPDATE farm.sensor_initializations SET phase='CONFIGURED',version=version+1,target_revision=config.revision,target_hash=config.payload_hash,
  new_device=device,new_device_config=own_settings,
  configured_at=CASE WHEN j.new_device IS NOT DISTINCT FROM device THEN coalesce(j.configured_at,clock_timestamp()) ELSE clock_timestamp() END
 WHERE initialization_id=task;
 summary:=jsonb_build_object('expected_task_version',(settings->>'expected_task_version')::bigint,'expected_revision',(settings->>'expected_revision')::bigint,
  'task_version_after_save',j.version+1,'configuration_revision',config.revision,'payload_hash',config.payload_hash,'new_device_config',own_settings);
 INSERT INTO farm.sensor_initial_submissions(initialization_id,owner_id,key_hash,request_hash,summary) VALUES(task,actor,key_value,digest_value,summary);
 -- no-op或输入已经齐备也立即收敛；不靠下一次采样或GET写入完成。
 PERFORM farm.sensor_initial_complete_gateway(j.gateway_id);
 RETURN jsonb_build_object('job',admin_rpc.sensor_initial_job(task),'replayed',false,'submission',summary);
END $$;

DO $$ DECLARE s text;BEGIN
 FOREACH s IN ARRAY ARRAY['admin_rpc.sensor_initial_job(uuid)','admin_rpc.sensor_initial_get(uuid,uuid)',
  'admin_rpc.sensor_initial_list(uuid,uuid,integer,uuid)','admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
  'admin_rpc.sensor_initial_create(jsonb,text,text,uuid)','admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)',
  'admin_rpc.sensor_initial_replay(uuid,uuid,text,text)','admin_rpc.sensor_initial_save(uuid,jsonb,text,text,text,text,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION '||s||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION '||s||' FROM PUBLIC,huahai_admin_login,huahai_farm_runtime';
  IF s<>'admin_rpc.sensor_initial_job(uuid)' THEN EXECUTE 'GRANT EXECUTE ON FUNCTION '||s||' TO huahai_admin_login'; END IF;
 END LOOP;
END $$;
COMMIT;
