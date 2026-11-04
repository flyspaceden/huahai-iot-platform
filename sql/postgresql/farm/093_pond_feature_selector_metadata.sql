-- 按调用功能提供最小关系目录；不继承盒子管理权限，也不迁移历史测点。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE OR REPLACE FUNCTION admin_rpc.pond_options(station uuid,action text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm AS $$
DECLARE actor uuid;rows jsonb;
BEGIN
 IF action IS NULL OR action NOT IN('gateway.read','sensor.read','telemetry.read','gateway.create','sensor.create') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action);
 IF NOT iam.capability_allows_station(station) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(x.item-'business_user_id' ORDER BY x.item->>'code',x.item->>'unit_id'),'[]') INTO rows
 FROM (SELECT farm.pond_admin_unit(u.unit_id,actor) AS item FROM farm.production_units u
  WHERE u.station_id=station AND u.unit_type='POND') x
 WHERE x.item IS NOT NULL AND iam.function_row_allows(actor,(x.item->>'organization_id')::uuid,action);
 RETURN jsonb_build_object('items',rows,'station_id',station,'has_more',false,'read_only',true);
END $$;

CREATE FUNCTION admin_rpc.pond_gateway_catalog_for_action(selected_unit uuid,action_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE item jsonb;rows jsonb;
BEGIN
 IF action_value NOT IN('gateway.read','sensor.read','telemetry.read','sensor.create') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 item:=admin_rpc.require_pond(selected_unit,action_value);
 WITH eligible AS MATERIALIZED(
  SELECT g.* FROM iot.gateways g JOIN iot.stations st USING(station_id) WHERE st.organization_id=(item->>'organization_id')::uuid
 ), assigned AS MATERIALIZED(
  SELECT g.*,farm.collection_pond_assignment(g.gateway_id,clock_timestamp()) AS proof FROM eligible g
 ) SELECT coalesce(jsonb_agg((CASE WHEN action_value='gateway.read' THEN admin_rpc.gateway_json((SELECT original FROM iot.gateways original WHERE original.gateway_id=g.gateway_id))
  ELSE jsonb_build_object('gateway_id',g.gateway_id,'station_id',item->'station_id',
   'gateway_code',g.gateway_code,'display_name',coalesce(g.display_name,g.gateway_code),'auth_status',g.auth_status,'version',g.version) END)
  ||jsonb_build_object('unit_id',selected_unit,'assignment_basis',proof->>'basis','target_registered_at',proof->'recorded_at',
   'control_eligible',false)||CASE WHEN action_value='gateway.read' THEN jsonb_build_object('assignment_state',
    CASE WHEN EXISTS(SELECT 1 FROM farm.collection_channel_rows((item->>'station_id')::uuid,selected_unit,NULL,NULL,true,NULL,NULL,NULL) r
     WHERE r.frozen->>'gateway_id'=g.gateway_id::text) THEN 'HAS_DATA' ELSE 'WAITING_DATA' END) ELSE '{}'::jsonb END
   ORDER BY g.gateway_code),'[]') INTO rows
 FROM assigned g WHERE proof->>'resolution_state'='RESOLVED' AND proof->>'unit_id'=selected_unit::text;
 RETURN jsonb_build_object('items',rows,'unit_id',selected_unit,'read_only',true,'has_more',false,
  'operation',action_value,'minimal_relation',action_value<>'gateway.read');
END $$;
ALTER FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) TO huahai_admin_login;

