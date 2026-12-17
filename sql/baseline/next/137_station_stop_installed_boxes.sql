-- 137：停用基地只看还装着的盒子。
--   （计划 docs/plans/DEVICE_MANAGEMENT_STEPS234_PLAN_20261216.md Task 5）
--   farm.station_gateways(uuid)  停用这个基地会牵连的盒子：现在装在这里的，或者登记基地（iot.gateways.station_id）
--     是这里、还没拆回报废的。后一种也要算：设备认证和收数都要求登记基地是启用的，换到别的基地的塘以后登记基地不变。
--     归属有冲突的也算，宁可多挡；从没装过、已被平台撤销的不算。
--     elsewhere = 只是登记在这里、现在装在别的基地；cancelled = 取消接入且平台从没收到过它
--     （和 huahai_iot_farm/place_boxes.py 的 cancelled 同口径），这种不挡。
--     放在农事侧：后台属主受 iot.gateways 行策略限制，从别的基地换过来的盒子可能看不见。
--   farm.station_installed_gateways(uuid)  上面去掉 cancelled 和 elsewhere 的数量。
--   admin_rpc.transition_station  原来按 auth_status='ACTIVE' 数：拆回的会挡，刚登记的不挡。改成用上面两个函数，
--     装在别的基地的另报 STATION_GATEWAYS_INSTALLED_ELSEWHERE；旧版 iot.sensors 登记也只看这些盒子上的。
--     取库里当前定义，标记恰好出现 1 次才替换，否则中止。
-- 只调用登记过的 farm.collection_pond_assignment，不改它也不改它的授权。不改已有数据，可重复执行。
-- 回退：sql/baseline/next/rollback/137_station_stop_installed_boxes_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m137_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

CREATE OR REPLACE FUNCTION farm.station_gateways(target uuid)
RETURNS TABLE(gateway_id uuid, elsewhere boolean, cancelled boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  WITH boxes AS MATERIALIZED (
    SELECT g.gateway_id, g.auth_status, g.last_seen_at, g.station_id = target AS registered_here,
      farm.collection_pond_assignment(g.gateway_id, clock_timestamp()) AS place,
      -- 和 collection_service.retirement 同口径：去掉作废的，更正过的看最新一版，再看最后一条是不是拆回或报废
      coalesce((SELECT c.change_kind = 'RETIRE' FROM farm.collection_changes c
        WHERE c.organization_id = s.organization_id AND c.change_kind IN ('DEPLOY', 'RETIRE')
          AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'GATEWAY', 'id', g.gateway_id::text))
          AND c.payload->>'gateway_id' = g.gateway_id::text AND c.operation <> 'VOID'
          AND NOT EXISTS (SELECT 1 FROM farm.collection_changes n
            WHERE n.record_id = c.record_id AND n.revision > c.revision)
        ORDER BY c.occurred_at DESC, c.change_id DESC LIMIT 1), false) AS retired,
      EXISTS (SELECT 1 FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
        ON r.kind = 'GATEWAY' AND r.id = d.gateway_id AND r.timeline_version = d.version
        WHERE d.gateway_id = g.gateway_id AND d.station_id = target AND d.valid_from <= clock_timestamp()
          AND (d.valid_until IS NULL OR d.valid_until > clock_timestamp())) AS deployed_here
    FROM iot.stations base
    JOIN iot.stations s ON s.organization_id = base.organization_id
    JOIN iot.gateways g ON g.station_id = s.station_id
    WHERE base.station_id = target)
  SELECT b.gateway_id,
    coalesce(b.place->>'resolution_state' = 'RESOLVED' AND b.place->>'station_id' <> target::text, false),
    b.last_seen_at IS NULL
      AND (SELECT o.phase FROM iot.gateway_onboardings o WHERE o.gateway_id = b.gateway_id
           ORDER BY o.created_at DESC LIMIT 1) IS NOT DISTINCT FROM 'CANCELLED'
      AND NOT EXISTS (SELECT 1 FROM iot.sensor_control_state c
           WHERE c.gateway_id = b.gateway_id AND c.last_hello_at IS NOT NULL)
      AND NOT EXISTS (SELECT 1 FROM iot.channel_public_latest l WHERE l.gateway_id = b.gateway_id)
  FROM boxes b
  WHERE b.place->>'station_id' = target::text OR b.deployed_here
    -- 归属为空时不能看部署记录：从没装过的盒子报废，只有一条登记，没有部署记录
    OR b.registered_here AND (b.place IS NOT NULL OR NOT b.retired AND b.auth_status <> 'REVOKED')
$$;
ALTER FUNCTION farm.station_gateways(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.station_gateways(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.station_gateways(uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION farm.station_installed_gateways(target uuid) RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT count(*)::integer FROM farm.station_gateways(target) g WHERE NOT g.cancelled AND NOT g.elsewhere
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
  ) THEN RAISE EXCEPTION 'HUAI_REASON:STATION_ACTIVE_GATEWAYS_PRESENT'; END IF;$old$,
$new$  IF target_status <> 'ACTIVE' AND farm.station_installed_gateways(before_item.station_id) > 0 THEN
    RAISE EXCEPTION 'HUAI_REASON:STATION_ACTIVE_GATEWAYS_PRESENT'; END IF;
  IF target_status <> 'ACTIVE' AND EXISTS (
    SELECT 1 FROM farm.station_gateways(before_item.station_id) AS box WHERE box.elsewhere AND NOT box.cancelled
  ) THEN RAISE EXCEPTION 'HUAI_REASON:STATION_GATEWAYS_INSTALLED_ELSEWHERE'; END IF;$new$],
  [
$old$    WHERE gateway.station_id = before_item.station_id AND sensor.status = 'ACTIVE'$old$,
$new$    WHERE sensor.status = 'ACTIVE'
      AND gateway.gateway_id IN (SELECT box.gateway_id FROM farm.station_gateways(before_item.station_id) AS box)$new$]];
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
