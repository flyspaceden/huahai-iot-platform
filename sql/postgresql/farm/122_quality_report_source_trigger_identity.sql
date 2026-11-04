-- 内部照片归档也能登记报告刷新；不把报告表写权授予照片归档角色或用户。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$
DECLARE body text;
BEGIN
 SELECT prosrc INTO body FROM pg_proc
 WHERE oid=to_regprocedure('farm.invalidate_quality_reports()') AND prorettype='trigger'::regtype;
 IF body IS NULL OR md5(body)<>'0c73a59e978e799983d026a2fca1c53e' THEN
  RAISE EXCEPTION '122 报告来源触发器定义不匹配，已停止更新';
 END IF;
END $$;
-- 复用采样报告任务的内部身份；批次结束分支还须读取这些同公司来源。
GRANT SELECT ON farm.batch_intakes,farm.business_records,farm.production_event_lines,
 farm.record_revisions,farm.site_settings TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.invalidate_quality_reports() SECURITY DEFINER;
ALTER FUNCTION farm.invalidate_quality_reports() SET search_path=pg_catalog,pg_temp;
ALTER FUNCTION farm.invalidate_quality_reports() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.invalidate_quality_reports() FROM PUBLIC,huahai_farm_runtime;
COMMIT;
