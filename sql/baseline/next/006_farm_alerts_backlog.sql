-- 预警遗留项（2026-11-20 清零）：只新增函数 / 触发器 / 列，不改已有数据。可重复执行。
-- 必须在 005 之后执行；新代码启动时核对本迁移（缺失即启动失败，与 005 相同的失败即关闭做法）。
-- 回退：sql/baseline/next/rollback/006_farm_alerts_backlog_down.sql
BEGIN;

-- 1) 测试短信计入公司每日短信上限（M4）。
-- “发送测试提醒”记录行级隔离只许本人读（farm.alert_test_sends.company_boundary），规划器 / 别人的测试看不到，
-- 所以用定义者权限只返回本公司当天的测试短信条数（不返回人、号码或结果明细）。
-- 口径与预警短信一致：除“跳过 / 未配置”以外都算（发送中、已发、失败）。
CREATE OR REPLACE FUNCTION farm.alert_test_sms_used(day_start timestamptz, day_end timestamptz)
RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT count(*)::integer FROM farm.alert_test_sends t
  CROSS JOIN LATERAL jsonb_array_elements(t.results) AS r(item)
  WHERE farm.company() IS NOT NULL AND t.organization_id = farm.company()
    AND t.created_at >= day_start AND t.created_at < day_end
    AND r.item ->> 'channel' = 'SMS' AND r.item ->> 'status' IN ('SENDING', 'SENT', 'FAILED')
$$;
ALTER FUNCTION farm.alert_test_sms_used(timestamptz, timestamptz) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.alert_test_sms_used(timestamptz, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_test_sms_used(timestamptz, timestamptz) TO huahai_farm_runtime;

COMMIT;
