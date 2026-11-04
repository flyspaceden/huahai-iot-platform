-- 塘口网关档案仅更正序列号，沿用原版本锁和审计。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE FUNCTION admin_rpc.pond_gateway_serial_context(identifier text,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;targets uuid[];
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.update');
 IF item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TARGET_INACTIVE'; END IF;
 SELECT array_agg(g.gateway_id) INTO targets
 FROM farm.pond_gateway_records(selected_unit,clock_timestamp()) g
 WHERE g.gateway_code=identifier OR g.gateway_id::text=identifier;
 IF cardinality(targets) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN jsonb_build_object('gateway_id',targets[1],'unit_id',selected_unit,
  'organization_id',item->'organization_id','station_id',item->'station_id');
END $$;
ALTER FUNCTION admin_rpc.pond_gateway_serial_context(text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_gateway_serial_context(text,uuid) FROM PUBLIC,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_gateway_serial_context(text,uuid) TO huahai_admin_login;

CREATE POLICY pond_gateway_serial_edit ON iot.gateways FOR UPDATE TO huahai_admin_data_rpc_owner
 USING(gateway_id::text=current_setting('huai.pond_serial_gateway',true)
  AND admin_rpc.pond_configuration_allowed(gateway_id,true))
 WITH CHECK(gateway_id::text=current_setting('huai.pond_serial_gateway',true)
  AND admin_rpc.pond_configuration_allowed(gateway_id,true));

CREATE FUNCTION admin_rpc.update_gateway_serial_for_pond(identifier text,selected_unit uuid,
 expected bigint,changes jsonb,command_value jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
DECLARE scope jsonb;target uuid;result jsonb;old_marker text;
BEGIN
 IF expected IS NULL OR expected<1 OR jsonb_typeof(changes) IS DISTINCT FROM 'object'
  OR NOT changes ? 'serial_no' OR changes-'serial_no'<>'{}'::jsonb
  OR jsonb_typeof(changes->'serial_no') NOT IN('string','null')
  OR length(changes->>'serial_no')>128 OR jsonb_typeof(command_value->'audit_event') IS DISTINCT FROM 'object'
  THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 scope:=admin_rpc.pond_gateway_serial_context(identifier,selected_unit);
 target:=(scope->>'gateway_id')::uuid;
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.update');
 old_marker:=current_setting('huai.pond_serial_gateway',true);
 PERFORM set_config('huai.pond_serial_gateway',target::text,true);
 result:=admin_rpc.update_gateway(target::text,expected,changes,
  jsonb_set(command_value,'{audit_event}',(command_value->'audit_event')||jsonb_build_object(
   'organization_id',scope->'organization_id','station_id',scope->'station_id')));
 PERFORM set_config('huai.pond_serial_gateway',coalesce(old_marker,''),true);
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.update_gateway_serial_for_pond(text,uuid,bigint,jsonb,jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.update_gateway_serial_for_pond(text,uuid,bigint,jsonb,jsonb)
 FROM PUBLIC,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION admin_rpc.update_gateway_serial_for_pond(text,uuid,bigint,jsonb,jsonb) TO huahai_admin_login;

-- 农事模式的档案写入使用塘口入口，旧探头参数由版本化采集配置维护。
REVOKE EXECUTE ON FUNCTION admin_rpc.update_gateway(text,bigint,jsonb,jsonb),
 admin_rpc.update_sensor(text,bigint,jsonb,jsonb) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
COMMIT;
