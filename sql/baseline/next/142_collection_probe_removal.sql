-- 取下探头（2026-12-16，设计 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 8.4，做法同 026）：
-- 1) 采集变更新增 REMOVE（payload.reason_code = BROKEN 坏了 | UNUSED 不用了）；安装时间段由 Python 时间线在取下时刻结束。
--    已登记的归属函数（collection_pond_assignment / resolve_collection_source 等）原样不动，也不加授权。
-- 2) 已登记的 farm._history_collection_dirty() 会跳过 REMOVE，另建一个只管 REMOVE 的历史脏区触发器。
-- 3) farm.collection_probe_plan_span(uuid)：只有登记计划、没有安装时间段的探头，取下时要把计划那段写成封口时间段；
--    农事运行角色读不到 farm.sensor_config_pond_targets，由这个只读函数给出最早的计划时间和全部通道实例。
-- 不改表结构、不回填数据；不修改 farm.history_projection_contract 登记的任何对象；迁移前为 t 时迁移后必须仍为 t。
-- 可重复执行。回退：sql/baseline/next/rollback/142_collection_probe_removal_down.sql（已有 REMOVE 行时拒绝，只退代码）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE TEMP TABLE _m142_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

DO $pre$
BEGIN
  IF NOT (SELECT ok_before FROM _m142_contract) THEN
    RAISE NOTICE '142: history projection contract is not intact before this migration (expected t on production)';
  END IF;
END $pre$;

-- 1. 变更类型加 REMOVE（只放宽，既有行都满足）
ALTER TABLE farm.collection_changes DROP CONSTRAINT IF EXISTS collection_changes_change_kind_check;
ALTER TABLE farm.collection_changes ADD CONSTRAINT collection_changes_change_kind_check CHECK (change_kind = ANY (ARRAY[
  'DEPLOY'::text, 'REGISTER'::text, 'TRANSFER'::text, 'CONTROL_PAUSE'::text, 'CONTROL_RECONFIRM'::text, 'RETIRE'::text,
  'REMOVE'::text])) NOT VALID;
ALTER TABLE farm.collection_changes VALIDATE CONSTRAINT collection_changes_change_kind_check;

-- 2. REMOVE 的历史脏区：从“最早可能变动的时刻”到末端整段重算该盒子。
--    最早时刻 = 取下时间，或（只有登记计划的探头）本次封口时间段的起点。
CREATE OR REPLACE FUNCTION farm._history_collection_remove_dirty()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'farm'
AS $function$
DECLARE edge timestamptz;
BEGIN
  IF NEW.change_kind <> 'REMOVE' THEN RETURN NEW; END IF;
  SELECT least(NEW.occurred_at, min((v->>'valid_from')::timestamptz)) INTO edge
  FROM jsonb_array_elements(coalesce(NEW.after_value->'installations', '[]'::jsonb)) v
  WHERE v->>'basis_change_id' = NEW.change_id::text;
  PERFORM farm._history_dirty_range(NEW.organization_id, (NEW.payload->>'gateway_id')::uuid,
    greatest(0::numeric, floor(extract(epoch FROM edge) * 1000))::bigint, 4102444800001, 'COLLECTION_' || NEW.operation);
  RETURN NEW;
END $function$;
ALTER FUNCTION farm._history_collection_remove_dirty() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_collection_remove_dirty() FROM PUBLIC;
DROP TRIGGER IF EXISTS history_collection_remove_dirty ON farm.collection_changes;
CREATE TRIGGER history_collection_remove_dirty AFTER INSERT ON farm.collection_changes
  FOR EACH ROW WHEN (NEW.change_kind = 'REMOVE') EXECUTE FUNCTION farm._history_collection_remove_dirty();

-- 3. 探头的登记计划：最早时间 + 各版设置里的全部通道实例。
--    标定过的探头绑定版本会变，盒子离线补传的旧版读数也要认，所以不能只取最后一版。
CREATE OR REPLACE FUNCTION farm.collection_probe_plan_span(asset uuid)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $function$
  SELECT jsonb_build_object('gateway_id', p.gateway_id, 'technical_asset_id', p.technical_asset_id,
    'valid_from', min(p.recorded_at),
    'channel_instance_ids', jsonb_agg(DISTINCT i.id))
  FROM farm.sensor_config_pond_targets p
  CROSS JOIN LATERAL jsonb_array_elements_text(p.channel_instance_ids) i(id)
  WHERE p.physical_asset_id = asset
    AND farm.company() IS NOT NULL
    AND p.organization_id = farm.company()
  GROUP BY p.gateway_id, p.technical_asset_id
$function$;
ALTER FUNCTION farm.collection_probe_plan_span(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_probe_plan_span(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_probe_plan_span(uuid) TO huahai_farm_runtime;

DO $post$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.history_projection_contract WHERE signature IN (
       'farm.collection_probe_plan_span(uuid)', 'farm._history_collection_remove_dirty()',
       'trigger:farm.collection_changes.history_collection_remove_dirty')) THEN
    RAISE EXCEPTION '142: new objects must not be registered in history_projection_contract';
  END IF;
  IF (SELECT ok_before FROM _m142_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '142: history projection contract broken by this migration';
  END IF;
END $post$;

COMMIT;
