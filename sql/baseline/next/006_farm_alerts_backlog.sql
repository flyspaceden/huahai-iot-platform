-- 预警遗留项（2026-11-20 清零）：只新增函数 / 触发器 / 列，不改已有数据。可重复执行。
-- 必须在 005 之后执行；新代码启动时核对本迁移（缺失即启动失败，与 005 相同的失败即关闭做法）。
-- 回退：sql/baseline/next/rollback/006_farm_alerts_backlog_down.sql
BEGIN;

-- 先按固定顺序一次拿齐表锁（M1）：线上“处理预警 + 同时报修”事务先插 device_work_orders、再插 alert_logs，
-- 本迁移也按 device_work_orders → alert_logs 的顺序加锁，等锁时不会与它们互相等待成环。
-- 下面第 2 节（alert_logs 触发器）、第 4 节（device_work_orders 加列）不再在事务中途追加新的表锁。
-- 执行时带 PGOPTIONS='-c lock_timeout=5s'，超时直接重跑（可重复执行）。
LOCK TABLE farm.device_work_orders IN ACCESS EXCLUSIVE MODE;
LOCK TABLE farm.alert_logs IN ACCESS EXCLUSIVE MODE;  -- DROP/CREATE TRIGGER 需要的最高一级，一次拿到，中途不再升级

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

-- 3) 通知任务的公司范围只选“确有到期工作”的公司（与 alert_delivery.plan 的 30 分钟到期条件一致）：
-- 原先有未认领严重预警的公司每个间隔都被选中、空跑一次规划（无副作用，但白占一个事务）。其余分支与 005 逐字相同；
-- 属主 / SECURITY DEFINER / search_path / 授权（CREATE OR REPLACE 保留）不变。回退脚本恢复 005 的函数体。
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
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
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

-- 4) 报修单可带现场照片（小程序按塘报修：可选填说明与照片）。只加可空列，旧客户端不受影响。
ALTER TABLE farm.device_work_orders ADD COLUMN IF NOT EXISTS photo_ids uuid[];
ALTER TABLE farm.device_work_orders DROP CONSTRAINT IF EXISTS device_work_orders_photo_ids_check;
ALTER TABLE farm.device_work_orders ADD CONSTRAINT device_work_orders_photo_ids_check
    CHECK (photo_ids IS NULL OR cardinality(photo_ids) BETWEEN 1 AND 6);

COMMIT;
