-- 143：盒子设置按差额保存（2026-12-16，设计 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 第 9-11 节）。
--   farm.collection_probe_place(uuid)            一只探头现在在哪台盒子、设备号是什么；只有登记计划的也认
--   farm.collection_box_configuration_gap(uuid)  盒子最新设置和实际接线差什么：remove 有登记证明已经不在这台上的，
--                                                add 换过来还没进设置的；拿不准的都不动，unproven 表示有待核对的
--   admin_rpc.box_change_context / box_change_save        读当前设置和差额 / 只许存“旧设置 - 全部 remove + 指定换盒”；
--                                                        盒子没有接受最新一版时，另许原样再存一版
--   admin_rpc.sensor_address_apply_context / sensor_address_apply  改地址写成后，只把那一只探头的地址存进设置
--   这条路自带一套“开始 / 允许 / 保存 / 沿袭”和行级策略，做法同 sensor_initial_*；保存核心从库里当前的
--     sensor_configuration_save_pond_core_097 生成（含 139 的型号复制），标记数对不上就中止。
--   后台码 sensor:move（动作 probe.move），跟着“探头换盒”走；有人被单独开关过换盒的，补同样一条。
-- 顺带修两处线上老问题：
--   1. 旧的“换盒并同步设置”存新一版时，没给同盒只有登记计划的探头补登记，它们的新读数归不到塘；
--   2. 给新一版登记计划时，别的盒子换过来的探头会被当成新探头重复建档，换出去又撤销的则被漏掉。
-- 不动 farm.history_projection_contract 登记的任何对象。迁移前为 t 时迁移后必须仍为 t。可重复执行。
-- 回退：sql/baseline/next/rollback/143_box_configuration_gap_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE TEMP TABLE _m143_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

-- ── 1. 权限：后台码 sensor:move ───────────────────────────────────────────────
INSERT INTO iam.permissions (permission_code, resource, action, risk_level, maker_checker_required)
VALUES ('sensor:move', 'sensor', 'move', 'SENSITIVE', false) ON CONFLICT DO NOTHING;
INSERT INTO iam.function_permission_catalog (permission_code, label, group_code, platform_only, delegable)
VALUES ('sensor:move', '传感器 · 换盒', 'sensor', false, true) ON CONFLICT DO NOTHING;
INSERT INTO iam.role_permissions (role_id, permission_id)
SELECT rp.role_id, n.permission_id FROM iam.role_permissions rp
JOIN iam.permissions old ON old.permission_id = rp.permission_id AND old.permission_code = 'gateway:update'
JOIN iam.permissions n ON n.permission_code = 'sensor:move'
ON CONFLICT DO NOTHING;

-- 与 src/huahai_iot_farm/permission_items.py 一致（013 的清单也同步改了，单独重跑 013 不倒退）
UPDATE farm.permission_items SET label = '加探头', backend_implied = ARRAY['gateway:read', 'sensor:read'] WHERE item_key = 'add_probe';
UPDATE farm.permission_items SET backend_codes = ARRAY['sensor:move'],
  backend_implied = ARRAY['gateway:read', 'sensor:read'] WHERE item_key = 'probe_move';

-- 被单独关掉或打开“探头换盒”的人，后台码跟着一样。表强制行级安全且只认当前公司，逐公司补。
DO $overrides$
DECLARE company uuid; original text := current_setting('farm.organization_id', true);
BEGIN
  FOR company IN SELECT organization_id FROM iot.organizations LOOP
    PERFORM set_config('farm.organization_id', company::text, true);
    INSERT INTO farm.member_permission_overrides (organization_id, membership_id, permission_code, allowed, updated_by)
    SELECT o.organization_id, o.membership_id, 'sensor:move', o.allowed, o.updated_by
    FROM farm.member_permission_overrides o
    WHERE o.organization_id = company AND o.permission_code = 'collection.transfer'
    ON CONFLICT DO NOTHING;
  END LOOP;
  PERFORM set_config('farm.organization_id', coalesce(original, ''), true);
END $overrides$;

-- ── 2. 差额 ──────────────────────────────────────────────────────────────────
-- state：PLACED 在某台盒子上 | OFF 时间段已结束（取下了）| UNPROVEN 待核对 | UNKNOWN 没有任何登记
CREATE OR REPLACE FUNCTION farm.collection_probe_place(asset uuid)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $function$
  WITH periods AS (
    SELECT p.* FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
      ON r.kind = 'SENSOR' AND r.id = p.physical_asset_id AND r.timeline_version = p.version
    WHERE p.physical_asset_id = asset
  ), opened AS (
    -- 手机时间不准，登记可能比现在晚几分钟：还没开始的也算装着，前后两段都没到头时以最后那段为准
    SELECT * FROM periods p WHERE valid_until IS NULL OR valid_until > clock_timestamp()
      AND NOT EXISTS (SELECT 1 FROM periods l WHERE l.valid_until IS NULL)
  ), planned AS (
    SELECT t.gateway_id, t.technical_asset_id FROM farm.sensor_config_pond_targets t
    WHERE t.physical_asset_id = asset ORDER BY t.config_revision DESC LIMIT 1
  )
  SELECT CASE
    WHEN (SELECT count(*) > 1 OR bool_or(resolution_state <> 'RESOLVED') FROM opened)
      THEN jsonb_build_object('state', 'UNPROVEN', 'gateway_ids', (SELECT jsonb_agg(gateway_id) FROM opened))
    WHEN EXISTS (SELECT 1 FROM opened) THEN (SELECT jsonb_build_object('state', 'PLACED', 'gateway_id', gateway_id,
      'technical_asset_id', technical_asset_id, 'basis_change_id', basis_change_id) FROM opened)
    WHEN EXISTS (SELECT 1 FROM periods) THEN jsonb_build_object('state', 'OFF')
    WHEN EXISTS (SELECT 1 FROM planned) THEN (SELECT jsonb_build_object('state', 'PLACED', 'gateway_id', gateway_id,
      'technical_asset_id', technical_asset_id, 'basis_change_id', NULL) FROM planned)
    ELSE jsonb_build_object('state', 'UNKNOWN') END
