-- 完整盒子目录按当前业务塘读取；技术原基地和原档案保持不变。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION farm.pond_gateway_records(selected_unit uuid,selected_at timestamptz) RETURNS SETOF iot.gateways
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT g.* FROM iot.gateways g JOIN jsonb_array_elements(farm.pond_gateway_relations(selected_unit,selected_at)) item
 ON item->>'gateway_id'=g.gateway_id::text
$$;
ALTER FUNCTION farm.pond_gateway_records(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_gateway_records(uuid,timestamptz) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_gateway_records(uuid,timestamptz) TO huahai_admin_data_rpc_owner;
CREATE OR REPLACE FUNCTION admin_rpc.pond_gateway_catalog_for_action(selected_unit uuid,action_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;rows jsonb;selected_at timestamptz:=clock_timestamp();
BEGIN
 IF action_value IS NULL OR action_value NOT IN('gateway.read','sensor.read','telemetry.read','sensor.create') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 item:=admin_rpc.require_pond(selected_unit,action_value);
 IF action_value<>'gateway.read' THEN
  RETURN jsonb_build_object('items',farm.pond_gateway_relations(selected_unit,selected_at),
   'unit_id',selected_unit,'read_only',true,'has_more',false,'operation',action_value,'minimal_relation',true); END IF;
 WITH readings AS MATERIALIZED(
  SELECT DISTINCT r.frozen->>'gateway_id' AS gateway_id
  FROM farm.collection_channel_rows((item->>'station_id')::uuid,selected_unit,NULL,NULL,true,NULL,NULL,NULL) r
 ), gateways AS MATERIALIZED(
  SELECT g,farm.collection_pond_assignment(g.gateway_id,selected_at) AS proof FROM farm.pond_gateway_records(selected_unit,selected_at) g
 ) SELECT coalesce(jsonb_agg(admin_rpc.gateway_json(g)||jsonb_build_object('unit_id',selected_unit,
  'business_station_id',item->'station_id','assignment_basis',proof->>'basis','target_registered_at',proof->'recorded_at',
  'assignment_state',CASE WHEN EXISTS(SELECT 1 FROM readings r WHERE r.gateway_id=(g).gateway_id::text)
   THEN 'HAS_DATA' ELSE 'WAITING_DATA' END,'control_eligible',false) ORDER BY (g).gateway_code),'[]') INTO rows
 FROM gateways;
 RETURN jsonb_build_object('items',rows,'unit_id',selected_unit,'read_only',true,'has_more',false,'operation',action_value,'minimal_relation',false);
END $$;
COMMIT;
