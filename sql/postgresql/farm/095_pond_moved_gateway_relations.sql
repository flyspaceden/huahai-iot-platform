-- 跨基地移动后按当前业务塘读取最小盒子关系，不扩大配置、凭据或控制权限。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION farm.pond_gateway_relations(selected_unit uuid,selected_at timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE unit farm.production_units%ROWTYPE;rows jsonb;
BEGIN
 SELECT * INTO unit FROM farm.production_units WHERE unit_id=selected_unit AND unit_type='POND';
 IF unit.unit_id IS NULL OR selected_at IS NULL OR selected_at>clock_timestamp()
  OR farm.company() IS NOT NULL AND unit.organization_id IS DISTINCT FROM farm.company() THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH eligible AS MATERIALIZED(
  SELECT g.gateway_id,g.gateway_code,g.display_name,g.auth_status,g.version
  FROM iot.gateways g JOIN iot.stations st USING(station_id) WHERE st.organization_id=unit.organization_id
 ), assigned AS MATERIALIZED(
  SELECT g.*,farm.collection_pond_assignment(g.gateway_id,selected_at) AS proof FROM eligible g
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',g.gateway_id,'station_id',unit.station_id,
  'gateway_code',g.gateway_code,'display_name',coalesce(g.display_name,g.gateway_code),
  'auth_status',g.auth_status,'version',g.version,'unit_id',selected_unit,'assignment_basis',proof->>'basis',
  'target_registered_at',proof->'recorded_at','control_eligible',false) ORDER BY g.gateway_code),'[]') INTO rows
 FROM assigned g WHERE proof->>'resolution_state'='RESOLVED' AND proof->>'unit_id'=selected_unit::text
  AND proof->>'organization_id'=unit.organization_id::text AND proof->>'station_id'=unit.station_id::text;
 RETURN rows;
END $$;
ALTER FUNCTION farm.pond_gateway_relations(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_gateway_relations(uuid,timestamptz) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_gateway_relations(uuid,timestamptz) TO huahai_admin_data_rpc_owner;

ALTER FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) RENAME TO pond_gateway_catalog_for_action_pre_moved_095;
REVOKE ALL ON FUNCTION admin_rpc.pond_gateway_catalog_for_action_pre_moved_095(uuid,text) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.pond_gateway_catalog_for_action(selected_unit uuid,action_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
BEGIN
 IF action_value IS NULL OR action_value NOT IN('gateway.read','sensor.read','telemetry.read','sensor.create') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF action_value='gateway.read' THEN
  RETURN admin_rpc.pond_gateway_catalog_for_action_pre_moved_095(selected_unit,action_value); END IF;
 PERFORM admin_rpc.require_pond(selected_unit,action_value);
 RETURN jsonb_build_object('items',farm.pond_gateway_relations(selected_unit,clock_timestamp()),
  'unit_id',selected_unit,'read_only',true,'has_more',false,'operation',action_value,'minimal_relation',true);
END $$;
ALTER FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_gateway_catalog_for_action(uuid,text) TO huahai_admin_login;
COMMIT;
