-- 当前业务塘的单盒配置桥；不修改技术基地、历史安装、IAM范围或控制状态。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

-- 独立读所有者只给已确定的盒子身份，不把技术基地其它资源加入调用者权限。
CREATE FUNCTION farm.pond_configuration_identity(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE assigned jsonb;result jsonb;
BEGIN
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 IF assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
  OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text THEN RETURN NULL; END IF;
 SELECT jsonb_build_object('gateway_id',g.gateway_id,'node_id',g.node_id,
  'technical_station_id',g.station_id,'station_id',u.station_id,'organization_id',s.organization_id,
  'source_type',s.source_type,'data_truth',s.data_truth,'unit_id',u.unit_id,
  'assignment_basis',assigned->>'basis','target_registered_at',assigned->'recorded_at') INTO result
 FROM iot.gateways g JOIN iot.stations s USING(station_id)
 JOIN farm.production_units u ON u.unit_id=selected_unit AND u.organization_id=s.organization_id
 WHERE g.gateway_id=target AND g.auth_status<>'REVOKED'
  AND assigned->>'organization_id'=s.organization_id::text AND assigned->>'station_id'=u.station_id::text;
 RETURN result;
END $$;
ALTER FUNCTION farm.pond_configuration_identity(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_configuration_identity(uuid,uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_configuration_identity(uuid,uuid) TO huahai_admin_data_rpc_owner;

-- GUC只定位当次调用；每次策略检查仍重验实际IAM capability、塘范围和唯一当前归属。
CREATE FUNCTION admin_rpc.pond_configuration_allowed(target uuid,writing boolean) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm AS $$
DECLARE selected_unit uuid;action_value text;actor uuid;item jsonb;identity jsonb;
BEGIN
 IF target IS NULL OR writing IS NULL OR current_setting('huai.pond_config_gateway',true) IS DISTINCT FROM target::text THEN RETURN false; END IF;
 selected_unit:=nullif(current_setting('huai.pond_config_unit',true),'')::uuid;
 action_value:=current_setting('huai.pond_config_action',true);
 IF selected_unit IS NULL OR action_value NOT IN('gateway.read','gateway.update')
  OR writing AND action_value<>'gateway.update' THEN RETURN false; END IF;
 actor:=iam.require_capability(action_value);
 IF current_setting('huai.pond_config_actor',true) IS DISTINCT FROM actor::text THEN RETURN false; END IF;
 item:=admin_rpc.require_pond(selected_unit,action_value);
 IF writing AND item->>'status'<>'ACTIVE' THEN RETURN false; END IF;
 identity:=farm.pond_configuration_identity(target,selected_unit);
 RETURN identity IS NOT NULL AND identity->>'organization_id'=item->>'organization_id'
  AND identity->>'station_id'=item->>'station_id';
EXCEPTION WHEN raise_exception OR invalid_text_representation THEN RETURN false;
END $$;
ALTER FUNCTION admin_rpc.pond_configuration_allowed(uuid,boolean) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_configuration_allowed(uuid,boolean) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

CREATE FUNCTION admin_rpc.pond_configuration_begin(target uuid,selected_unit uuid,action_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm AS $$
DECLARE actor uuid;item jsonb;identity jsonb;
BEGIN
 IF action_value IS NULL OR action_value NOT IN('gateway.read','gateway.update') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action_value);item:=admin_rpc.pond_assert_gateway(target,selected_unit,action_value);
 IF action_value='gateway.update' THEN
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
  -- 与移塘用同一公司锁；加锁后必须重验，不能沿用锁前归属。
  item:=admin_rpc.pond_assert_gateway(target,selected_unit,action_value);
 END IF;
 PERFORM set_config('farm.organization_id',item->>'organization_id',true);
 identity:=farm.pond_configuration_identity(target,selected_unit);
 IF identity IS NULL OR identity->>'organization_id' IS DISTINCT FROM item->>'organization_id'
  OR identity->>'station_id' IS DISTINCT FROM item->>'station_id' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM set_config('huai.pond_config_gateway',target::text,true),set_config('huai.pond_config_unit',selected_unit::text,true),
  set_config('huai.pond_config_action',action_value,true),set_config('huai.pond_config_actor',actor::text,true);
 RETURN item;
END $$;
ALTER FUNCTION admin_rpc.pond_configuration_begin(uuid,uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_configuration_begin(uuid,uuid,text) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

CREATE FUNCTION admin_rpc.pond_configuration_technical_station(target uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE gateway uuid;selected_unit uuid;identity jsonb;
BEGIN
 gateway:=nullif(current_setting('huai.pond_config_gateway',true),'')::uuid;
 selected_unit:=nullif(current_setting('huai.pond_config_unit',true),'')::uuid;
 IF gateway IS NULL OR selected_unit IS NULL OR NOT admin_rpc.pond_configuration_allowed(gateway,false) THEN RETURN false; END IF;
 identity:=farm.pond_configuration_identity(gateway,selected_unit);
 RETURN target::text=identity->>'technical_station_id';
EXCEPTION WHEN invalid_text_representation THEN RETURN false;
END $$;
ALTER FUNCTION admin_rpc.pond_configuration_technical_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_configuration_technical_station(uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

-- 原有列级GRANT不变。WITH CHECK(false)仅支持原journal行锁，不能借桥改盒子/基地档案。
CREATE POLICY pond_configuration_row ON iot.gateways TO huahai_admin_data_rpc_owner
 USING(admin_rpc.pond_configuration_allowed(gateway_id,false)) WITH CHECK(false);
CREATE POLICY pond_configuration_station ON iot.stations TO huahai_admin_data_rpc_owner
 USING(admin_rpc.pond_configuration_technical_station(station_id)) WITH CHECK(false);
DO $$ DECLARE item text;BEGIN
 FOREACH item IN ARRAY ARRAY['sensor_configuration_versions','sensor_configuration_state','sensor_configuration_writes','sensor_configuration_channel_identity'] LOOP
  EXECUTE format('CREATE POLICY pond_configuration_row ON iot.%I TO huahai_admin_data_rpc_owner USING(admin_rpc.pond_configuration_allowed(gateway_id,false)) WITH CHECK(admin_rpc.pond_configuration_allowed(gateway_id,true))',item);
 END LOOP;
END $$;
CREATE POLICY pond_configuration_baseline ON iot.sensor_app_gateway_baselines FOR SELECT TO huahai_admin_data_rpc_owner
 USING(admin_rpc.pond_configuration_allowed(gateway_id,false));

-- 复制已审journal实现而非重写CAS/幂等/哈希/模板/绑定/审计。签名、所有者和每个替换均精确检查。
DO $$ DECLARE item record;definition text;marker text;replacement text;BEGIN
 FOR item IN SELECT * FROM (VALUES
  ('admin_rpc.sensor_configuration_get_pre_collection_066(uuid)','sensor_configuration_get_pre_collection_066','sensor_configuration_get_pond_core_097','admin_rpc'),
  ('admin_rpc.sensor_configuration_replay_pre_collection_066(uuid,text,text)','sensor_configuration_replay_pre_collection_066','sensor_configuration_replay_pond_core_097','admin_rpc'),
  ('admin_rpc.sensor_configuration_save_pre_collection_066(uuid,bigint,text,text,text,text,uuid)','sensor_configuration_save_pre_collection_066','sensor_configuration_save_pond_core_097','admin_rpc'),
  ('iot.sensor_configuration_metric_check(uuid,jsonb)','sensor_configuration_metric_check','sensor_configuration_metric_check_pond_core_097','iot'),
  ('farm.collection_reconcile_saved_configuration(uuid,bigint)','collection_reconcile_saved_configuration','collection_reconcile_saved_configuration_pond_core_097','farm')
 ) AS sources(signature,old_name,new_name,schema_name) LOOP
  IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
   WHERE p.oid=to_regprocedure(item.signature) AND r.rolname='huahai_admin_data_rpc_owner' AND p.prosecdef AND l.lanname='plpgsql') THEN
   RAISE EXCEPTION '097 core baseline signature/owner mismatch: %',item.old_name; END IF;
  definition:=pg_get_functiondef(to_regprocedure(item.signature));
  marker:=format('CREATE OR REPLACE FUNCTION %s.%s(',item.schema_name,item.old_name);
  IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '097 core header mismatch'; END IF;
  definition:=replace(definition,marker,format('CREATE OR REPLACE FUNCTION %s.%s(',item.schema_name,item.new_name));
  marker:='iam.capability_allows_gateway(target)';
  IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '097 core gateway gate mismatch: %',item.old_name; END IF;
  replacement:='admin_rpc.pond_configuration_allowed(target,'||CASE WHEN item.old_name LIKE '%save%' OR item.old_name LIKE '%replay%' OR item.schema_name='farm' THEN 'true' ELSE 'false' END||')';
  definition:=replace(definition,marker,replacement);
  IF item.old_name='sensor_configuration_save_pre_collection_066' THEN
   marker:='admin_rpc.sensor_configuration_replay(target,key,request_digest)';
   IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '097 replay journal mismatch'; END IF;
   definition:=replace(definition,marker,'admin_rpc.sensor_configuration_replay_pond_core_097(target,key,request_digest)');
   marker:='iot.sensor_configuration_metric_check(target,body)';
   IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '097 metric journal mismatch'; END IF;
   definition:=replace(definition,marker,'iot.sensor_configuration_metric_check_pond_core_097(target,body)');
  END IF;
  EXECUTE definition;
  EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_admin_data_rpc_owner',replace(item.signature,item.old_name,item.new_name));
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC,huahai_admin_login,huahai_farm_runtime',replace(item.signature,item.old_name,item.new_name));
 END LOOP;
END $$;

-- 保留084/090外层计划实例维护；只替换授权入口和同一原journal调用。
DO $$ DECLARE definition text;marker text;BEGIN
 definition:=pg_get_functiondef('admin_rpc.sensor_configuration_save_for_pond(uuid,uuid,bigint,text,text,text,text,uuid)'::regprocedure);
 marker:=$m$admin_rpc.pond_assert_gateway(target,selected_unit,'gateway.update')$m$;
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '097 outer scope mismatch'; END IF;
 definition:=replace(definition,marker,$m$admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.update')$m$);
 marker:='admin_rpc.sensor_configuration_save(target,expected,raw,payload_digest,key_value,request_digest,trace)';
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '097 outer journal mismatch'; END IF;
 definition:=replace(definition,marker,'admin_rpc.sensor_configuration_save_pond_core_097(target,expected,raw,payload_digest,key_value,request_digest,trace)');
 EXECUTE definition;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_configuration_get_for_pond(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE identity jsonb;
BEGIN
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.read');
 identity:=farm.pond_configuration_identity(target,selected_unit);
 RETURN admin_rpc.sensor_configuration_get_pond_core_097(target)||jsonb_build_object('unit_id',selected_unit,
  'assignment_basis',identity->>'assignment_basis','target_registered_at',identity->'target_registered_at','control_eligible',false);
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.sensor_configuration_replay_for_pond(target uuid,selected_unit uuid,key_value text,digest_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.update');
 RETURN admin_rpc.sensor_configuration_replay_pond_core_097(target,key_value,digest_value);
END $$;

CREATE FUNCTION admin_rpc.pond_configuration_context(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE identity jsonb;
BEGIN
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.read');
 identity:=farm.pond_configuration_identity(target,selected_unit);
 RETURN identity||jsonb_build_object('point_ids',(SELECT coalesce(jsonb_agg(p->>'point_id'),'[]')
  FROM jsonb_array_elements(farm.pond_point_options(selected_unit,clock_timestamp())) p));
END $$;
CREATE FUNCTION admin_rpc.sensor_configuration_metric_preview_for_pond(target uuid,selected_unit uuid,body jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot AS $$
BEGIN
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.read');
 RETURN iot.sensor_configuration_metric_check_pond_core_097(target,body);
END $$;
CREATE FUNCTION admin_rpc.sensor_app_gateway_baseline_for_pond(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot AS $$
DECLARE result jsonb;
BEGIN
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.read');
 SELECT jsonb_build_object('gateway_id',gateway_id,'node_id',node_id,'station_id',station_id,
  'organization_id',organization_id,'max_devices',max_devices,'max_channels',max_channels) INTO result
 FROM iot.sensor_app_gateway_baselines WHERE gateway_id=target;
 RETURN result;
END $$;

-- 仅新桥当次保存使用等价窄core，所有旧调用仍走原函数。原触发器、实际安装和暂停控制逻辑不变。
CREATE OR REPLACE FUNCTION farm.collection_saved_configuration_lineage() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,admin_rpc AS $$
BEGIN
 IF admin_rpc.pond_configuration_allowed(NEW.gateway_id,true) THEN
  PERFORM farm.collection_reconcile_saved_configuration_pond_core_097(NEW.gateway_id,NEW.revision);
 ELSE
  PERFORM farm.collection_reconcile_saved_configuration(NEW.gateway_id,NEW.revision);
 END IF;
 RETURN NEW;
END $$;

DO $$ DECLARE signature text;BEGIN
 FOREACH signature IN ARRAY ARRAY[
 'admin_rpc.sensor_configuration_get_for_pond(uuid,uuid)',
 'admin_rpc.sensor_configuration_replay_for_pond(uuid,uuid,text,text)',
 'admin_rpc.sensor_configuration_save_for_pond(uuid,uuid,bigint,text,text,text,text,uuid)',
 'admin_rpc.pond_configuration_context(uuid,uuid)',
 'admin_rpc.sensor_configuration_metric_preview_for_pond(uuid,uuid,jsonb)',
 'admin_rpc.sensor_app_gateway_baseline_for_pond(uuid,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION '||signature||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION '||signature||' FROM PUBLIC,huahai_farm_runtime';
  EXECUTE 'GRANT EXECUTE ON FUNCTION '||signature||' TO huahai_admin_login';
 END LOOP;
END $$;
COMMIT;
