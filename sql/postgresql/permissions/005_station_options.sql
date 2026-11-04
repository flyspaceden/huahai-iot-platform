\set ON_ERROR_STOP on
BEGIN;
-- 内部共用白名单与实际能力核验；不接受screen.read的父read兼容。
CREATE OR REPLACE FUNCTION admin_rpc.function_resource_read_actor(target_action TEXT)
RETURNS UUID LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID;
BEGIN
 IF target_action IS NULL OR target_action NOT IN ('station.read','gateway.read','sensor.read','batch.read',
   'inspection.read','alert.read','advice.read','feeding.read','telemetry.read') THEN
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

-- 对外仅授权模块的基地名称选择，不授予基地详情或其他业务目录读取权。
CREATE OR REPLACE FUNCTION admin_rpc.function_station_options(target_action TEXT)
RETURNS TABLE(station_id UUID, organization_id UUID, name TEXT, station_type TEXT,
              source_type TEXT, data_truth TEXT, status TEXT)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.function_resource_read_actor(target_action);
 RETURN QUERY
 SELECT s.station_id,s.organization_id,s.name,s.station_type::text,s.source_type,s.data_truth,s.status
 FROM iot.stations s JOIN iot.organizations o ON o.organization_id=s.organization_id
 WHERE s.status='ACTIVE' AND o.status='ACTIVE'
   AND iam.capability_allows_station(s.station_id)
 ORDER BY s.station_id;
END $$;
ALTER FUNCTION admin_rpc.function_station_options(TEXT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.function_station_options(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.function_station_options(TEXT) TO huahai_admin_login;

-- 内部scope核验所需的真实身份元数据；不含地址、远程监测、计数、批次或遥测。
CREATE OR REPLACE FUNCTION admin_rpc.function_station_context(target_action TEXT,identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
DECLARE result JSONB;
BEGIN
 PERFORM admin_rpc.function_resource_read_actor(target_action);
 SELECT jsonb_build_object('station_id',s.station_id,'organization_id',s.organization_id,
   'station_code',s.station_code,'name',s.name,'station_type',s.station_type,'status',s.status,
   'source_type',s.source_type,'data_truth',s.data_truth,'truth_label',s.truth_label,
   'field_telemetry_verified',s.field_telemetry_verified,'version',s.version)
 INTO result FROM iot.stations s JOIN iot.organizations o ON o.organization_id=s.organization_id
 WHERE (s.station_id::text=identifier OR s.station_code=identifier)
   AND iam.capability_allows_station(s.station_id);
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.function_station_context(TEXT,TEXT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.function_station_context(TEXT,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.function_station_context(TEXT,TEXT) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.function_organization_context(target_action TEXT,target UUID)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
DECLARE result JSONB;
BEGIN
 PERFORM admin_rpc.function_resource_read_actor(target_action);
 SELECT jsonb_build_object('organization_id',o.organization_id,'name',o.name,'status',o.status,
   'source_type',o.source_type,'data_truth',o.data_truth,'truth_label',o.truth_label,
   'field_telemetry_verified',o.field_telemetry_verified,'version',o.version)
 INTO result FROM iot.organizations o
 WHERE o.organization_id=target AND iam.capability_allows(o.organization_id,NULL)
   AND EXISTS(SELECT 1 FROM iot.stations s WHERE s.organization_id=o.organization_id
     AND iam.capability_allows_station(s.station_id));
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.function_organization_context(TEXT,UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.function_organization_context(TEXT,UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.function_organization_context(TEXT,UUID) TO huahai_admin_login;
COMMIT;
