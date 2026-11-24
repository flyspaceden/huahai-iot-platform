-- 026 回退：删报废隔离的两个函数、RETIRE 历史脏区触发器与函数，变更类型约束恢复原 5 种。
-- 先把 API 与全部 farm worker 切回不依赖 026 的 release（新代码启动核对要求 farm.collection_scrap_gateway）。
-- 库里已有 RETIRE 变更时拒绝回退：那些盒子的部署期是按 RETIRE 生成的，删掉类型会让记录无法解释，需要先由人评估。
-- 已被报废隔离的网关认证（QUARANTINED）不会自动恢复，要恢复走平台现有“激活网关”变更申请。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.collection_changes WHERE change_kind = 'RETIRE') THEN
    RAISE EXCEPTION '026 rollback blocked: farm.collection_changes already has RETIRE rows, review them first';
  END IF;
END $guard$;

DROP FUNCTION IF EXISTS farm.collection_scrap_gateway(uuid, uuid);
DROP FUNCTION IF EXISTS iot.quarantine_scrapped_gateway(uuid, uuid);
DROP TRIGGER IF EXISTS history_collection_retire_dirty ON farm.collection_changes;
DROP FUNCTION IF EXISTS farm._history_collection_retire_dirty();

ALTER TABLE farm.collection_changes DROP CONSTRAINT IF EXISTS collection_changes_change_kind_check;
ALTER TABLE farm.collection_changes ADD CONSTRAINT collection_changes_change_kind_check CHECK (change_kind = ANY (ARRAY[
  'DEPLOY'::text, 'REGISTER'::text, 'TRANSFER'::text, 'CONTROL_PAUSE'::text, 'CONTROL_RECONFIRM'::text]));

COMMIT;
