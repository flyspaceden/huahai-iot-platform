-- 回退 111_billing_import_kb_history：什么都不删。
--   billing.usage_records 只追加（110 的 immutable_history 触发器拒绝更新和删除），导入的历史行保留，
--   它们带 imported = true、caller_code = 'migration-111'，汇总和明细里可以按这两列区分。
--   111 没有建任何对象，所以没有别的要撤。要整个撤掉收费区请执行 110 的回退（有用量时它会拒绝）。
-- 可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  RAISE NOTICE '111 回退：导入的行保留，标记为 imported（caller_code = migration-111）；用量只追加，本脚本不删除任何数据';
END $$;

COMMIT;
