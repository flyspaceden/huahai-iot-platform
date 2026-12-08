-- 回退 100_field_weather_alerts：farm.insurer_alert_enqueue 与 farm.insurer_alert_reserve 还原为 076 的原文（只收塘口水质预警），
-- farm.runtime_task_scopes 还原为 095 的原文（evaluate 不再挑只有地块 / 只有气象站的公司），属主与授权不变；
-- 删唯一索引 alerts_one_active_weather，删约束 alerts_weather_check / alerts_hazard_kind_check / alerts_hazard_check
-- 和列 farm.alerts.hazard，alerts_kind_check 同名还原为 kind IN ('WATER','DEVICE')。
-- 拒绝执行的情形：
--   · 还有天气预警（farm.alerts.kind='WEATHER'）或引用它们的记录：先回代码（评价进程不再产生天气预警），
--     再按外键顺序清理——保险发送记录（farm.insurer_alert_deliveries）、公司侧提醒发送记录（farm.alert_deliveries）、
--     预警日志（farm.alert_logs），最后删天气预警本身——然后执行本脚本；
--     注意 farm.alert_logs 有只增不改触发器（006 alert_logs_append_only，属主也拦），清理须用超级用户在事务里
--     SET LOCAL session_replication_role = replica 后再删（做法同 scripts/ops/cleanup_test_data.py）；
--   · 执行角色不能改属主为 huahai_owner 的函数和表（既不是超级用户、也不是 huahai_owner 的成员）。
-- 回退顺序：先回代码，再执行本脚本；须先于 099 / 095 / 076 的回退执行（与 100 正向脚本头部的说法一致）。
-- 不涉及历史投影函数指纹契约。可重复执行（100 未执行时把三个函数重写为同一原文，其余为空操作）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫：三个函数和 farm.alerts 的属主是 huahai_owner
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user), false)
     AND NOT pg_catalog.pg_has_role(current_user, 'huahai_owner', 'MEMBER') THEN
    RAISE EXCEPTION '100 回退被拒绝：当前角色 % 不能改属主为 huahai_owner 的对象；请用超级用户或 huahai_owner 执行',
      current_user USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：还有天气预警时拒绝（还原后的约束容不下它们）。引用 farm.alerts 的外键有三张表：
-- farm.insurer_alert_deliveries、farm.alert_deliveries、farm.alert_logs，报错里逐项给出要清理的条数。
DO $$
DECLARE
  alerts_left bigint;
  insurer_left bigint;
  company_left bigint;
  logs_left bigint;
BEGIN
  SELECT count(*) INTO alerts_left FROM farm.alerts a WHERE a.kind = 'WEATHER';
  SELECT count(*) INTO insurer_left FROM farm.insurer_alert_deliveries d
  JOIN farm.alerts a ON a.organization_id = d.organization_id AND a.alert_id = d.alert_id
  WHERE a.kind = 'WEATHER';
  SELECT count(*) INTO company_left FROM farm.alert_deliveries d
  JOIN farm.alerts a ON a.organization_id = d.organization_id AND a.alert_id = d.alert_id
  WHERE a.kind = 'WEATHER';
  SELECT count(*) INTO logs_left FROM farm.alert_logs l
  JOIN farm.alerts a ON a.organization_id = l.organization_id AND a.alert_id = l.alert_id
  WHERE a.kind = 'WEATHER';
  IF alerts_left > 0 OR insurer_left > 0 OR company_left > 0 OR logs_left > 0 THEN
    RAISE EXCEPTION '100 回退被拒绝：还有 % 条天气预警；先回代码，再依次清理天气预警的保险发送记录 farm.insurer_alert_deliveries（% 条）、公司提醒发送记录 farm.alert_deliveries（% 条）、预警日志 farm.alert_logs（% 条，有只增不改触发器，须用超级用户 SET LOCAL session_replication_role=replica 后删），最后删天气预警 farm.alerts，然后再回退',
      alerts_left, insurer_left, company_left, logs_left USING ERRCODE = '55000';
  END IF;
END $$;

-- 以下三段逐字取自 076_insurer_alert_push.sql 与 095_ai_report_worker.sql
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

