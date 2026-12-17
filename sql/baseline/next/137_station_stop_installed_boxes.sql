-- 137：停用基地只看还装着的盒子。
--   （计划 docs/plans/DEVICE_MANAGEMENT_STEPS234_PLAN_20261216.md Task 5）
--   farm.station_installed_gateways(uuid)  现在装在这个基地的盒子数，含只登记了塘、还没上线的，塘停用了也算；
--     不含取消接入且平台从没收到过它的（和 huahai_iot_farm/place_boxes.py 的 cancelled 同口径）。
--     放在农事侧：后台属主受 iot.gateways 行策略限制，从别的基地换过来的盒子可能看不见。
--   admin_rpc.transition_station  原来按 auth_status='ACTIVE' 数：拆回的会挡，刚登记的不挡。改成用上面的数；
--     旧版 iot.sensors 登记也只看还装在本基地的盒子上的。取库里当前定义，标记恰好出现 1 次才替换，否则中止。
-- 只调用登记过的 farm.collection_pond_assignment，不改它也不改它的授权。不改已有数据，可重复执行。
-- 回退：sql/baseline/next/rollback/137_station_stop_installed_boxes_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m137_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

CREATE OR REPLACE FUNCTION farm.station_installed_gateways(target uuid) RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT count(*)::integer
  FROM iot.stations base
  JOIN iot.stations s ON s.organization_id = base.organization_id
  JOIN iot.gateways g ON g.station_id = s.station_id
  CROSS JOIN LATERAL farm.collection_pond_assignment(g.gateway_id, clock_timestamp()) place
  WHERE base.station_id = target
    AND place->>'resolution_state' = 'RESOLVED' AND place->>'station_id' = target::text
    AND NOT (
      g.last_seen_at IS NULL
      AND (SELECT o.phase FROM iot.gateway_onboardings o WHERE o.gateway_id = g.gateway_id
           ORDER BY o.created_at DESC LIMIT 1) IS NOT DISTINCT FROM 'CANCELLED'
      AND NOT EXISTS (SELECT 1 FROM iot.sensor_control_state c
           WHERE c.gateway_id = g.gateway_id AND c.last_hello_at IS NOT NULL)
      AND NOT EXISTS (SELECT 1 FROM iot.channel_public_latest l WHERE l.gateway_id = g.gateway_id))
$$;
ALTER FUNCTION farm.station_installed_gateways(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.station_installed_gateways(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.station_installed_gateways(uuid) TO huahai_admin_data_rpc_owner;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  [
$old$  IF target_status <> 'ACTIVE' AND EXISTS (
    SELECT 1 FROM iot.gateways WHERE station_id = before_item.station_id AND auth_status = 'ACTIVE'
  ) THEN$old$,
$new$  IF target_status <> 'ACTIVE' AND farm.station_installed_gateways(before_item.station_id) > 0 THEN$new$],
  [
$old$    WHERE gateway.station_id = before_item.station_id AND sensor.status = 'ACTIVE'$old$,
$new$    WHERE sensor.status = 'ACTIVE'
      AND farm.collection_pond_assignment(gateway.gateway_id, clock_timestamp())->>'station_id'
        = before_item.station_id::text$new$]];
 edit text[]; definition text; old_count int; new_count int;
 target constant regprocedure := 'admin_rpc.transition_station(text,bigint,text,jsonb)'::regprocedure;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[1], ''))) / length(edit[1]);
  new_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '137 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', target, old_count, new_count; END IF;
  EXECUTE replace(definition, edit[1], edit[2]);
 END LOOP;
END $patch$;

DO $post$ BEGIN
  IF (SELECT ok_before FROM _m137_contract) IS DISTINCT FROM farm._history_contract_ok() THEN
    RAISE EXCEPTION '137 被拒绝：历史合同在迁移前后不一致'; END IF;
END $post$;
COMMIT;
