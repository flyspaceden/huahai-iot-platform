-- 122：果园摄像头第 1 期——例行任务 camera-routine 的公司范围（计划 Task 7）。
--
--   farm.runtime_task_scopes(...) 逐字继承 100_field_weather_alerts.sql 的原文（100 之后到 132 没有别的迁移改过它），只加两处：
--     · 允许的任务多一个 'camera-routine'；
--     · 'camera-routine' 一支：有在用相机（farm.cameras.status='ACTIVE'）的公司；外层“公司在用、已开通农事”的条件照旧。
--   任务按公司跑，不分基地（station_id 返回空）。属主、SECURITY DEFINER、search_path、授权照旧（CREATE OR REPLACE 保留授权）。
--
-- 依赖 100（函数原文）、120（farm.cameras）、121（任务要调 farm.camera_round_ensure）。
-- 不依赖也不改动 130–132（生产上会在它们之后执行）。不改表，不在历史投影函数指纹契约内。可重复执行。
-- 以后再改这个函数的迁移要以本文件为原文。
-- 回退：sql/baseline/next/rollback/122_camera_routine_scope_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查
DO $$
BEGIN
  IF to_regclass('farm.cameras') IS NULL
     OR to_regprocedure('farm.camera_round_ensure(uuid,timestamptz)') IS NULL THEN
    RAISE EXCEPTION '122 被拒绝：120、121 尚未执行，先执行它们' USING ERRCODE = '55000';
  END IF;
  IF NOT coalesce((SELECT p.prosrc LIKE '%farm.alert_weather_sources ws%' FROM pg_catalog.pg_proc p
                   WHERE p.oid = to_regprocedure('farm.runtime_task_scopes(text,uuid,uuid,integer)')), false) THEN
    RAISE EXCEPTION '122 被拒绝：farm.runtime_task_scopes 不是 100 的定义，先执行 100' USING ERRCODE = '55000';
  END IF;
END $$;

-- 100 原文，只加 camera-routine
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine',
  'ai-reports','camera-routine')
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
    -- 100：有在用的地块（土壤预警），或有配了测点的气象站（基地天气预警）
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
      AND u.status='ACTIVE' AND u.unit_type='FIELD')
    OR EXISTS(SELECT 1 FROM farm.alert_weather_sources ws WHERE ws.organization_id=o.organization_id
      AND cardinality(ws.observed_point_ids)>0)
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  -- 095：AI 分析报告任务：这家公司有未收回、已填保险期的授权，或有可领的报告任务（授权失效后由任务进程收尾）
  WHEN 'ai-reports' THEN EXISTS(SELECT 1 FROM farm.insurer_grants g WHERE g.organization_id=o.organization_id
    AND g.status='ACTIVE' AND g.insured_from IS NOT NULL)
    OR EXISTS(SELECT 1 FROM farm.ai_report_jobs j WHERE j.organization_id=o.organization_id
      AND (j.status IN('PENDING','RUNNING')
        OR (j.status='FAILED' AND j.attempts<3 AND j.lease_until<=clock_timestamp())))
  -- 122：果园摄像头例行任务（生成拍照轮次）：有在用相机的公司
  WHEN 'camera-routine' THEN EXISTS(SELECT 1 FROM farm.cameras c
    WHERE c.organization_id=o.organization_id AND c.status='ACTIVE')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

COMMIT;
