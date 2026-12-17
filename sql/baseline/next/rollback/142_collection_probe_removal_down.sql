-- 142 回退：删探头计划函数、REMOVE 历史脏区触发器与函数，变更类型约束恢复到 026 的 6 种。
-- 先把 API 与全部 farm worker 切回不依赖 142 的 release（新代码启动核对要求 farm.collection_probe_plan_span）。
-- 库里已有 REMOVE 变更时拒绝回退，只退代码：那些探头的安装时间段是按 REMOVE 结束的，删掉类型会让记录无法解释。
-- 退代码期间不要更正或撤销探头以前的登记、换盒：旧代码不认 REMOVE，重算后探头会“回到”盒子上。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.collection_changes WHERE change_kind = 'REMOVE') THEN
    RAISE EXCEPTION '142 rollback blocked: farm.collection_changes already has REMOVE rows, roll back code only';
  END IF;
END $guard$;

DROP FUNCTION IF EXISTS farm.collection_probe_plan_span(uuid);
DROP TRIGGER IF EXISTS history_collection_remove_dirty ON farm.collection_changes;
DROP FUNCTION IF EXISTS farm._history_collection_remove_dirty();

ALTER TABLE farm.collection_changes DROP CONSTRAINT IF EXISTS collection_changes_change_kind_check;
ALTER TABLE farm.collection_changes ADD CONSTRAINT collection_changes_change_kind_check CHECK (change_kind = ANY (ARRAY[
  'DEPLOY'::text, 'REGISTER'::text, 'TRANSFER'::text, 'CONTROL_PAUSE'::text, 'CONTROL_RECONFIRM'::text, 'RETIRE'::text]));

COMMIT;
