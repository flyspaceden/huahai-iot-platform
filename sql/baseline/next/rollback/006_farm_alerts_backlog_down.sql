-- 回退 006：删除新增的函数 / 触发器 / 列（不动预警数据）。回退前先把 API 与 worker 切回不依赖 006 的 release。
BEGIN;
DROP TRIGGER IF EXISTS alert_logs_append_only ON farm.alert_logs;
DROP FUNCTION IF EXISTS farm.alert_logs_append_only();
DROP FUNCTION IF EXISTS farm.alert_test_sms_used(timestamptz, timestamptz);
COMMIT;