CREATE FUNCTION farm.pond_point_options(selected_unit uuid,selected_at timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE unit farm.production_units%ROWTYPE;rows jsonb;
BEGIN
 SELECT * INTO unit FROM farm.production_units WHERE unit_id=selected_unit AND unit_type='POND';
 IF unit.unit_id IS NULL OR selected_at IS NULL OR selected_at>clock_timestamp()
  OR farm.company() IS NOT NULL AND unit.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH eligible AS MATERIALIZED(
  SELECT c.* FROM farm.sensor_channel_instances c WHERE c.organization_id=unit.organization_id
 ), resolved AS MATERIALIZED(
  SELECT c.point_id,farm.resolve_collection_source(c.gateway_id,1,c.config_revision,c.config_hash,c.technical_asset_id,
   c.channel_id,c.binding_revision,selected_at,c.metric_code) AS proof FROM eligible c
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',p.point_id,'name',p.name) ORDER BY p.name,p.point_id),'[]') INTO rows
 FROM iot.measurement_points p WHERE
  (p.station_id=unit.station_id AND (EXISTS(SELECT 1 FROM farm.pond_measurement_points b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id)
   OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id
    AND b.valid_from<=selected_at AND (b.valid_until IS NULL OR b.valid_until>selected_at))))
  OR EXISTS(SELECT 1 FROM resolved r WHERE r.point_id=p.point_id::text AND r.proof->>'resolution_state'='RESOLVED'
   AND r.proof->>'unit_id'=selected_unit::text AND r.proof->>'business_station_id'=unit.station_id::text);
 RETURN rows;
END $$;
ALTER FUNCTION farm.pond_point_options(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_point_options(uuid,timestamptz) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_point_options(uuid,timestamptz) TO huahai_admin_data_rpc_owner;
CREATE OR REPLACE FUNCTION admin_rpc.measurement_points_for_pond(station uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'sensor.read');
 IF item->>'station_id' IS DISTINCT FROM station::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN farm.pond_point_options(selected_unit,clock_timestamp());
END $$;

-- 单会话接入操作也必须核对请求选塘，不能自行推断成另一口塘。
CREATE OR REPLACE FUNCTION admin_rpc.pond_request_guard(selected_unit uuid,resource_kind text,identifier text,action_value text,writing boolean,expected_actor uuid DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE actor uuid;item jsonb;assigned jsonb;gateway uuid;operation farm.pond_operation_targets%ROWTYPE;historical boolean:=false;
BEGIN
 actor:=iam.require_capability(action_value);
 IF expected_actor IS NOT NULL AND actor<>expected_actor THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REQUIRED'; END IF;
 item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL OR NOT iam.capability_allows_station((item->>'station_id')::uuid) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF writing THEN
  IF item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TARGET_INACTIVE'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 END IF;
 IF resource_kind='UNIT' THEN
  IF identifier IS DISTINCT FROM selected_unit::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF resource_kind='STATION' THEN
  IF identifier IS DISTINCT FROM item->>'station_id' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF resource_kind='GATEWAY' THEN
  SELECT g.gateway_id INTO gateway FROM iot.gateways g WHERE g.gateway_id::text=identifier OR g.gateway_code=identifier;
 ELSIF resource_kind='ONBOARDING' THEN
  SELECT s.gateway_id INTO gateway FROM iot.gateway_onboardings s WHERE s.id::text=identifier;
 ELSIF resource_kind='SENSOR' THEN
  SELECT s.gateway_id INTO gateway FROM iot.sensors s WHERE s.sensor_id::text=identifier OR s.sensor_code=identifier;
 ELSIF resource_kind IN('MQTT_REQUEST','APP_DEPLOYMENT','DIAGNOSTIC','ADDRESS') THEN
  SELECT * INTO operation FROM farm.pond_operation_targets p
   WHERE p.operation_kind=resource_kind AND p.operation_id::text=identifier;
  IF operation.operation_id IS NULL OR operation.unit_id<>selected_unit
   OR operation.organization_id IS DISTINCT FROM (item->>'organization_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  gateway:=operation.gateway_id;historical:=NOT writing;
 ELSE RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF resource_kind NOT IN('UNIT','STATION') AND NOT historical THEN
  assigned:=farm.collection_pond_assignment(gateway,clock_timestamp());
  IF assigned IS NULL OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
   OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text
   OR assigned->>'organization_id' IS DISTINCT FROM item->>'organization_id' THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 END IF;
 PERFORM set_config('farm.request_unit_id',selected_unit::text,true),
  set_config('farm.request_admin_id',actor::text,true),
  set_config('farm.request_gateway_id',coalesce(gateway::text,''),true),
  set_config('farm.request_read_operation_kind',CASE WHEN historical THEN resource_kind ELSE '' END,true),
  set_config('farm.request_read_operation_id',CASE WHEN historical THEN identifier ELSE '' END,true);
 RETURN item||jsonb_build_object('gateway_id',gateway,'historical_operation_read',historical);
END $$;
COMMIT;
