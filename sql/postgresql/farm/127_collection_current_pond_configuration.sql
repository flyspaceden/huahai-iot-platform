-- 换盒配置沿当前两口塘授权，复用现有塘级配置 journal。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

CREATE FUNCTION admin_rpc.collection_configuration_pond_context(target uuid,action_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam AS $$
DECLARE proof jsonb;item jsonb;actor uuid;
BEGIN
 IF action_value IS NULL OR action_value NOT IN('gateway.update','sensor.create') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action_value);
 proof:=farm.collection_pond_assignment(target,clock_timestamp());
 IF proof IS NULL OR proof->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
  OR proof->>'unit_id' IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 item:=admin_rpc.pond_assert_gateway(target,(proof->>'unit_id')::uuid,action_value);
 IF item->>'organization_id' IS DISTINCT FROM proof->>'organization_id'
  OR item->>'station_id' IS DISTINCT FROM proof->>'station_id'
  OR farm.pond_configuration_identity(target,(item->>'unit_id')::uuid) IS NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF action_value='sensor.create' AND NOT iam.function_row_allows(actor,(item->>'organization_id')::uuid,'gateway.update') THEN
  RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
 RETURN item;
END $$;
ALTER FUNCTION admin_rpc.collection_configuration_pond_context(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_configuration_pond_context(uuid,text) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

CREATE FUNCTION admin_rpc.collection_configuration_pond(target uuid) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
 SELECT jsonb_build_object('unit_id',item->'unit_id','organization_id',item->'organization_id')
 FROM admin_rpc.collection_configuration_pond_context(target,'gateway.update') item
$$;
ALTER FUNCTION admin_rpc.collection_configuration_pond(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_configuration_pond(uuid) FROM PUBLIC,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_configuration_pond(uuid) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.collection_configuration_authorize(target uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.collection_configuration_pond_context(target,'gateway.update');
 RETURN true;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.collection_configuration_target_authorize(target uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.collection_configuration_pond_context(target,'sensor.create');
 RETURN true;
END $$;

CREATE FUNCTION admin_rpc.collection_current_plan_pond(context jsonb,target uuid,action_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
DECLARE source_id uuid;target_id uuid;source_pond jsonb;target_pond jsonb;
BEGIN
 source_id:=(context->>'source_gateway_id')::uuid;target_id:=(context->>'target_gateway_id')::uuid;
 source_pond:=admin_rpc.collection_configuration_pond_context(source_id,action_value);
 target_pond:=admin_rpc.collection_configuration_pond_context(target_id,action_value);
 IF source_pond->>'organization_id' IS DISTINCT FROM context->>'organization_id'
  OR target_pond->>'organization_id' IS DISTINCT FROM context->>'organization_id' THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF target=source_id THEN RETURN source_pond; END IF;
 IF target=target_id THEN RETURN target_pond; END IF;
 RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_STALE';
END $$;
ALTER FUNCTION admin_rpc.collection_current_plan_pond(jsonb,uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_current_plan_pond(jsonb,uuid,text) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

-- 旧计划可能已在技术基地创建点位但尚未保存配置。仅按固定计划编号找回该点。
CREATE FUNCTION farm.collection_legacy_plan_point(target uuid,selected_unit uuid,point uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT jsonb_build_object('point_id',p.point_id,'name',p.name)
 FROM iot.measurement_points p
 WHERE p.point_id=point AND p.name='移接采集点 '||left(point::text,8)
  AND p.station_id::text=farm.pond_configuration_identity(target,selected_unit)->>'technical_station_id'
$$;
ALTER FUNCTION farm.collection_legacy_plan_point(uuid,uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_legacy_plan_point(uuid,uuid,uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.collection_legacy_plan_point(uuid,uuid,uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.collection_plan_point_create(identifier uuid,target uuid,point uuid,command_id uuid,reason text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot,farm AS $$
DECLARE actor uuid;context jsonb;item jsonb;station uuid;org uuid;unit uuid;result jsonb;inserted integer:=0;
BEGIN
 actor:=iam.require_capability('sensor.create');
 IF command_id IS NULL OR reason IS NULL OR length(btrim(reason)) NOT BETWEEN 1 AND 2000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 item:=admin_rpc.collection_configuration_pond_context(target,'sensor.create');
 PERFORM set_config('farm.organization_id',item->>'organization_id',true);
 context:=farm.collection_configuration_plan_context(identifier,'TARGET',target);
 item:=admin_rpc.collection_current_plan_pond(context,target,'sensor.create');
 IF point IS NULL OR point::text IS DISTINCT FROM context#>>'{target_device,point_id}' THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_STALE'; END IF;
 station:=(item->>'station_id')::uuid;org:=(item->>'organization_id')::uuid;unit:=(item->>'unit_id')::uuid;
 IF EXISTS(SELECT 1 FROM farm.pond_measurement_points p WHERE p.point_id=point AND p.unit_id<>unit)
  OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.point_id=point AND b.unit_id<>unit
   AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())) THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_POINT_CONFLICT'; END IF;
 result:=farm.collection_legacy_plan_point(target,unit,point);
 IF result IS NULL THEN
  INSERT INTO iot.measurement_points(point_id,station_id,name,created_by)
  VALUES(point,station,'移接采集点 '||left(point::text,8),actor) ON CONFLICT(point_id) DO NOTHING;
  GET DIAGNOSTICS inserted=ROW_COUNT;
  SELECT jsonb_build_object('point_id',p.point_id,'name',p.name) INTO result FROM iot.measurement_points p
  WHERE p.point_id=point AND p.station_id=station AND p.name='移接采集点 '||left(point::text,8);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_POINT_CONFLICT'; END IF;
 END IF;
 INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id)
 VALUES(point,org,unit) ON CONFLICT DO NOTHING;
 IF inserted=1 THEN PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','collection.configuration.point',
  'idempotency_key_hash',encode(public.digest(identifier::text||':'||command_id::text,'sha256'),'hex'),
  'audit_event',jsonb_build_object('trace_id',command_id,'occurred_at',now(),'organization_id',org,'station_id',station,
   'reason_code','COLLECTION_PLAN_POINT_CREATED','reason',reason)),'measurement_point',point::text,NULL,result); END IF;
 RETURN result;
END $$;

-- 显式且同公司的点位绑定可以引用旧技术站点，普通历史点仍核原站和时间。
DO $$ DECLARE definition text;marker text;BEGIN
 definition:=pg_get_functiondef('farm.pond_point_options(uuid,timestamptz)'::regprocedure);
 marker:=$m$(p.station_id=unit.station_id AND (EXISTS(SELECT 1 FROM farm.pond_measurement_points b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id)
   OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id
    AND b.valid_from<=selected_at AND (b.valid_until IS NULL OR b.valid_until>selected_at))))$m$;
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '127 点位投影基线不匹配'; END IF;
 EXECUTE replace(definition,marker,$m$(EXISTS(SELECT 1 FROM farm.pond_measurement_points b JOIN iot.stations s
   ON s.station_id=p.station_id AND s.organization_id=b.organization_id
   WHERE b.unit_id=selected_unit AND b.point_id=p.point_id AND b.organization_id=unit.organization_id)
   OR (p.station_id=unit.station_id AND EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id
    AND b.valid_from<=selected_at AND (b.valid_until IS NULL OR b.valid_until>selected_at))))$m$);
END $$;

-- 锁定计划前先校验目标公司的范围。
DO $$ DECLARE definition text;marker text;BEGIN
 definition:=pg_get_functiondef('farm.collection_configuration_plan_context(uuid,text,uuid)'::regprocedure);
 marker:=$m$SELECT * INTO change FROM farm.collection_changes WHERE change_id=identifier;$m$;
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>2 THEN
  RAISE EXCEPTION '127 换盒计划查询基线不匹配'; END IF;
 EXECUTE replace(definition,marker,$m$SELECT * INTO change FROM farm.collection_changes WHERE change_id=identifier
  AND (farm.company() IS NULL OR organization_id=farm.company());$m$);
END $$;

-- 保留原 plan 锁、源删／目标添比对及请求摘要，仅切换当前塘授权和 journal。
DO $$ DECLARE signature text;definition text;marker text;replacement text;BEGIN
 FOREACH signature IN ARRAY ARRAY[
  'admin_rpc.collection_plan_configuration_replay(uuid,text,uuid,text,text)',
  'admin_rpc.collection_plan_configuration_save(uuid,text,uuid,bigint,text,text,text,text,uuid)'
 ] LOOP
  definition:=pg_get_functiondef(signature::regprocedure);
  marker:=$m$PERFORM admin_rpc.collection_configuration_authorize(target);
 context:=farm.collection_configuration_plan_context(identifier,side,target);
 PERFORM admin_rpc.collection_plan_scope(context,'gateway.update');$m$;
  IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN
   RAISE EXCEPTION '127 换盒配置授权基线不匹配'; END IF;
  definition:=replace(definition,marker,$m$PERFORM set_config('farm.organization_id',
  admin_rpc.collection_configuration_pond_context(target,'gateway.update')->>'organization_id',true);
 context:=farm.collection_configuration_plan_context(identifier,side,target);
 PERFORM admin_rpc.pond_configuration_begin(target,
  (admin_rpc.collection_current_plan_pond(context,target,'gateway.update')->>'unit_id')::uuid,'gateway.update');$m$);
  FOREACH marker IN ARRAY ARRAY['admin_rpc.sensor_configuration_replay(target,key,',
   'admin_rpc.sensor_configuration_save(target,expected,'] LOOP
   IF position(marker IN definition)=0 AND signature LIKE '%_replay(%' AND marker LIKE '%_save(%' THEN CONTINUE; END IF;
   IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN
    RAISE EXCEPTION '127 换盒配置 journal 基线不匹配'; END IF;
   replacement:=replace(replace(marker,'_replay(','_replay_pond_core_097('),'_save(','_save_pond_core_097(');
   definition:=replace(definition,marker,replacement);
  END LOOP;
  IF signature LIKE '%_save(%' THEN
   marker:='RETURN admin_rpc.sensor_configuration_save_pond_core_097(';
   IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN
    RAISE EXCEPTION '127 换盒点位校验位置不匹配'; END IF;
   definition:=replace(definition,marker,$m$IF EXISTS(
  SELECT 1 FROM jsonb_array_elements(proposed->'devices') device
  WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(farm.pond_point_options(
   current_setting('huai.pond_config_unit',true)::uuid,clock_timestamp())) point
   WHERE point->>'point_id'=device->>'point_id')) THEN
  RAISE EXCEPTION 'HUAI_REASON:POND_POINT_CONFLICT'; END IF;
 RETURN admin_rpc.sensor_configuration_save_pond_core_097($m$);
  END IF;
  EXECUTE definition;
 END LOOP;
END $$;
-- 采集配置页并行读取设备报告。沿原报告字段、排序及匹配条件读取指定盒子。
GRANT SELECT ON iot.sensor_runtime_report_events,iot.sensor_runtime_report_latest TO huahai_admin_data_rpc_owner;
CREATE POLICY pond_configuration_report ON iot.sensor_runtime_report_events FOR SELECT TO huahai_admin_data_rpc_owner
 USING(admin_rpc.pond_configuration_allowed(gateway_id,false));
CREATE POLICY pond_configuration_report ON iot.sensor_runtime_report_latest FOR SELECT TO huahai_admin_data_rpc_owner
 USING(admin_rpc.pond_configuration_allowed(gateway_id,false));
DO $$ DECLARE source_body text;marker text;BEGIN
 SELECT prosrc INTO source_body FROM pg_proc WHERE oid='admin_rpc.sensor_report_get(uuid)'::regprocedure;
 marker:=$m$PERFORM iam.require_capability('gateway.read');
  IF NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;$m$;
 IF (length(source_body)-length(replace(source_body,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '127 设备报告读取基线不匹配'; END IF;
 source_body:=replace(source_body,marker,
  $m$PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.read');$m$);
 EXECUTE format('CREATE OR REPLACE FUNCTION admin_rpc.sensor_report_get_for_pond(target uuid,selected_unit uuid) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS %L',source_body);
END $$;
COMMIT;
