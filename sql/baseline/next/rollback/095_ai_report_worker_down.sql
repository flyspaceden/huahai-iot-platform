-- 回退 095_ai_report_worker：删生成任务用的函数 farm.ai_report_grants / ai_report_enqueue / ai_report_claim /
-- ai_report_renew / ai_report_context / ai_report_channel_rows / ai_report_weather_rows / ai_report_save_llm /
-- ai_report_finish / ai_report_empty / ai_report_fail 与内部函数 ai_report_scope_units / ai_report_job_scope /
-- ai_report_lock_job；farm.runtime_task_scopes 还原为 076 的原文（去掉任务名 'ai-reports' 与它的一支），
-- 属主与授权不变。不动任何表和数据（报告、任务、版本留在 094 的表里；正在运行的任务停在 RUNNING，再执行 095
-- 后租约过期即可重领）。
-- 回退顺序：先回代码（ai-reports 任务进程），再执行本脚本；之后才能回退 094。若 095 之外还有函数引用这些函数
-- （更晚的迁移），本脚本拒绝执行。不涉及历史投影函数指纹契约。可重复执行（095 未执行时只把 runtime_task_scopes
-- 重写为同一原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：095 之外的函数若还调用这些函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname IN (
      'ai_report_grants', 'ai_report_enqueue', 'ai_report_claim', 'ai_report_renew', 'ai_report_context',
      'ai_report_channel_rows', 'ai_report_weather_rows', 'ai_report_save_llm', 'ai_report_finish',
      'ai_report_empty', 'ai_report_fail', 'ai_report_scope_units', 'ai_report_job_scope', 'ai_report_lock_job'))
    AND p.prosrc ~ 'ai_report_(grants|enqueue|claim|renew|context|channel_rows|weather_rows|save_llm|finish|empty|fail|scope_units|job_scope|lock_job)\M';
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '095 回退被拒绝：这些函数仍调用 095 的函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.ai_report_grants();
DROP FUNCTION IF EXISTS farm.ai_report_enqueue(uuid, uuid, text, int, date, date);
DROP FUNCTION IF EXISTS farm.ai_report_claim();
DROP FUNCTION IF EXISTS farm.ai_report_renew(uuid, uuid);
DROP FUNCTION IF EXISTS farm.ai_report_context(uuid, uuid);
DROP FUNCTION IF EXISTS farm.ai_report_channel_rows(uuid, uuid, uuid, bigint, bigint);
DROP FUNCTION IF EXISTS farm.ai_report_weather_rows(uuid, uuid, uuid, bigint, bigint, bigint);
DROP FUNCTION IF EXISTS farm.ai_report_save_llm(uuid, uuid, text, jsonb);
DROP FUNCTION IF EXISTS farm.ai_report_finish(uuid, uuid, jsonb);
DROP FUNCTION IF EXISTS farm.ai_report_empty(uuid, uuid);
DROP FUNCTION IF EXISTS farm.ai_report_fail(uuid, uuid, text, int);
DROP FUNCTION IF EXISTS farm.ai_report_lock_job(uuid, uuid);
DROP FUNCTION IF EXISTS farm.ai_report_job_scope(uuid, uuid);
DROP FUNCTION IF EXISTS farm.ai_report_scope_units(uuid, uuid);

-- ── runtime_task_scopes：076 原文 ─────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine')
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
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

COMMIT;
