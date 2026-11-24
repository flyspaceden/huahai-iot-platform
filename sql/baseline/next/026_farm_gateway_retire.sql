-- 盒子拆回 / 报废（2026-11-24，设计 docs/superpowers/specs/2026-11-24-box-retire-design.md）：
-- 1) 采集变更新增 RETIRE（payload.disposition = DETACHED 拆回 | SCRAPPED 报废）；“离开塘”由 Python 时间线写部署期表达，
--    已登记的归属函数（collection_pond_assignment / resolve_collection_source）原样不动。
-- 2) 已登记的 farm._history_collection_dirty() 会跳过 RETIRE，另建一个只管 RETIRE 的历史脏区触发器（新对象，不改登记对象）。
-- 3) 报废时把网关认证改为 QUARANTINED：拆成两个定义者函数，不新增任何表授权——
--    iot.quarantine_scrapped_gateway：属主 huahai_admin_rpc_owner（已有 iot.gateways.auth_status 列 UPDATE、在 service_gateways_access 策略内），
--      只做 ACTIVE → QUARANTINED，只授予 farm 侧函数的属主；
--    farm.collection_scrap_gateway：属主 huahai_farm_iot_read_owner（已能经 collection_internal_read 读 farm.collection_changes），
--      核对“本公司、本事务刚写入、该盒子的 RETIRE/SCRAPPED 变更”后才调用前者，只授予 huahai_farm_runtime。
--    两个属主都必须是 NOLOGIN 且没有成员（否则能绕过 farm 侧核对直接隔离任意盒子），迁移内核对，不满足即中止。
-- 不改表结构、不回填数据；不修改 farm.history_projection_contract 登记的任何对象；迁移前为 t 时迁移后必须仍为 t（生产部署检查要求 t）。
-- 可重复执行。回退：sql/baseline/next/rollback/026_farm_gateway_retire_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

-- 迁移前后的契约状态：迁移不得把 t 变成 f（本机测试库契约表为空时两边都是 f，只出 NOTICE）。
CREATE TEMP TABLE _m026_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

DO $pre$
BEGIN
  IF NOT (SELECT ok_before FROM _m026_contract) THEN
    RAISE NOTICE '026: history projection contract is not intact before this migration (expected t on production)';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname IN ('huahai_admin_rpc_owner', 'huahai_farm_iot_read_owner')
             AND (r.rolcanlogin OR r.rolsuper OR EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.roleid = r.oid)))
     OR (SELECT count(*) FROM pg_roles WHERE rolname IN ('huahai_admin_rpc_owner', 'huahai_farm_iot_read_owner')) <> 2 THEN
    RAISE EXCEPTION '026: function owners must exist, be NOLOGIN, non-superuser and have no members';
  END IF;
END $pre$;

-- 1. 变更类型加 RETIRE（只放宽，既有行都满足）
ALTER TABLE farm.collection_changes DROP CONSTRAINT IF EXISTS collection_changes_change_kind_check;
ALTER TABLE farm.collection_changes ADD CONSTRAINT collection_changes_change_kind_check CHECK (change_kind = ANY (ARRAY[
  'DEPLOY'::text, 'REGISTER'::text, 'TRANSFER'::text, 'CONTROL_PAUSE'::text, 'CONTROL_RECONFIRM'::text, 'RETIRE'::text])) NOT VALID;
ALTER TABLE farm.collection_changes VALIDATE CONSTRAINT collection_changes_change_kind_check;

-- 2. RETIRE 的历史脏区：从“最早可能变动的时刻”到末端整段重算该盒子。
--    最早时刻 = 拆回时间，或（只有登记计划的盒子）本次封口部署期的起点。
CREATE OR REPLACE FUNCTION farm._history_collection_retire_dirty()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'farm'
AS $function$
DECLARE selected_gateway uuid; edge timestamptz;
BEGIN
  IF NEW.change_kind <> 'RETIRE' THEN RETURN NEW; END IF;
  selected_gateway := (NEW.payload->>'gateway_id')::uuid;
  SELECT least(NEW.occurred_at, min((v->>'valid_from')::timestamptz)) INTO edge
  FROM jsonb_array_elements(coalesce(NEW.after_value->'deployments', '[]'::jsonb)) v
  WHERE v->>'gateway_id' = selected_gateway::text AND v->>'basis_change_id' = NEW.change_id::text;
  edge := coalesce(edge, NEW.occurred_at);
  PERFORM farm._history_dirty_range(NEW.organization_id, selected_gateway,
    greatest(0::numeric, floor(extract(epoch FROM edge) * 1000))::bigint, 4102444800001, 'COLLECTION_' || NEW.operation);
  RETURN NEW;
