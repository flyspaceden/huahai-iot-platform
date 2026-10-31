-- 保留原采样冻结的指标语义；业务归属、质量和控制资格仍由现有投影决定。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ DECLARE definition text;marker text;replacement text;BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
  JOIN pg_language l ON l.oid=p.prolang
  WHERE p.oid=to_regprocedure('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)')
   AND p.prosecdef AND l.lanname='sql' AND r.rolname='huahai_farm_iot_read_owner')
 THEN RAISE EXCEPTION '120 采样投影函数的权限或签名不匹配，已停止更新'; END IF;
 definition:=pg_get_functiondef('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure);
 marker:=$m$'interval_seconds',r.frozen->'interval_seconds','observed_at_ms',r.observed_at_ms),r.attribution,$m$;
 replacement:=$m$'interval_seconds',r.frozen->'interval_seconds','observed_at_ms',r.observed_at_ms)
   || coalesce((SELECT jsonb_object_agg(item.key,item.value) FROM jsonb_each(r.frozen) item
    WHERE item.key=ANY(ARRAY['metric_version_id','metric_version','catalog_hash','metric_semantic_hash',
     'metric_name','metric_unit','metric_source_family','rule_sources']::text[])),'{}'::jsonb),r.attribution,$m$;
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1
 THEN RAISE EXCEPTION '120 采样投影基线不匹配，已停止更新'; END IF;
 EXECUTE replace(definition,marker,replacement);
END $$;
COMMIT;
