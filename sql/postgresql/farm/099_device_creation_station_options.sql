-- 创建入口所需的最小基地目录；不授予基地详情、已有设备编辑或控制权限。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ BEGIN
 IF to_regprocedure('admin_rpc.function_resource_read_actor(text)') IS NULL THEN RAISE EXCEPTION '099 requires existing function resource selectors'; END IF;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.function_resource_read_actor(target_action TEXT)
RETURNS UUID LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID;
BEGIN
 IF target_action IS NULL OR target_action NOT IN ('station.read','gateway.read','sensor.read','batch.read',
   'inspection.read','alert.read','advice.read','feeding.read','telemetry.read','gateway.create','sensor.create') THEN
   RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 actor:=iam.require_capability(target_action);
 IF NOT EXISTS(SELECT 1 FROM iam.request_capabilities c
   WHERE c.backend_pid=pg_backend_pid() AND c.transaction_id=txid_current()
     AND c.actor_id=actor AND c.action=target_action)
 THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 RETURN actor;
END $$;
ALTER FUNCTION admin_rpc.function_resource_read_actor(TEXT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.function_resource_read_actor(TEXT) FROM PUBLIC,huahai_admin_login;
COMMIT;
