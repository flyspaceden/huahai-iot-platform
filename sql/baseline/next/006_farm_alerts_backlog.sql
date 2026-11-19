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

-- 2) 预警处理记录只增不改的数据库层保护（此前只靠授权：runtime 只有 INSERT 与 planned_at 列的 UPDATE）。
-- 与其他历史表（farm.reject_history_mutation）同样连属主也拦住；唯一允许的改动是通知规划器把 planned_at 从空标成时间。
-- 维护清理沿用既有做法：session_replication_role=replica 时触发器不生效（见 scripts/ops/cleanup_test_data.py）。
CREATE OR REPLACE FUNCTION farm.alert_logs_append_only() RETURNS trigger
LANGUAGE plpgsql SET search_path TO 'pg_catalog' AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'HUAI_REASON:ALERT_LOG_IMMUTABLE' USING ERRCODE = '42501';
  END IF;
  IF (NEW.log_id, NEW.organization_id, NEW.alert_id, NEW.at, NEW.kind, NEW.actor_id, NEW.measures, NEW.note,
      NEW.photo_ids, NEW.payload)
     IS DISTINCT FROM
     (OLD.log_id, OLD.organization_id, OLD.alert_id, OLD.at, OLD.kind, OLD.actor_id, OLD.measures, OLD.note,
      OLD.photo_ids, OLD.payload)
     OR (OLD.planned_at IS NOT NULL AND NEW.planned_at IS DISTINCT FROM OLD.planned_at)
     OR NEW.planned_at IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:ALERT_LOG_IMMUTABLE' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
ALTER FUNCTION farm.alert_logs_append_only() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.alert_logs_append_only() FROM PUBLIC;
DROP TRIGGER IF EXISTS alert_logs_append_only ON farm.alert_logs;
CREATE TRIGGER alert_logs_append_only BEFORE DELETE OR UPDATE ON farm.alert_logs
    FOR EACH ROW EXECUTE FUNCTION farm.alert_logs_append_only();

COMMIT;
