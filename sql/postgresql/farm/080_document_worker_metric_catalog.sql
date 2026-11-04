-- 文档后台只读已批准指标目录；不授后台会话、写权限或指标发布能力。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE FUNCTION service_rpc.runtime_metric_catalog() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT iot.runtime_metric_catalog()
$$;
ALTER FUNCTION service_rpc.runtime_metric_catalog() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION service_rpc.runtime_metric_catalog() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION service_rpc.runtime_metric_catalog() TO huahai_sensor_document_worker;

COMMIT;
