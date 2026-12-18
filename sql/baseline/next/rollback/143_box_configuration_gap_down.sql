-- 回退 143：已有函数换回原文，删差额、换盒保存、改地址存设置这几套函数和它们的策略、后台码 sensor:move。
-- 先把农事接口和后台切回不依赖 143 的版本（新代码启动时核对 farm.collection_box_configuration_gap）。
-- 已经存下的盒子设置、登记计划、采集点都留着，读数归属不受影响；“探头换盒”的人退回原样（只能登记，存设置要网关维护权限）。
-- 可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE TEMP TABLE _m143_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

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
 i integer; body text;
BEGIN
 FOR i IN 1..array_length(edits, 1) LOOP
  body := pg_get_functiondef(edits[i][1]::regprocedure);
  IF position(edits[i][3] IN body) = 0 THEN CONTINUE; END IF;
  IF (length(body) - length(replace(body, edits[i][3], ''))) <> length(edits[i][3]) THEN
   RAISE EXCEPTION '143 回退中止：% 的内容和预期不一致', edits[i][1]; END IF;
  EXECUTE replace(body, edits[i][3], edits[i][2]);
 END LOOP;
END $patch$;

DO $policies$
DECLARE name text;
BEGIN
 FOREACH name IN ARRAY ARRAY['sensor_configuration_channel_identity', 'sensor_configuration_state',
  'sensor_configuration_versions', 'sensor_configuration_writes'] LOOP
  EXECUTE format('DROP POLICY IF EXISTS box_change_row ON iot.%I', name);
 END LOOP;
END $policies$;
DROP POLICY IF EXISTS box_change_gateway ON iot.gateways;
DROP POLICY IF EXISTS box_change_baseline ON iot.sensor_app_gateway_baselines;
DROP POLICY IF EXISTS box_change_station ON iot.stations;
DROP POLICY IF EXISTS box_change_point ON iot.measurement_points;

DROP FUNCTION IF EXISTS admin_rpc.sensor_address_apply(uuid,uuid,uuid,uuid,boolean,bigint,text,text,text,text,uuid);
DROP FUNCTION IF EXISTS admin_rpc.sensor_address_apply_context(uuid,uuid,uuid,uuid,boolean);
DROP FUNCTION IF EXISTS admin_rpc.sensor_address_apply_check(uuid,uuid,uuid,boolean);
DROP FUNCTION IF EXISTS admin_rpc.box_change_save(uuid,uuid[],bigint,text,text,text,text,uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_trial_preview(uuid,uuid,bigint,text,text,uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_trial_context(uuid,uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_preview(uuid,bigint,text,text,uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_context(uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_snapshot(uuid);
DROP FUNCTION IF EXISTS admin_rpc.pond_declare_saved_configuration(uuid,uuid,uuid,jsonb);
DROP FUNCTION IF EXISTS admin_rpc.box_change_save_core(uuid,bigint,text,text,text,text,uuid);
DROP FUNCTION IF EXISTS farm.box_change_lineage_core(uuid,bigint);
DROP FUNCTION IF EXISTS iot.box_change_metric_core(uuid,jsonb);
DROP FUNCTION IF EXISTS admin_rpc.box_change_replay_core(uuid,text,text);
DROP FUNCTION IF EXISTS admin_rpc.box_change_station(uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_allowed(uuid,boolean);
DROP FUNCTION IF EXISTS admin_rpc.box_change_begin(uuid,text,uuid,boolean);
DROP FUNCTION IF EXISTS admin_rpc.box_change_identity(uuid,uuid);
DROP FUNCTION IF EXISTS farm.box_change_trial_identity(uuid,uuid);
DROP FUNCTION IF EXISTS admin_rpc.box_change_pond(uuid,text);
DROP FUNCTION IF EXISTS farm.collection_box_configuration_gap(uuid);
DROP FUNCTION IF EXISTS farm.collection_probe_place(uuid);
REVOKE EXECUTE ON FUNCTION iot.gateway_bus_ids(uuid) FROM huahai_farm_iot_read_owner;

UPDATE farm.permission_items SET label = '加探头与接入新传感器', backend_implied = ARRAY['sensor:read'] WHERE item_key = 'add_probe';
UPDATE farm.permission_items SET backend_codes = '{}', backend_implied = '{}' WHERE item_key = 'probe_move';
-- sensor:move 总是和 collection.transfer 一起开关，重新执行 143 会按它再补
DO $overrides$
DECLARE company uuid; original text := current_setting('farm.organization_id', true);
BEGIN
  FOR company IN SELECT organization_id FROM iot.organizations LOOP
    PERFORM set_config('farm.organization_id', company::text, true);
    DELETE FROM farm.member_permission_overrides WHERE organization_id = company AND permission_code = 'sensor:move';
  END LOOP;
  PERFORM set_config('farm.organization_id', coalesce(original, ''), true);
END $overrides$;
-- 后台账号的单独授权也一样；留着的话，以后保存这个账号的权限会被拒
UPDATE iam.function_permission_sets SET version = version + 1, updated_at = now(),
  grants = (SELECT coalesce(jsonb_agg(g ORDER BY n), '[]') FROM jsonb_array_elements(grants) WITH ORDINALITY e(g, n)
   WHERE g->>'permission_code' <> 'sensor:move')
WHERE grants @> '[{"permission_code": "sensor:move"}]';
DELETE FROM iam.role_permissions WHERE permission_id IN (SELECT permission_id FROM iam.permissions WHERE permission_code = 'sensor:move');
DELETE FROM iam.function_permission_catalog WHERE permission_code = 'sensor:move';
DELETE FROM iam.permissions WHERE permission_code = 'sensor:move';

DO $post$
BEGIN
 IF (SELECT ok_before FROM _m143_contract) AND NOT farm._history_contract_ok() THEN
  RAISE EXCEPTION '143 rollback: history projection contract broken'; END IF;
END $post$;

COMMIT;