END $function$;
ALTER FUNCTION farm._history_collection_retire_dirty() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_collection_retire_dirty() FROM PUBLIC;
DROP TRIGGER IF EXISTS history_collection_retire_dirty ON farm.collection_changes;
CREATE TRIGGER history_collection_retire_dirty AFTER INSERT ON farm.collection_changes
  FOR EACH ROW WHEN (NEW.change_kind = 'RETIRE') EXECUTE FUNCTION farm._history_collection_retire_dirty();

-- 3a. iot 侧：只把“这台、当前 ACTIVE”的盒子改为 QUARANTINED。改了返回 true，没改（不是 ACTIVE）返回 false。
CREATE OR REPLACE FUNCTION iot.quarantine_scrapped_gateway(target uuid, change uuid)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $function$
DECLARE changed integer;
BEGIN
  IF target IS NULL OR change IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  IF EXISTS (SELECT 1 FROM iot.sensors s WHERE s.gateway_id = target AND s.status = 'ACTIVE') THEN
    RAISE EXCEPTION 'HUAI_REASON:GATEWAY_ACTIVE_SENSORS_PRESENT';
  END IF;
  UPDATE iot.gateways SET auth_status = 'QUARANTINED' WHERE gateway_id = target AND auth_status = 'ACTIVE';
  GET DIAGNOSTICS changed = ROW_COUNT;
  RETURN changed = 1;
END $function$;
ALTER FUNCTION iot.quarantine_scrapped_gateway(uuid, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iot.quarantine_scrapped_gateway(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.quarantine_scrapped_gateway(uuid, uuid) TO huahai_farm_iot_read_owner;

-- 3b. farm 侧：只认本公司、本事务刚写入的该盒子 RETIRE/SCRAPPED 变更（防止拿旧变更编号重复隔离已被平台恢复的盒子）。
--     xmin 与本事务编号（取低 32 位）比较；变更须由同一事务直接写入（不在子事务里），否则拒绝。
CREATE OR REPLACE FUNCTION farm.collection_scrap_gateway(target uuid, change uuid)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $function$
DECLARE company uuid := farm.company(); current_xid text; proven boolean;
BEGIN
  IF company IS NULL OR target IS NULL OR change IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  current_xid := (pg_current_xact_id_if_assigned()::text::numeric % 4294967296)::text;
  SELECT true INTO proven
  FROM farm.collection_changes c
  WHERE c.change_id = change AND c.organization_id = company AND c.change_kind = 'RETIRE' AND c.operation = 'CREATE'
    AND c.payload->>'disposition' = 'SCRAPPED' AND c.payload->>'gateway_id' = target::text
    AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'GATEWAY', 'id', target::text))
    AND c.xmin::text = current_xid
    AND EXISTS (SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
                WHERE g.gateway_id = target AND s.organization_id = company);
  IF proven IS NOT TRUE THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  RETURN iot.quarantine_scrapped_gateway(target, change);
END $function$;
ALTER FUNCTION farm.collection_scrap_gateway(uuid, uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_scrap_gateway(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_scrap_gateway(uuid, uuid) TO huahai_farm_runtime;

DO $post$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.history_projection_contract WHERE signature IN (
       'farm.collection_scrap_gateway(uuid,uuid)', 'iot.quarantine_scrapped_gateway(uuid,uuid)',
       'farm._history_collection_retire_dirty()', 'trigger:farm.collection_changes.history_collection_retire_dirty')) THEN
    RAISE EXCEPTION '026: new objects must not be registered in history_projection_contract';
  END IF;
  IF (SELECT ok_before FROM _m026_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '026: history projection contract broken by this migration';
  END IF;
END $post$;

COMMIT;
