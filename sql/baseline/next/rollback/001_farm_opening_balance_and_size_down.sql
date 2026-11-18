-- 回退 001：删除两列会丢失已记录的期初标记与规格，仅在确认无业务数据依赖时执行。
BEGIN;
ALTER TABLE farm.production_events DROP COLUMN IF EXISTS fish_per_jin, DROP COLUMN IF EXISTS opening_balance;
COMMIT;