$function$;
ALTER FUNCTION farm.collection_probe_place(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_probe_place(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_probe_place(uuid) TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION iot.gateway_bus_ids(uuid) TO huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION farm.collection_box_configuration_gap(target uuid)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $function$
DECLARE org uuid; config jsonb; desired bigint; result jsonb; removed jsonb := '[]'; added jsonb := '[]';
DECLARE sync text; unproven boolean := false; entry record; spot jsonb; arrival farm.collection_changes%ROWTYPE; head farm.collection_changes%ROWTYPE;
DECLARE device jsonb; last_away bigint;
BEGIN
 SELECT s.organization_id, coalesce(cs.desired_revision, 0), v.canonical_payload::jsonb, coalesce(cs.sync_status, 'NOT_CONFIGURED')
  INTO org, desired, config, sync
 FROM iot.gateways g JOIN iot.stations s USING (station_id)
 LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id = g.gateway_id
 LEFT JOIN iot.sensor_configuration_versions v ON v.gateway_id = g.gateway_id AND v.revision = cs.desired_revision
 WHERE g.gateway_id = target;
 IF org IS NULL OR (farm.company() IS NOT NULL OR session_user = 'huahai_farm_runtime'
   OR current_setting('role', true) = 'huahai_farm_runtime') AND org IS DISTINCT FROM farm.company() THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 result := jsonb_build_object('gateway_id', target, 'expected_revision', desired,
  'bus_ids', iot.gateway_bus_ids(target), 'sync_status', sync, 'unproven', unproven, 'remove', removed, 'add', added);
 -- 拆回、报废、从没装过的盒子存不了设置，也就没有要同步的
 IF farm.collection_pond_assignment(target, clock_timestamp())->>'resolution_state' IS DISTINCT FROM 'RESOLVED' THEN
  RETURN result; END IF;

 FOR entry IN
  WITH known AS (
   SELECT c.physical_asset_id, c.technical_asset_id FROM farm.sensor_channel_instances c
    WHERE c.gateway_id = target AND c.organization_id = org
   UNION
   SELECT a.physical_asset_id, a.origin_technical_asset_id FROM farm.physical_sensor_assets a
    WHERE a.origin_gateway_id = target AND a.organization_id = org
  ), placed AS (
   SELECT k.physical_asset_id, k.technical_asset_id, farm.collection_probe_place(k.physical_asset_id) AS place FROM known k
  )
  SELECT p.technical_asset_id, p.physical_asset_id, p.place,
   p.place->>'state' = 'PLACED' AND p.place->>'gateway_id' = target::text
    AND p.place->>'technical_asset_id' = p.technical_asset_id AS here,
   EXISTS (SELECT 1 FROM jsonb_array_elements(config->'devices') d WHERE d->>'asset_id' = p.technical_asset_id) AS configured,
   -- 同一个设备号只要有一只还在这台上、或说不准，就不动
   bool_or(p.place->>'state' IN ('UNPROVEN', 'UNKNOWN') OR (p.place->>'state' = 'PLACED'
    AND p.place->>'gateway_id' = target::text AND p.place->>'technical_asset_id' = p.technical_asset_id))
    OVER (PARTITION BY p.technical_asset_id) AS keep,
   -- 有登记证明这个设备号跟着它离开了：有效的换走或取下，或设备号就是为它换过来才生成的。
   -- 把设置里原有的探头认成它、后来撤销或更正走的不算：那只还在这台上用着
   EXISTS (SELECT 1 FROM farm.collection_changes c
    CROSS JOIN LATERAL (SELECT CASE WHEN c.change_kind = 'REMOVE' THEN c.payload->'installation'
     ELSE c.payload->'source_installation' END AS was, c.payload->'configuration_plan'->'already_configured' AS claimed) f
    WHERE c.organization_id = org AND c.change_kind IN ('TRANSFER', 'REMOVE')
     AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'SENSOR', 'id', p.physical_asset_id))
     AND (c.operation <> 'VOID' AND NOT EXISTS (SELECT 1 FROM farm.collection_changes n WHERE n.supersedes_change_id = c.change_id)
       AND f.was->>'gateway_id' = target::text AND f.was->>'technical_asset_id' = p.technical_asset_id
      OR c.change_kind = 'TRANSFER' AND f.claimed IS DISTINCT FROM 'true'::jsonb AND c.payload->>'target_gateway_id' = target::text
       AND c.payload#>>'{installation,technical_asset_id}' = p.technical_asset_id)) AS proven
  FROM placed p ORDER BY p.technical_asset_id, p.physical_asset_id
 LOOP
  IF entry.place->>'state' = 'UNPROVEN' AND (entry.configured OR entry.place->'gateway_ids' ? target::text) THEN unproven := true; END IF;
  IF entry.configured THEN
   IF entry.keep OR NOT entry.proven OR removed @> jsonb_build_array(jsonb_build_object('asset_id', entry.technical_asset_id)) THEN CONTINUE; END IF;
   SELECT * INTO head FROM farm.collection_changes c WHERE c.organization_id = org
    AND c.change_kind IN ('TRANSFER', 'REMOVE')
    AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'SENSOR', 'id', entry.physical_asset_id))
    ORDER BY c.attribution_revision DESC LIMIT 1;
   removed := removed || jsonb_build_array(jsonb_build_object('asset_id', entry.technical_asset_id,
    'physical_asset_id', entry.physical_asset_id, 'change_id', head.change_id, 'change_kind', head.change_kind,
    -- 旧网页的“换盒并同步设置”只认当前安装依据的那次换盒
    'plan_change_id', CASE WHEN head.change_kind = 'TRANSFER' AND head.operation <> 'VOID'
      AND head.change_id::text = entry.place->>'basis_change_id'
      AND head.payload->>'source_gateway_id' = target::text
      AND head.payload#>>'{source_installation,technical_asset_id}' = entry.technical_asset_id THEN head.change_id END));
   CONTINUE;
  END IF;
  IF NOT entry.here THEN CONTINUE; END IF;

  -- 它是哪一条登记带到这台盒子上的：最后一次“不在这里”之后的第一条。只改日期的更正不算重新带来。
  WITH history AS (
   SELECT c.attribution_revision, CASE
     WHEN c.change_kind = 'REMOVE' THEN false
     WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(c.after_value->'installations') i
       WHERE i->>'physical_asset_id' = entry.physical_asset_id::text) THEN
      EXISTS (SELECT 1 FROM jsonb_array_elements(c.after_value->'installations') i
       WHERE i->>'physical_asset_id' = entry.physical_asset_id::text AND i->>'valid_until' IS NULL
        AND i->>'gateway_id' = target::text AND i->>'technical_asset_id' = entry.technical_asset_id)
     -- 没有时间段：撤销后回到登记计划的那台
     ELSE EXISTS (SELECT 1 FROM farm.sensor_config_pond_targets t WHERE t.physical_asset_id = entry.physical_asset_id
       AND t.gateway_id = target AND t.technical_asset_id = entry.technical_asset_id) END AS here
   FROM farm.collection_changes c WHERE c.organization_id = org AND c.change_kind IN ('REGISTER', 'TRANSFER', 'REMOVE')
    AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'SENSOR', 'id', entry.physical_asset_id))
  ) SELECT coalesce(max(h.attribution_revision) FILTER (WHERE NOT h.here), 0) INTO last_away FROM history h;
  SELECT * INTO arrival FROM farm.collection_changes c WHERE c.organization_id = org
   AND c.change_kind IN ('REGISTER', 'TRANSFER', 'REMOVE') AND c.attribution_revision > last_away
   AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'SENSOR', 'id', entry.physical_asset_id))
   ORDER BY c.attribution_revision LIMIT 1;
  IF arrival.change_id IS NULL OR arrival.change_kind <> 'TRANSFER' THEN CONTINUE; END IF;
  -- 换过来以后进过设置、现在没有：是有人删的，不加回来
  IF EXISTS (SELECT 1 FROM iot.sensor_configuration_versions v
    CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
    WHERE v.gateway_id = target AND v.created_at > arrival.received_at AND d->>'asset_id' = entry.technical_asset_id) THEN
   CONTINUE; END IF;
  SELECT * INTO head FROM farm.collection_changes c WHERE c.record_id = arrival.record_id ORDER BY c.revision DESC LIMIT 1;
  device := CASE WHEN head.operation <> 'VOID' AND head.payload->>'target_gateway_id' = target::text
   THEN head.payload#>'{configuration_plan,target_device}' END;
  IF device->>'asset_id' IS DISTINCT FROM entry.technical_asset_id THEN
   -- 撤销后回到这台：用这台以前存过的最后一份
   SELECT d INTO device FROM iot.sensor_configuration_versions v
    CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
    WHERE v.gateway_id = target AND d->>'asset_id' = entry.technical_asset_id ORDER BY v.revision DESC LIMIT 1;
  END IF;
  IF device IS NULL THEN CONTINUE; END IF;
  added := added || jsonb_build_array(jsonb_build_object('asset_id', entry.technical_asset_id,
   'physical_asset_id', entry.physical_asset_id, 'change_id', head.change_id,
   'change_ids', (SELECT jsonb_agg(c.change_id ORDER BY c.revision) FROM farm.collection_changes c WHERE c.record_id = arrival.record_id),
   'plan_change_id', CASE WHEN head.operation <> 'VOID' AND head.change_id::text = entry.place->>'basis_change_id' THEN head.change_id END,
   'target_device', device));
 END LOOP;
 RETURN result || jsonb_build_object('unproven', unproven, 'remove', removed, 'add', added);
