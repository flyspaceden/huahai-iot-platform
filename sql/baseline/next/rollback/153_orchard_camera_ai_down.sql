-- 回退 153_orchard_camera_ai：删物候视图、三张新表、新函数和照片表上的索引，farm.runtime_task_scopes 还原为 122 的原文。
-- 结论和摘要是存证，占位说明已经花过钱：三张表里有任何数据就拒绝，不设跳过开关。
-- 回退顺序：先停 camera-ai 和 camera-routine 两个任务进程、换回不读这些对象的程序，再执行本脚本，之后才能回退 122、121。
-- 不改历史合同登记的对象。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m153_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $guard$
DECLARE
  t text;
  has_rows boolean;
BEGIN
  IF NOT coalesce((SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user), false) THEN
    RAISE EXCEPTION '153 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（新表强制行级安全，看不全会误判）'
      USING ERRCODE = '55000';
  END IF;
  FOREACH t IN ARRAY ARRAY['camera_ai_claims', 'camera_ai_judgments', 'camera_evidence_days'] LOOP
    IF to_regclass('farm.' || t) IS NOT NULL THEN
      -- 先锁住再看，看完到删表之间不会有新数据进来
      EXECUTE format('LOCK TABLE farm.%I IN ACCESS EXCLUSIVE MODE', t);
      EXECUTE format('SELECT EXISTS (SELECT 1 FROM farm.%I)', t) INTO has_rows;
      IF has_rows THEN
        RAISE EXCEPTION '153 回退被拒绝：farm.% 里已有数据', t USING ERRCODE = '55000';
      END IF;
    END IF;
  END LOOP;
END $guard$;

-- 先还原任务范围函数（153 的版本读下面要删的表）。以下逐字取自 122_camera_routine_scope.sql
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

DROP VIEW IF EXISTS farm.orchard_phenology_days;
DROP FUNCTION IF EXISTS farm.camera_evidence_check(date);
DROP FUNCTION IF EXISTS farm.camera_evidence_seal(integer);
DROP FUNCTION IF EXISTS farm._camera_evidence_digest(uuid, date, smallint, text);
DROP FUNCTION IF EXISTS farm._camera_evidence_last_day(timestamptz);
DROP TABLE IF EXISTS farm.camera_evidence_days;
DROP TABLE IF EXISTS farm.camera_ai_judgments;
DROP TABLE IF EXISTS farm.camera_ai_claims;
DROP FUNCTION IF EXISTS farm.camera_evidence_days_guard();
DROP FUNCTION IF EXISTS farm.camera_ai_judgments_guard();
DROP FUNCTION IF EXISTS farm.camera_ai_claims_guard();
DROP FUNCTION IF EXISTS farm._camera_ai_eligible(uuid, uuid, smallint);
DROP INDEX IF EXISTS farm.camera_photos_received_idx;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m153_contract) THEN
    RAISE EXCEPTION '153 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
