-- 回退 100_field_weather_alerts：farm.insurer_alert_enqueue 还原为 076 的原文（只收塘口水质预警），
-- farm.runtime_task_scopes 还原为 095 的原文（evaluate 不再挑只有地块 / 只有气象站的公司），属主与授权不变；
-- 删唯一索引 alerts_one_active_weather，删约束 alerts_weather_check / alerts_hazard_kind_check / alerts_hazard_check
-- 和列 farm.alerts.hazard，alerts_kind_check 同名还原为 kind IN ('WATER','DEVICE')。
-- 拒绝执行的情形：
--   · 还有天气预警（farm.alerts.kind='WEATHER'）或它们的保险发送记录：先回代码（评价进程不再产生天气预警），
--     再把这些预警关闭并清理（发送记录引用预警，先删发送记录再删预警），然后执行本脚本；
--   · 执行角色不能改属主为 huahai_owner 的函数和表（既不是超级用户、也不是 huahai_owner 的成员）。
-- 回退顺序：先回代码，再执行本脚本；须先于 099 / 095 / 076 的回退。
-- 不涉及历史投影函数指纹契约。可重复执行（100 未执行时把两个函数重写为同一原文，其余为空操作）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫：两个函数和 farm.alerts 的属主是 huahai_owner
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user), false)
     AND NOT pg_catalog.pg_has_role(current_user, 'huahai_owner', 'MEMBER') THEN
    RAISE EXCEPTION '100 回退被拒绝：当前角色 % 不能改属主为 huahai_owner 的对象；请用超级用户或 huahai_owner 执行',
      current_user USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：还有天气预警或它们的保险发送记录时拒绝（还原后的约束容不下它们）
DO $$
DECLARE
  alerts_left bigint;
  deliveries_left bigint;
BEGIN
  SELECT count(*) INTO alerts_left FROM farm.alerts a WHERE a.kind = 'WEATHER';
  SELECT count(*) INTO deliveries_left FROM farm.insurer_alert_deliveries d
  JOIN farm.alerts a ON a.organization_id = d.organization_id AND a.alert_id = d.alert_id
  WHERE a.kind = 'WEATHER';
  IF alerts_left > 0 OR deliveries_left > 0 THEN
    RAISE EXCEPTION '100 回退被拒绝：还有 % 条天气预警、% 条天气预警的保险发送记录；先回代码，关闭并清理这些记录后再回退',
      alerts_left, deliveries_left USING ERRCODE = '55000';
  END IF;
END $$;