CREATE OR REPLACE FUNCTION farm.insurer_alert_reserve(
    p_delivery uuid, p_miniapp_appid text, p_oa_appid text, p_template_id text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  d farm.insurer_alert_deliveries%ROWTYPE;
  a farm.alerts%ROWTYPE;
  reason text;
  v_to text;
  credit farm.insurer_alert_subscriptions%ROWTYPE;
BEGIN
  IF farm.company() IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO d FROM farm.insurer_alert_deliveries x
  WHERE x.delivery_id = p_delivery AND x.organization_id = farm.company()
    AND (x.status = 'PENDING' OR (x.status = 'FAILED' AND x.attempts < 3 AND x.next_attempt_at <= now()))
  FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT * INTO a FROM farm.alerts x WHERE x.organization_id = d.organization_id AND x.alert_id = d.alert_id;

  reason := farm.insurer_alert_block_reason(d.insurer_id, d.user_id, d.unit_id);
  IF reason IS NULL AND d.purpose IN ('OPEN', 'ESCALATE') AND a.condition <> 'ACTIVE' THEN
    reason := 'ALERT_ENDED';
  END IF;
  -- 通道没配置（通知进程传 NULL）：记 NOT_CONFIGURED，不扣额度，以后不再取到
  IF reason IS NULL AND ((d.channel = 'WECHAT_OA' AND p_oa_appid IS NULL)
      OR (d.channel = 'MINIAPP' AND (p_miniapp_appid IS NULL OR p_template_id IS NULL))) THEN
    reason := 'NOT_CONFIGURED';
  END IF;
  IF reason IS NULL AND d.channel = 'WECHAT_OA' THEN
    SELECT b.external_id INTO v_to FROM farm.insurer_channel_bindings b
    WHERE b.user_id = d.user_id AND b.channel = 'WECHAT_OA' AND b.appid = p_oa_appid AND b.subscribed;
    IF v_to IS NULL THEN reason := 'NOT_BOUND'; END IF;
  ELSIF reason IS NULL AND d.channel = 'MINIAPP' THEN
    SELECT w.openid INTO v_to FROM farm.wechat_identities w
    WHERE w.user_id = d.user_id AND w.appid = p_miniapp_appid
    ORDER BY w.last_login_at DESC NULLS LAST, w.created_at DESC LIMIT 1;
    IF v_to IS NULL THEN
      reason := 'NOT_BOUND';
    ELSE
      SELECT * INTO credit FROM farm.insurer_alert_subscriptions s
      WHERE s.user_id = d.user_id AND s.appid = p_miniapp_appid AND s.template_id = p_template_id
        AND s.result = 'accept' AND s.available > 0
      ORDER BY s.created_at, s.grant_id LIMIT 1
      FOR UPDATE;
      IF NOT FOUND THEN
        reason := 'NO_CREDIT';
      ELSE
        UPDATE farm.insurer_alert_subscriptions s SET available = s.available - 1
        WHERE s.user_id = credit.user_id AND s.grant_id = credit.grant_id AND s.template_id = credit.template_id;
      END IF;
    END IF;
  END IF;

  IF reason IS NOT NULL THEN
    UPDATE farm.insurer_alert_deliveries x
    SET status = 'SKIPPED', reason_code = reason, next_attempt_at = NULL, updated_at = now()
    WHERE x.delivery_id = d.delivery_id;
    RETURN jsonb_build_object('skipped', reason);
  END IF;

  UPDATE farm.insurer_alert_deliveries x
  SET status = 'SENDING', attempts = x.attempts + 1, reason_code = NULL, next_attempt_at = NULL, updated_at = now(),
      credit_grant_id = CASE WHEN d.channel = 'MINIAPP' THEN credit.grant_id END,
      credit_template_id = CASE WHEN d.channel = 'MINIAPP' THEN credit.template_id END
  WHERE x.delivery_id = d.delivery_id;
  RETURN jsonb_build_object(
    'channel', d.channel, 'purpose', d.purpose, 'to', v_to,
    'alert', (SELECT jsonb_build_object(
                'alert_id', a.alert_id, 'unit_id', a.unit_id,
                'organization_name', o.name, 'station_name', s.name, 'unit_name', u.name,
                'metric_code', a.metric_code, 'severity', a.severity, 'last_value', a.last_value,
                'opened_at', a.opened_at, 'critical_since', a.critical_since, 'recovered_at', a.recovered_at)
              FROM farm.production_units u
              JOIN iot.stations s ON s.station_id = u.station_id
              JOIN iot.organizations o ON o.organization_id = u.organization_id
              WHERE u.unit_id = a.unit_id AND u.organization_id = a.organization_id));
END
$$;
ALTER FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) TO huahai_farm_runtime;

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