END $function$;
ALTER FUNCTION farm.collection_box_configuration_gap(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_box_configuration_gap(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_box_configuration_gap(uuid) TO huahai_farm_runtime, huahai_admin_data_rpc_owner;

-- ── 3. 开始、允许 ─────────────────────────────────────────────────────────────
-- require_pond 不认 probe.move；按塘管的人也能换盒，所以这里按塘判，不要求管整个基地
CREATE OR REPLACE FUNCTION admin_rpc.box_change_pond(selected_unit uuid, action_value text)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'farm'
AS $function$
DECLARE actor uuid; item jsonb; org uuid;
BEGIN
 IF action_value IS NULL OR action_value NOT IN ('probe.move', 'sensor.create') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor := iam.require_capability(action_value);
 item := farm.pond_admin_unit(selected_unit, actor);
 org := (item->>'organization_id')::uuid;
 IF item IS NULL OR NOT iam.company_full_access_active(actor, org) AND NOT coalesce(
   iam.linked_member_station_scope(actor, org, (item->>'station_id')::uuid, false), false) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT iam.function_row_allows(actor, org, action_value) THEN RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
 IF NOT iam.capability_allows(org, NULL) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN item;
END $function$;

-- 试存（huai.box_change_trial = 盒子:塘，只有 box_change_trial_* 会设）：还没装的盒子当作已经装在那口塘来核，
-- 换一台新盒子要在动手之前知道存不存得上。真正保存的 box_change_save 一进来就清掉它。
CREATE OR REPLACE FUNCTION farm.box_change_trial_identity(target uuid, selected_unit uuid)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $function$
BEGIN
 IF farm.collection_pond_assignment(target, clock_timestamp())->>'resolution_state' = 'RESOLVED' THEN RETURN NULL; END IF;
 RETURN (SELECT jsonb_build_object('gateway_id', g.gateway_id, 'node_id', g.node_id, 'technical_station_id', g.station_id,
   'station_id', u.station_id, 'organization_id', s.organization_id, 'source_type', s.source_type, 'data_truth', s.data_truth,
   'unit_id', u.unit_id)
  FROM iot.gateways g JOIN iot.stations s USING (station_id)
  JOIN farm.production_units u ON u.unit_id = selected_unit AND u.organization_id = s.organization_id
  WHERE g.gateway_id = target AND g.auth_status <> 'REVOKED');
END $function$;
ALTER FUNCTION farm.box_change_trial_identity(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.box_change_trial_identity(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.box_change_trial_identity(uuid,uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.box_change_identity(target uuid, selected_unit uuid)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $function$
 SELECT CASE WHEN current_setting('huai.box_change_trial', true) = target::text || ':' || selected_unit::text
   AND farm.pond_configuration_identity(target, selected_unit) IS NULL
  THEN farm.box_change_trial_identity(target, selected_unit) ELSE farm.pond_configuration_identity(target, selected_unit) END
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.box_change_begin(target uuid, action_value text, selected_unit uuid, writing boolean)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'farm', 'iam'
AS $function$
DECLARE actor uuid; assigned jsonb; item jsonb; unit uuid; identity jsonb; trial text := current_setting('huai.box_change_trial', true);
BEGIN
 IF target IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 actor := iam.require_capability(action_value);
 assigned := farm.collection_pond_assignment(target, clock_timestamp());
 IF assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED' AND split_part(trial, ':', 1) = target::text THEN
  assigned := jsonb_build_object('resolution_state', 'RESOLVED', 'unit_id', split_part(trial, ':', 2)); END IF;
 IF assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
  OR selected_unit IS NOT NULL AND assigned->>'unit_id' IS DISTINCT FROM selected_unit::text THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 unit := (assigned->>'unit_id')::uuid;
 item := admin_rpc.box_change_pond(unit, action_value);
 IF writing THEN
  IF item->>'status' <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TARGET_INACTIVE'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:' || (item->>'organization_id'), 0));
 END IF;
 identity := admin_rpc.box_change_identity(target, unit);
 IF identity IS NULL OR identity->>'organization_id' IS DISTINCT FROM item->>'organization_id'
  OR identity->>'station_id' IS DISTINCT FROM item->>'station_id' THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM set_config('farm.organization_id', item->>'organization_id', true),
  set_config('huai.box_change_gateway', target::text, true), set_config('huai.box_change_unit', unit::text, true),
  set_config('huai.box_change_actor', actor::text, true), set_config('huai.box_change_action', action_value, true);
 IF writing THEN PERFORM farm.sensor_initial_lock_gateway(target); END IF;
 RETURN identity;
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.box_change_allowed(target uuid, writing boolean)
RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'farm', 'iam'
AS $function$
DECLARE actor uuid; unit uuid; item jsonb; identity jsonb; action_value text;
BEGIN
 IF target IS NULL OR target::text IS DISTINCT FROM current_setting('huai.box_change_gateway', true) THEN RETURN false; END IF;
 action_value := current_setting('huai.box_change_action', true);
 unit := nullif(current_setting('huai.box_change_unit', true), '')::uuid;
 item := admin_rpc.box_change_pond(unit, action_value);
 actor := iam.require_capability(action_value);
 IF actor::text IS DISTINCT FROM current_setting('huai.box_change_actor', true)
  OR writing AND item->>'status' <> 'ACTIVE' THEN RETURN false; END IF;
 identity := admin_rpc.box_change_identity(target, unit);
 RETURN identity IS NOT NULL AND identity->>'organization_id' = item->>'organization_id';
EXCEPTION WHEN raise_exception OR invalid_text_representation THEN RETURN false;
END $function$;

-- 盒子的技术基地和它所在塘的基地
CREATE OR REPLACE FUNCTION admin_rpc.box_change_station(target uuid)
RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'farm'
AS $function$
DECLARE gateway uuid; identity jsonb;
BEGIN
 gateway := nullif(current_setting('huai.box_change_gateway', true), '')::uuid;
 IF gateway IS NULL OR NOT admin_rpc.box_change_allowed(gateway, false) THEN RETURN false; END IF;
 identity := admin_rpc.box_change_identity(gateway, current_setting('huai.box_change_unit', true)::uuid);
 RETURN target::text IN (identity->>'technical_station_id', identity->>'station_id');
EXCEPTION WHEN invalid_text_representation THEN RETURN false;
END $function$;

DO $owners$
DECLARE signature text;
BEGIN
 FOREACH signature IN ARRAY ARRAY['box_change_pond(uuid,text)', 'box_change_begin(uuid,text,uuid,boolean)',
  'box_change_allowed(uuid,boolean)', 'box_change_station(uuid)', 'box_change_identity(uuid,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.' || signature || ' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.' || signature || ' FROM PUBLIC';
 END LOOP;
END $owners$;

-- 策略先比事务设置再进函数：平时没有这个设置，不给别的查询添负担
DO $policies$
DECLARE name text;
 guard constant text := 'gateway_id::text = current_setting(''huai.box_change_gateway'', true) AND admin_rpc.box_change_allowed(gateway_id, %s)';
 place constant text := 'coalesce(current_setting(''huai.box_change_gateway'', true), '''') <> '''' AND admin_rpc.box_change_station(station_id)';
BEGIN
 FOREACH name IN ARRAY ARRAY['sensor_configuration_channel_identity', 'sensor_configuration_state',
  'sensor_configuration_versions', 'sensor_configuration_writes'] LOOP
  EXECUTE format('DROP POLICY IF EXISTS box_change_row ON iot.%I', name);
  EXECUTE format('CREATE POLICY box_change_row ON iot.%I TO huahai_admin_data_rpc_owner USING (%s) WITH CHECK (%s)',
   name, format(guard, 'false'), format(guard, 'true'));
 END LOOP;
 DROP POLICY IF EXISTS box_change_gateway ON iot.gateways;
 EXECUTE format('CREATE POLICY box_change_gateway ON iot.gateways TO huahai_admin_data_rpc_owner USING (%s) WITH CHECK (false)',
  format(guard, 'false'));
 DROP POLICY IF EXISTS box_change_baseline ON iot.sensor_app_gateway_baselines;
 EXECUTE format('CREATE POLICY box_change_baseline ON iot.sensor_app_gateway_baselines FOR SELECT TO huahai_admin_data_rpc_owner USING (%s)',
  format(guard, 'false'));
 DROP POLICY IF EXISTS box_change_station ON iot.stations;
 EXECUTE format('CREATE POLICY box_change_station ON iot.stations TO huahai_admin_data_rpc_owner USING (%s) WITH CHECK (false)', place);
 DROP POLICY IF EXISTS box_change_point ON iot.measurement_points;
 EXECUTE format('CREATE POLICY box_change_point ON iot.measurement_points TO huahai_admin_data_rpc_owner USING (%s) WITH CHECK (%s)', place, place);
END $policies$;

-- ── 4. 保存核心：从库里当前的函数体生成，不手抄第三份 ──────────────────────────────
DO $core$
DECLARE
 action_now constant text := 'current_setting(''huai.box_change_action'',true)';
 -- 来源函数, 新函数, 再往后每三个一组：要换的原文、次数、换成什么
 plans jsonb := jsonb_build_array(
  jsonb_build_array('admin_rpc.sensor_initial_replay_core(uuid,text,text)', 'admin_rpc.box_change_replay_core(uuid,text,text)',
   'admin_rpc.sensor_initial_replay_core(', 1, 'admin_rpc.box_change_replay_core(',
   '''sensor.create''', 1, action_now, 'admin_rpc.sensor_initial_allowed(', 1, 'admin_rpc.box_change_allowed('),
  jsonb_build_array('iot.sensor_initial_metric_core(uuid,jsonb)', 'iot.box_change_metric_core(uuid,jsonb)',
   'iot.sensor_initial_metric_core(', 1, 'iot.box_change_metric_core(',
   'admin_rpc.sensor_initial_allowed(', 1, 'admin_rpc.box_change_allowed('),
  jsonb_build_array('farm.sensor_initial_lineage_core(uuid,bigint)', 'farm.box_change_lineage_core(uuid,bigint)',
   'farm.sensor_initial_lineage_core(', 1, 'farm.box_change_lineage_core(',
   '''sensor.create''', 2, action_now, 'admin_rpc.sensor_initial_allowed(', 1, 'admin_rpc.box_change_allowed('),
  jsonb_build_array('admin_rpc.sensor_configuration_save_pond_core_097(uuid,bigint,text,text,text,text,uuid)',
   'admin_rpc.box_change_save_core(uuid,bigint,text,text,text,text,uuid)',
   'admin_rpc.sensor_configuration_save_pond_core_097(', 1, 'admin_rpc.box_change_save_core(',
   '''gateway.update''', 1, action_now, 'admin_rpc.pond_configuration_allowed(', 1, 'admin_rpc.box_change_allowed(',
   'admin_rpc.sensor_configuration_replay_pond_core_097(', 1, 'admin_rpc.box_change_replay_core(',
   'iot.sensor_configuration_metric_check_pond_core_097(', 1, 'iot.box_change_metric_core(',
   'farm.pond_configuration_identity(', 1, 'admin_rpc.box_change_identity(',
   '''huai.pond_config_unit''', 1, '''huai.box_change_unit''', 'admin_rpc.sensor_template_adopt(', 1, 'admin_rpc.sensor_template_adopt('));
 plan jsonb; body text; i integer; old_text text; found integer;
BEGIN
 FOR plan IN SELECT value FROM jsonb_array_elements(plans) LOOP
  body := pg_get_functiondef((plan->>0)::regprocedure);
  FOR i IN 0..(jsonb_array_length(plan) - 2) / 3 - 1 LOOP
   old_text := plan->>(2 + i * 3);
   found := (length(body) - length(replace(body, old_text, ''))) / length(old_text);
   IF found <> (plan->>(3 + i * 3))::integer THEN
    RAISE EXCEPTION '143 中止：% 里“%”应有 % 处，实际 % 处', plan->>0, old_text, plan->>(3 + i * 3), found; END IF;
   body := replace(body, old_text, plan->>(4 + i * 3));
  END LOOP;
  IF body ~ 'sensor_initial|huai[.]pond_config|pond_configuration_allowed|_097' THEN RAISE EXCEPTION '143 中止：% 还有没换掉的名字', plan->>0; END IF;
  EXECUTE body;
  EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_admin_data_rpc_owner', plan->>1);
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', plan->>1);
 END LOOP;
END $core$;

-- ── 5. 改已有函数：标记恰好 1 次才换 ───────────────────────────────────────────────
DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['iam.permission_for_admin_action(text)',
$old$ WHEN 'sensor.channel.calibrate' THEN 'sensor:calibrate'$old$,
$new$ WHEN 'sensor.channel.calibrate' THEN 'sensor:calibrate' WHEN 'probe.move' THEN 'sensor:move'$new$],
  -- 单独的老后台账号：没单独设过“换盒”的，跟着“网关档案维护”
  ['iam.function_override(uuid,uuid,text)',
$old$    WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END$old$,
$new$    WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update')
    WHEN 'sensor:move' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update') END$new$],
  ['farm.collection_saved_configuration_lineage()',
$old$ IF admin_rpc.sensor_initial_allowed(NEW.gateway_id,true) THEN$old$,
$new$ IF admin_rpc.box_change_allowed(NEW.gateway_id,true) THEN PERFORM farm.box_change_lineage_core(NEW.gateway_id,NEW.revision);
 ELSIF admin_rpc.sensor_initial_allowed(NEW.gateway_id,true) THEN$new$],
  ['admin_rpc.sensor_address_change_get(uuid,uuid)',
$old$    'new_address',job.new_address,'before_hex'$old$,
$new$    'new_address',job.new_address,'config_revision',job.config_revision,'before_hex'$new$],
  ['admin_rpc.pond_declare_configuration_snapshot(uuid,uuid,uuid,timestamptz,jsonb)',
$old$  IF asset.physical_asset_id IS NOT NULL AND EXISTS(SELECT 1 FROM farm.sensor_installation_periods p
   WHERE p.physical_asset_id=asset.physical_asset_id) THEN CONTINUE; END IF;$old$,
$new$  -- 从别的盒子换过来的：档案在原来那台名下，不能当新探头再建一份
  IF asset.physical_asset_id IS NULL AND EXISTS(SELECT 1 FROM farm.sensor_channel_instances c
   WHERE c.gateway_id=target AND c.technical_asset_id=entry->>'asset_id') THEN CONTINUE; END IF;
  -- 有安装时间段的按时间段归属；换盒又撤销的（时间段已作废、原来只有登记计划）仍要登记
  IF asset.physical_asset_id IS NOT NULL AND EXISTS(SELECT 1 FROM farm.sensor_installation_periods p
   WHERE p.physical_asset_id=asset.physical_asset_id)
   AND (EXISTS(SELECT 1 FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
     ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
     WHERE p.physical_asset_id=asset.physical_asset_id)
    OR NOT EXISTS(SELECT 1 FROM farm.sensor_config_pond_targets p
     WHERE p.physical_asset_id=asset.physical_asset_id AND p.gateway_id=target)) THEN CONTINUE; END IF;$new$],
  ['admin_rpc.collection_plan_configuration_save(uuid,text,uuid,bigint,text,text,text,text,uuid)',
$old$ RETURN admin_rpc.sensor_configuration_save_pond_core_097(target,expected,raw,payload_digest,key,request_digest,trace);$old$,
$new$ RETURN admin_rpc.pond_declare_saved_configuration(target,current_setting('huai.pond_config_unit',true)::uuid,
  iam.require_capability('gateway.update'),
  admin_rpc.sensor_configuration_save_pond_core_097(target,expected,raw,payload_digest,key,request_digest,trace));$new$]];
 i integer; body text; changed integer := 0; total integer := array_length(edits, 1); done integer := 0;
BEGIN
 FOR i IN 1..total LOOP
  body := pg_get_functiondef(edits[i][1]::regprocedure);
  IF position(edits[i][3] IN body) > 0 THEN done := done + 1; CONTINUE; END IF;
  IF (length(body) - length(replace(body, edits[i][2], ''))) <> length(edits[i][2]) THEN
   RAISE EXCEPTION '143 中止：% 的原文和预期不一致', edits[i][1]; END IF;
  EXECUTE replace(body, edits[i][2], edits[i][3]);
  changed := changed + 1;
 END LOOP;
 IF changed NOT IN (0, total) THEN RAISE EXCEPTION '143 中止：已有函数只改过一部分（%/%）', done, total; END IF;
END $patch$;

-- 存了新一版以后，给只有登记计划的探头按新一版补登记；没有计划的盒子不用
CREATE OR REPLACE FUNCTION admin_rpc.pond_declare_saved_configuration(target uuid, selected_unit uuid, actor uuid, saved jsonb)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'farm'
AS $function$
BEGIN
 IF NOT coalesce((saved->>'replayed')::boolean, false) AND NOT coalesce((saved->>'noop')::boolean, false)
  AND EXISTS (SELECT 1 FROM farm.gateway_pond_targets WHERE gateway_id = target) THEN
  PERFORM admin_rpc.pond_declare_configuration(target, selected_unit, (saved->>'revision')::bigint, actor, clock_timestamp());
 END IF;
 RETURN saved;
END $function$;

-- ── 6. 换盒、取下以后存设置 ────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.box_change_snapshot(target uuid)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog', 'iot', 'admin_rpc'
AS $function$
DECLARE result jsonb;
BEGIN
 IF NOT admin_rpc.box_change_allowed(target, false) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT jsonb_build_object('gateway_id', g.gateway_id, 'node_id', g.node_id, 'desired_revision', coalesce(s.desired_revision, 0),
  'payload', v.canonical_payload, 'payload_hash', v.payload_hash, 'bus_ids', iot.gateway_bus_ids(g.gateway_id),
  'binding_current', v.gateway_id IS NULL OR (v.node_id = g.node_id AND v.station_id = g.station_id)) INTO result
 FROM iot.gateways g LEFT JOIN iot.sensor_configuration_state s USING (gateway_id)
 LEFT JOIN iot.sensor_configuration_versions v ON v.gateway_id = g.gateway_id AND v.revision = s.desired_revision
 WHERE g.gateway_id = target;
 IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN result;
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.box_change_context(target uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'farm', 'iot'
AS $function$
DECLARE identity jsonb; baseline jsonb;
BEGIN
 identity := admin_rpc.box_change_begin(target, 'probe.move', NULL, false);
 SELECT jsonb_build_object('node_id', node_id, 'technical_station_id', station_id, 'organization_id', organization_id,
  'max_devices', max_devices, 'max_channels', max_channels) INTO baseline
 FROM iot.sensor_app_gateway_baselines WHERE gateway_id = target;
 RETURN identity || jsonb_build_object('snapshot', admin_rpc.box_change_snapshot(target), 'baseline', baseline,
  'gap', farm.collection_box_configuration_gap(target));
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.box_change_save(target uuid, change_ids uuid[], expected bigint, raw text,
  payload_digest text, key text, request_digest text, trace uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'iot', 'farm', 'iam'
AS $function$
DECLARE identity jsonb; pond uuid; org uuid; station uuid; actor uuid; cached jsonb; previous jsonb; proposed jsonb;
DECLARE gap jsonb; wanted jsonb; remaining jsonb; item jsonb; channel jsonb; point uuid;
BEGIN
 PERFORM set_config('huai.box_change_trial', '', true);
 identity := admin_rpc.box_change_begin(target, 'probe.move', NULL, true);
 actor := iam.require_capability('probe.move');
 pond := (identity->>'unit_id')::uuid; org := (identity->>'organization_id')::uuid; station := (identity->>'station_id')::uuid;
 cached := admin_rpc.box_change_replay_core(target, key, request_digest);
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 IF raw IS NULL OR octet_length(raw) > 32768 OR change_ids IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 gap := farm.collection_box_configuration_gap(target);
 IF (gap->>'expected_revision')::bigint IS DISTINCT FROM expected THEN RAISE EXCEPTION 'HUAI_REASON:CONFIG_VERSION_CONFLICT'; END IF;
 SELECT coalesce(jsonb_agg(a), '[]') INTO wanted FROM jsonb_array_elements(gap->'add') a
  WHERE EXISTS (SELECT 1 FROM jsonb_array_elements_text(a->'change_ids') c WHERE c = ANY (change_ids::text[]));
 IF EXISTS (SELECT 1 FROM unnest(change_ids) given WHERE NOT EXISTS (
   SELECT 1 FROM jsonb_array_elements(wanted) w WHERE w->'change_ids' ? given::text)) THEN
  RAISE EXCEPTION 'HUAI_REASON:BOX_CHANGE_STALE'; END IF;
 SELECT v.canonical_payload::jsonb INTO previous FROM iot.sensor_configuration_versions v
  WHERE v.gateway_id = target AND v.revision = expected;
 proposed := raw::jsonb;

 -- 探头恰好 = 旧设置 - 全部已不在的 + 指定换过来的，内容一个字都不能变
 SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'), '[]') INTO remaining FROM jsonb_array_elements(previous->'devices') d
  WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(gap->'remove') r WHERE r->>'asset_id' = d->>'asset_id');
 IF (SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'), '[]') FROM jsonb_array_elements(proposed->'devices') d)
  IS DISTINCT FROM (SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'), '[]') FROM (
   SELECT d FROM jsonb_array_elements(remaining) d UNION ALL
   SELECT w->'target_device' FROM jsonb_array_elements(wanted) w) both_sides(d))
  -- 每一路的通信参数，只有上面一只探头都不剩时才能换
  OR jsonb_array_length(remaining) > 0 AND proposed->'buses' IS DISTINCT FROM previous->'buses'
  -- 内容没变：只有盒子没有接受最新一版时才许原样另存一版
  OR gap->>'sync_status' <> 'FAILED' AND wanted = '[]' AND proposed->'buses' = previous->'buses'
   AND jsonb_array_length(remaining) = jsonb_array_length(previous->'devices') THEN
  RAISE EXCEPTION 'HUAI_REASON:BOX_CHANGE_MISMATCH'; END IF;

 FOR item IN SELECT w FROM jsonb_array_elements(wanted) w LOOP
  -- 登记换盒时按当时那一路的通信参数认的通道；参数变了要先更正登记
  FOR channel IN SELECT c FROM jsonb_array_elements(item#>'{target_device,channels}') c LOOP
   IF NOT EXISTS (SELECT 1 FROM farm.sensor_channel_instances c WHERE c.organization_id = org AND c.gateway_id = target
     AND c.channel_id = channel->>'channel_id' AND c.binding_revision = (channel->>'binding_revision')::bigint
     AND c.semantic = farm.collection_channel_semantic(proposed, item->>'asset_id', channel->>'channel_id')) THEN
    RAISE EXCEPTION 'HUAI_REASON:COLLECTION_PLAN_TARGET_CHANGED'; END IF;
  END LOOP;
  -- 采集点和旧的 collection_plan_point_create 一样建，但在同一事务里
  point := (item#>>'{target_device,point_id}')::uuid;
  IF (EXISTS (SELECT 1 FROM farm.pond_measurement_points p WHERE p.point_id = point AND p.unit_id <> pond)
    OR EXISTS (SELECT 1 FROM farm.unit_point_bindings b WHERE b.point_id = point AND b.unit_id <> pond
     AND b.valid_from <= now() AND (b.valid_until IS NULL OR b.valid_until > now())))
   -- 盒子带着探头换过塘：点还记在原来的塘，读数已经按盒子现在的塘归属
   AND NOT EXISTS (SELECT 1 FROM farm.sensor_channel_instances c CROSS JOIN LATERAL (
     SELECT farm.resolve_collection_source(c.gateway_id, 1, c.config_revision, c.config_hash, c.technical_asset_id,
      c.channel_id, c.binding_revision, clock_timestamp(), c.metric_code) AS proof) r
     WHERE c.gateway_id = target AND c.point_id = point::text AND r.proof->>'resolution_state' = 'RESOLVED'
      AND r.proof->>'unit_id' = pond::text) THEN
   RAISE EXCEPTION 'HUAI_REASON:COLLECTION_POINT_CONFLICT'; END IF;
  INSERT INTO iot.measurement_points (point_id, station_id, name, created_by)
  SELECT point, station, '移接采集点 ' || left(point::text, 8), actor
  WHERE NOT EXISTS (SELECT 1 FROM iot.measurement_points p WHERE p.point_id = point) ON CONFLICT (point_id) DO NOTHING;
  -- 看得见才算：别的公司、别的基地的点在策略里看不见
  IF NOT EXISTS (SELECT 1 FROM iot.measurement_points p WHERE p.point_id = point) THEN
   RAISE EXCEPTION 'HUAI_REASON:COLLECTION_POINT_CONFLICT'; END IF;
  INSERT INTO farm.pond_measurement_points (point_id, organization_id, unit_id) VALUES (point, org, pond) ON CONFLICT DO NOTHING;
 END LOOP;
 RETURN admin_rpc.pond_declare_saved_configuration(target, pond, actor,
  admin_rpc.box_change_save_core(target, expected, raw, payload_digest, key, request_digest, trace));
END $function$;

-- 登记换盒之前试存一遍：走的就是真正保存的那一段，存完撤销，什么都不留下。
-- 指标不能用时返回是哪只探头的哪个指标；别的问题和保存时一样抛出。
CREATE OR REPLACE FUNCTION admin_rpc.box_change_preview(target uuid, expected bigint, raw text, payload_digest text, trace uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'iot'
AS $function$
DECLARE entry record; reason text; digest text := encode(public.digest('box-change-preview:' || trace::text, 'sha256'), 'hex');
BEGIN
 PERFORM admin_rpc.box_change_begin(target, 'probe.move', NULL, true);
 IF raw IS NULL OR octet_length(raw) > 32768 THEN RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 FOR entry IN SELECT d.value AS device, c.value AS channel, (SELECT (o->>'metric_code')::integer
    FROM jsonb_array_elements(d.value->'template'->'outputs') o WHERE o->>'channel_key' = c.value->>'channel_key') AS code
   FROM jsonb_array_elements(raw::jsonb->'devices') d CROSS JOIN LATERAL jsonb_array_elements(d.value->'channels') c LOOP
  BEGIN
   PERFORM iot.box_change_metric_core(target, jsonb_build_object('devices',
    jsonb_build_array(entry.device || jsonb_build_object('channels', jsonb_build_array(entry.channel)))));
  EXCEPTION WHEN raise_exception THEN
   reason := replace(SQLERRM, 'HUAI_REASON:', '');
   IF reason NOT IN ('CONFIG_METRIC_UNAVAILABLE', 'CONFIG_METRIC_UNIT_MISMATCH') THEN RAISE; END IF;
   RETURN jsonb_build_object('reason_code', reason, 'asset_id', entry.device->>'asset_id', 'metric_code', entry.code,
    'metric_name', (SELECT m.name FROM iot.metric_definitions m WHERE m.code = entry.code));
  END;
 END LOOP;
 BEGIN
  PERFORM admin_rpc.box_change_save_core(target, expected, raw, payload_digest, digest, digest, trace);
  RAISE EXCEPTION 'HUAI_PREVIEW:OK';
 EXCEPTION WHEN raise_exception THEN
  IF SQLERRM <> 'HUAI_PREVIEW:OK' THEN RAISE; END IF;
 END;
 RETURN '{}';
END $function$;

-- 换一台新盒子，动手之前试存：盒子还没装时当作已经装在这口塘。什么都不留下。
CREATE OR REPLACE FUNCTION admin_rpc.box_change_trial_context(target uuid, selected_unit uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc'
AS $function$
BEGIN
 PERFORM set_config('huai.box_change_trial', target::text || ':' || selected_unit::text, true);
 RETURN admin_rpc.box_change_context(target);
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.box_change_trial_preview(target uuid, selected_unit uuid, expected bigint, raw text,
  payload_digest text, trace uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc'
AS $function$
BEGIN
 PERFORM set_config('huai.box_change_trial', target::text || ':' || selected_unit::text, true);
 RETURN admin_rpc.box_change_preview(target, expected, raw, payload_digest, trace);
END $function$;

-- ── 7. 改地址写成以后存进设置 ───────────────────────────────────────────────────
-- 返回这只探头在设置里的设备号；已经存过的另带 revision（它拿到新地址的那一版）
CREATE OR REPLACE FUNCTION admin_rpc.sensor_address_apply_check(target uuid, request uuid, asset uuid, confirmed boolean)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'iot', 'farm'
AS $function$
DECLARE job iot.sensor_address_changes%ROWTYPE; place jsonb; desired bigint; config jsonb; device jsonb; since bigint; written_at timestamptz;
BEGIN
 SELECT * INTO job FROM iot.sensor_address_changes WHERE gateway_id = target AND request_id = request;
 IF NOT FOUND OR asset IS NULL OR NOT EXISTS (SELECT 1 FROM farm.physical_sensor_assets a WHERE a.physical_asset_id = asset
   AND a.organization_id = nullif(current_setting('farm.organization_id', true), '')::uuid) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 place := farm.collection_probe_place(asset);
 IF place->>'state' IS DISTINCT FROM 'PLACED' OR place->>'gateway_id' IS DISTINCT FROM target::text THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT (job.status = 'APPLIED' OR job.reconciled_address IS NOT DISTINCT FROM job.new_address) THEN
  RAISE EXCEPTION 'HUAI_REASON:ADDRESS_CHANGE_NOT_VERIFIED'; END IF;
 SELECT s.desired_revision, v.canonical_payload::jsonb INTO desired, config FROM iot.sensor_configuration_state s
  JOIN iot.sensor_configuration_versions v ON v.gateway_id = s.gateway_id AND v.revision = s.desired_revision
  WHERE s.gateway_id = target;
 SELECT d INTO device FROM jsonb_array_elements(config->'devices') d WHERE d->>'asset_id' = place->>'technical_asset_id';
 IF device IS NULL OR device->>'bus_id' IS DISTINCT FROM job.bus_id THEN RAISE EXCEPTION 'HUAI_REASON:ADDRESS_DEVICE_CHANGED'; END IF;
 IF (device->>'modbus_address')::integer = job.new_address THEN
  -- 存过了：找它从哪一版起就是新地址
  SELECT min(v.revision) INTO since FROM iot.sensor_configuration_versions v WHERE v.gateway_id = target
   AND v.revision > coalesce((SELECT max(o.revision) FROM iot.sensor_configuration_versions o WHERE o.gateway_id = target
    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(o.canonical_payload::jsonb->'devices') d
     WHERE d->>'asset_id' = device->>'asset_id' AND d->>'bus_id' = job.bus_id
      AND (d->>'modbus_address')::integer = job.new_address)), 0);
  IF since <= job.config_revision THEN RAISE EXCEPTION 'HUAI_REASON:ADDRESS_DEVICE_CHANGED'; END IF;
  RETURN jsonb_build_object('asset_id', device->>'asset_id', 'new_address', job.new_address, 'revision', since);
 END IF;
 IF (device->>'modbus_address')::integer <> job.old_address THEN RAISE EXCEPTION 'HUAI_REASON:ADDRESS_DEVICE_CHANGED'; END IF;
 IF EXISTS (SELECT 1 FROM jsonb_array_elements(config->'devices') d WHERE d->>'asset_id' <> device->>'asset_id'
   AND d->>'bus_id' = job.bus_id AND (d->>'modbus_address')::integer = job.new_address) THEN
  RAISE EXCEPTION 'HUAI_REASON:MODBUS_ADDRESS_CONFLICT'; END IF;
 -- 后来又有改址动过这两个地址（写成的，或写没写成说不准的），这条就不能再当真
 IF EXISTS (SELECT 1 FROM iot.sensor_address_changes later WHERE later.gateway_id = target AND later.bus_id = job.bus_id
   AND later.request_id <> job.request_id AND later.created_at >= job.created_at
   AND (later.old_address IN (job.old_address, job.new_address) OR later.new_address IN (job.old_address, job.new_address))
   AND (later.status IN ('APPLIED', 'SENT') OR later.reconciled_address = later.new_address
    OR later.status = 'UNCERTAIN' AND later.reconciled_at IS NULL)) THEN
  RAISE EXCEPTION 'HUAI_REASON:ADDRESS_CHANGE_SUPERSEDED'; END IF;
 IF job.config_revision <> desired THEN
  written_at := coalesce(job.completed_at, job.expires_at);
  IF confirmed IS NOT TRUE OR NOT EXISTS (SELECT 1 FROM iot.sensor_diagnostic_reads r WHERE r.gateway_id = target
    AND r.bus_id = job.bus_id AND r.address = job.new_address AND r.status = 'OK' AND r.created_at > written_at) THEN
   RAISE EXCEPTION 'HUAI_REASON:ADDRESS_CONFIRM_REQUIRED'; END IF;
 END IF;
 RETURN jsonb_build_object('asset_id', device->>'asset_id', 'new_address', job.new_address, 'revision', NULL);
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_address_apply_context(target uuid, selected_unit uuid, request uuid, asset uuid, confirmed boolean)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc'
AS $function$
BEGIN
 IF selected_unit IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN admin_rpc.box_change_begin(target, 'sensor.create', selected_unit, false)
  || jsonb_build_object('apply', admin_rpc.sensor_address_apply_check(target, request, asset, confirmed),
   'snapshot', admin_rpc.box_change_snapshot(target));
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_address_apply(target uuid, selected_unit uuid, request uuid, asset uuid, confirmed boolean,
  expected bigint, raw text, payload_digest text, key text, request_digest text, trace uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'admin_rpc', 'iot', 'iam'
AS $function$
DECLARE checked jsonb; previous jsonb; proposed jsonb; wanted jsonb; saved jsonb;
BEGIN
 IF selected_unit IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM admin_rpc.box_change_begin(target, 'sensor.create', selected_unit, true);
 checked := admin_rpc.sensor_address_apply_check(target, request, asset, confirmed);
 IF checked->>'revision' IS NOT NULL THEN RETURN jsonb_build_object('revision', checked->'revision'); END IF;
 SELECT v.canonical_payload::jsonb INTO previous FROM iot.sensor_configuration_state s
  JOIN iot.sensor_configuration_versions v ON v.gateway_id = s.gateway_id AND v.revision = s.desired_revision
  WHERE s.gateway_id = target AND s.desired_revision = expected;
 IF previous IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CONFIG_VERSION_CONFLICT'; END IF;
 IF raw IS NULL OR octet_length(raw) > 32768 THEN RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 proposed := raw::jsonb;
 SELECT jsonb_agg(CASE WHEN d->>'asset_id' = checked->>'asset_id' THEN d || jsonb_build_object('modbus_address', checked->'new_address',
   'channels', (SELECT jsonb_agg(c || jsonb_build_object('binding_revision', (c->>'binding_revision')::bigint + 1) ORDER BY o)
    FROM jsonb_array_elements(d->'channels') WITH ORDINALITY x(c, o))) ELSE d END ORDER BY n) INTO wanted
 FROM jsonb_array_elements(previous->'devices') WITH ORDINALITY y(d, n);
 IF proposed - 'revision' IS DISTINCT FROM (previous - 'revision') || jsonb_build_object('devices', wanted) THEN
  RAISE EXCEPTION 'HUAI_REASON:BOX_CHANGE_MISMATCH'; END IF;
 saved := admin_rpc.pond_declare_saved_configuration(target, selected_unit, iam.require_capability('sensor.create'),
  admin_rpc.box_change_save_core(target, expected, raw, payload_digest, key, request_digest, trace));
 RETURN jsonb_build_object('revision', saved->'revision');
END $function$;

DO $grants$
DECLARE signature text;
BEGIN
 FOREACH signature IN ARRAY ARRAY['pond_declare_saved_configuration(uuid,uuid,uuid,jsonb)', 'box_change_snapshot(uuid)',
  'box_change_context(uuid)', 'box_change_preview(uuid,bigint,text,text,uuid)',
  'box_change_trial_context(uuid,uuid)', 'box_change_trial_preview(uuid,uuid,bigint,text,text,uuid)',
  'box_change_save(uuid,uuid[],bigint,text,text,text,text,uuid)',
  'sensor_address_apply_check(uuid,uuid,uuid,boolean)', 'sensor_address_apply_context(uuid,uuid,uuid,uuid,boolean)',
  'sensor_address_apply(uuid,uuid,uuid,uuid,boolean,bigint,text,text,text,text,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.' || signature || ' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.' || signature || ' FROM PUBLIC';
 END LOOP;
END $grants$;
GRANT EXECUTE ON FUNCTION admin_rpc.box_change_context(uuid),
  admin_rpc.box_change_preview(uuid,bigint,text,text,uuid),
  admin_rpc.box_change_trial_context(uuid,uuid),
  admin_rpc.box_change_trial_preview(uuid,uuid,bigint,text,text,uuid),
  admin_rpc.box_change_save(uuid,uuid[],bigint,text,text,text,text,uuid),
  admin_rpc.sensor_address_apply_context(uuid,uuid,uuid,uuid,boolean),
  admin_rpc.sensor_address_apply(uuid,uuid,uuid,uuid,boolean,bigint,text,text,text,text,uuid) TO huahai_admin_login;

DO $post$
BEGIN
 IF (SELECT ok_before FROM _m143_contract) AND NOT farm._history_contract_ok() THEN
  RAISE EXCEPTION '143: history projection contract broken by this migration'; END IF;
END $post$;

COMMIT;
