-- 回退 005：删除新预警的全部数据（预警、处理记录、发送记录、提醒项、默认值）。旧预警表不受影响。
BEGIN;
DROP FUNCTION IF EXISTS farm.alert_subscription_remaining(uuid[], text, text);
DROP FUNCTION IF EXISTS farm.alert_company_managers();
DROP FUNCTION IF EXISTS farm.alert_seed_defaults(uuid);
DROP TABLE IF EXISTS farm.alert_test_sends;
DROP TABLE IF EXISTS farm.alert_deliveries;
DROP TABLE IF EXISTS farm.alert_logs;
DROP TABLE IF EXISTS farm.alerts;  -- 含 critical_since 与报告失效触发器
DROP FUNCTION IF EXISTS farm.invalidate_quality_alerts();
DROP TABLE IF EXISTS farm.alert_evaluation_state;  -- 含 crit_since / noncrit_since
DROP TABLE IF EXISTS farm.alert_channel_bindings;
DROP TABLE IF EXISTS farm.alert_recipients;
DROP TABLE IF EXISTS farm.alert_items;
DROP TABLE IF EXISTS farm.alert_defaults;
COMMIT;
