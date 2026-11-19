-- 回退 005：删除新预警的全部数据（预警、处理记录、发送记录、提醒项、默认值）。旧预警表不受影响。
BEGIN;
-- 恢复 154 的运行任务公司范围函数（live_schema_before_20261114.sql 中的原函数体）
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text, p_after_company uuid DEFAULT NULL::uuid, p_after_station uuid DEFAULT NULL::uuid, p_limit integer DEFAULT 32) RETURNS TABLE(organization_id uuid, station_id uuid)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather')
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
  WHEN 'notifications' THEN EXISTS(SELECT 1 FROM farm.pond_alert_outbox n WHERE n.organization_id=o.organization_id
    AND n.status='PENDING' AND n.next_attempt_at<=clock_timestamp())
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;

DROP FUNCTION IF EXISTS farm.alert_subscription_remaining(uuid[], text, text);
DROP FUNCTION IF EXISTS farm.alert_company_managers();
DROP FUNCTION IF EXISTS farm.alert_seed_defaults(uuid);
DROP TABLE IF EXISTS farm.alert_evaluator_heartbeat;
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