-- 以下两段逐字取自 076_insurer_alert_push.sql 与 095_ai_report_worker.sql
CREATE OR REPLACE FUNCTION farm.insurer_alert_enqueue(p_alert uuid, p_purpose text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  a farm.alerts%ROWTYPE;
  n integer;
BEGIN
  IF p_purpose IS NULL OR p_purpose NOT IN ('OPEN', 'ESCALATE', 'RECOVER') OR farm.company() IS NULL THEN
    RETURN 0;
  END IF;
  SELECT * INTO a FROM farm.alerts x
  WHERE x.alert_id = p_alert AND x.organization_id = farm.company() AND x.kind = 'WATER' AND x.unit_id IS NOT NULL;
  IF NOT FOUND THEN RETURN 0; END IF;

  WITH people AS (
    SELECT DISTINCT m.insurer_id, m.user_id
    FROM farm.insurer_members m
    WHERE p_purpose IN ('OPEN', 'ESCALATE') AND m.status = 'ACTIVE'
      AND farm.insurer_alert_block_reason(m.insurer_id, m.user_id, a.unit_id) IS NULL
    UNION
    SELECT DISTINCT d.insurer_id, d.user_id
    FROM farm.insurer_alert_deliveries d
    WHERE p_purpose = 'RECOVER' AND d.alert_id = a.alert_id AND d.organization_id = a.organization_id
      AND d.purpose = 'OPEN' AND d.status = 'SENT'
  ), ins AS (
    INSERT INTO farm.insurer_alert_deliveries (alert_id, organization_id, unit_id, insurer_id, user_id, channel, purpose)
    SELECT a.alert_id, a.organization_id, a.unit_id, p.insurer_id, p.user_id, ch.channel, p_purpose
    FROM people p CROSS JOIN (VALUES ('MINIAPP'), ('WECHAT_OA')) AS ch(channel)
    ON CONFLICT (alert_id, user_id, channel, purpose) DO NOTHING
    RETURNING 1)
  SELECT count(*)::integer INTO n FROM ins;
  RETURN n;
END
$$;
ALTER FUNCTION farm.insurer_alert_enqueue(uuid, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_enqueue(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_enqueue(uuid, text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine',
  'ai-reports')
  OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 32
  OR (p_after_company IS NULL AND p_after_station IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 RETURN QUERY
 SELECT o.organization_id,w.station_id FROM iot.organizations o
 LEFT JOIN farm.alert_weather_sources w ON p_task='weather' AND w.organization_id=o.organization_id
  AND w.provider='TENCENT_LOCATION'
 WHERE o.status='ACTIVE'
 AND (EXISTS(SELECT 1 FROM farm.site_settings s WHERE s.organization_id=o.organization_id
             AND s.farm_enabled_at IS NOT NULL)
      OR EXISTS(SELECT 1 FROM farm.quality_report_jobs j WHERE j.organization_id=o.organization_id)
      OR EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id))
 AND (p_after_company IS NULL OR (o.organization_id,coalesce(w.station_id,'00000000-0000-0000-0000-000000000000'::uuid))
       >(p_after_company,coalesce(p_after_station,'00000000-0000-0000-0000-000000000000'::uuid)))
 AND CASE p_task
  WHEN 'weather' THEN w.station_id IS NOT NULL AND EXISTS(
   SELECT 1 FROM iot.stations s WHERE s.station_id=w.station_id AND s.organization_id=o.organization_id
     AND s.status='ACTIVE')
  WHEN 'quality-reports' THEN EXISTS(SELECT 1 FROM farm.quality_report_jobs j
    JOIN farm.quality_reports r USING(organization_id,report_id) WHERE j.organization_id=o.organization_id
    AND j.target_generation=r.expected_generation AND
     (j.status='PENDING' OR j.status IN('RUNNING','FAILED') AND j.lease_until<=clock_timestamp())
    AND NOT(r.report_type='BATCH' AND r.latest_version IS NULL AND EXISTS(
      SELECT 1 FROM iot.production_batches b WHERE b.batch_id=r.batch_id AND b.status='ACTIVE')))
  WHEN 'lab-documents' THEN EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id
    AND (j.status='PENDING' OR j.status='RUNNING' AND j.lease_until<=clock_timestamp())
    AND (j.preflight_retry_at IS NULL OR j.preflight_retry_at<=clock_timestamp()))
  WHEN 'notifications' THEN
    EXISTS(SELECT 1 FROM farm.alert_logs l WHERE l.organization_id=o.organization_id AND l.planned_at IS NULL)
    OR EXISTS(SELECT 1 FROM farm.alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='SENDING' OR (d.status='PENDING'
           AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=clock_timestamp()))))
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id
      AND a.condition='ACTIVE' AND a.severity='CRITICAL' AND a.handling='NONE'
      AND ((a.remind_count<3 AND coalesce(a.last_remind_at,a.opened_at)<=clock_timestamp()-interval '30 minutes')
        OR (a.notified_manager_at IS NULL
            AND coalesce(a.critical_since,a.opened_at)<=clock_timestamp()-interval '30 minutes')))
    -- 076：有到期的保险接收人发送记录（待发，或失败未满 3 次且到了重试时间），或超过 30 分钟的 SENDING 待收尾
    OR EXISTS(SELECT 1 FROM farm.insurer_alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='PENDING' OR (d.status='FAILED' AND d.attempts<3 AND d.next_attempt_at<=clock_timestamp())
        OR (d.status='SENDING' AND d.updated_at<=clock_timestamp()-interval '30 minutes')))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  -- 095：AI 分析报告任务：这家公司有未收回、已填保险期的授权，或有可领的报告任务（授权失效后由任务进程收尾）
  WHEN 'ai-reports' THEN EXISTS(SELECT 1 FROM farm.insurer_grants g WHERE g.organization_id=o.organization_id
    AND g.status='ACTIVE' AND g.insured_from IS NOT NULL)
    OR EXISTS(SELECT 1 FROM farm.ai_report_jobs j WHERE j.organization_id=o.organization_id
      AND (j.status IN('PENDING','RUNNING')
        OR (j.status='FAILED' AND j.attempts<3 AND j.lease_until<=clock_timestamp())))
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

-- ── farm.alerts：去掉天气预警种类 ────────────────────────────────────────────────────
DROP INDEX IF EXISTS farm.alerts_one_active_weather;
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_weather_check;
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_hazard_kind_check;
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_hazard_check;
ALTER TABLE farm.alerts DROP COLUMN IF EXISTS hazard;
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_kind_check;
ALTER TABLE farm.alerts ADD CONSTRAINT alerts_kind_check CHECK (kind IN ('WATER', 'DEVICE'));

COMMIT;
