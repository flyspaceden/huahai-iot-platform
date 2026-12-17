-- 136：改盒子名称。
--   （计划 docs/plans/DEVICE_MANAGEMENT_STEPS234_PLAN_20261216.md Task 5）
--   iot.set_gateway_display_name(uuid, text)  只管改名：去掉首尾空格，1–120 字。不判断权限，由调用它的函数判断，
--     不授给任何登录角色；改名接口和“换一台新盒子”共用。属主 huahai_admin_rpc_owner 在 iot.gateways 上
--     已有行策略 service_gateways_access，只补 display_name 一列的 UPDATE。
--   admin_rpc.rename_gateway(...)  后台改名：装着的盒子必须带它所在的塘，按塘核对范围；
--     没装的不带塘，只有管整个基地或全公司的人能改（和设备列表里谁看得到“没装”的盒子一致）。
--   iot.gateway_onboardings.display_name 不跟着改：它用来核对重试是不是同一次接入。
-- 不改已有数据和别的函数，可重复执行。
-- 回退：sql/baseline/next/rollback/136_rename_gateway_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m136_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

GRANT UPDATE (display_name) ON iot.gateways TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION iot.set_gateway_display_name(target uuid, name_value text) RETURNS iot.gateways
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE item iot.gateways%ROWTYPE;
BEGIN
  name_value := btrim(name_value);
  IF name_value IS NULL OR length(name_value) NOT BETWEEN 1 AND 120 THEN
    RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  UPDATE iot.gateways SET display_name = name_value WHERE gateway_id = target RETURNING * INTO item;
  IF item.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN item;
END $$;
ALTER FUNCTION iot.set_gateway_display_name(uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iot.set_gateway_display_name(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.set_gateway_display_name(uuid, text) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.rename_gateway(
  target uuid, selected_unit uuid, expected bigint, name text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'farm', 'iot' AS $$
DECLARE actor uuid; org uuid; station uuid; scope jsonb; result jsonb;
DECLARE before_item iot.gateways%ROWTYPE; item iot.gateways%ROWTYPE;
BEGIN
  IF target IS NULL OR expected IS NULL OR expected < 1
    OR jsonb_typeof(command_value->'audit_event') IS DISTINCT FROM 'object' THEN
    RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  actor := iam.require_capability('gateway.update');
  IF selected_unit IS NOT NULL THEN
    scope := admin_rpc.pond_configuration_begin(target, selected_unit, 'gateway.update');
    org := (scope->>'organization_id')::uuid;
    station := (scope->>'station_id')::uuid;
  ELSE
    SELECT s.organization_id, s.station_id INTO org, station
    FROM iot.gateways g JOIN iot.stations s USING (station_id) WHERE g.gateway_id = target;
    -- capability_allows_station 对 gateway.update 放行“只管其中一口塘”的人，没装的盒子他们看不到，所以再按整个基地核一次
    IF org IS NULL OR NOT iam.capability_allows_station(station)
      OR NOT (iam.company_full_access_active(actor, org)
        OR coalesce(iam.linked_member_station_scope(actor, org, station, true), true)) THEN
      RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF NOT iam.function_row_allows(actor, org, 'gateway.update') THEN
      RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
    -- 装着的盒子不带塘就绕开了塘的范围
    IF farm.collection_pond_assignment(target, clock_timestamp()) IS NOT NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:POND_REQUIRED'; END IF;
  END IF;
  SELECT * INTO before_item FROM iot.gateways WHERE gateway_id = target FOR UPDATE;
  IF before_item.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF before_item.auth_status = 'REVOKED' THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_REVOKED_IMMUTABLE'; END IF;
  item := iot.set_gateway_display_name(target, name);
  result := admin_rpc.gateway_json(item);
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_set(command_value, '{audit_event}', (command_value->'audit_event')
      || jsonb_build_object('organization_id', org, 'station_id', station)),
    'gateway', target::text, admin_rpc.gateway_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END $$;
ALTER FUNCTION admin_rpc.rename_gateway(uuid, uuid, bigint, text, jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.rename_gateway(uuid, uuid, bigint, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.rename_gateway(uuid, uuid, bigint, text, jsonb) TO huahai_admin_login;

DO $post$ BEGIN
  IF (SELECT ok_before FROM _m136_contract) IS DISTINCT FROM farm._history_contract_ok() THEN
    RAISE EXCEPTION '136 被拒绝：历史合同在迁移前后不一致'; END IF;
END $post$;
COMMIT;
