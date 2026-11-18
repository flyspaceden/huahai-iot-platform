-- 仅改为可使用原UUID/code索引的等价匹配；模块能力、RLS、返回字段和ACL保持原样。
BEGIN;
DO $migration$
BEGIN
 IF md5(pg_get_functiondef('admin_rpc.function_station_context(text,text)'::regprocedure))
      IS DISTINCT FROM 'af3fa5d61d2054daea6b495de1ee0d9a' THEN
  RAISE EXCEPTION '171 基地元数据函数定义不匹配，停止变更';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p
   WHERE p.oid='admin_rpc.function_station_context(text,text)'::regprocedure
   AND p.proowner='huahai_admin_data_rpc_owner'::regrole
   AND md5(p.proacl::text)='853af84584e373bc12437809f742385f') THEN
  RAISE EXCEPTION '171 基地元数据函数属主或授权不匹配，停止变更';
 END IF;
END $migration$;

CREATE OR REPLACE FUNCTION admin_rpc.function_station_context(target_action text, identifier text)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'iot'
AS $function$
DECLARE result JSONB; identifier_uuid uuid;
BEGIN
 PERFORM admin_rpc.function_resource_read_actor(target_action);
 IF identifier ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
   identifier_uuid:=identifier::uuid;
 END IF;
 SELECT jsonb_build_object('station_id',s.station_id,'organization_id',s.organization_id,
   'station_code',s.station_code,'name',s.name,'station_type',s.station_type,'status',s.status,
   'source_type',s.source_type,'data_truth',s.data_truth,'truth_label',s.truth_label,
   'field_telemetry_verified',s.field_telemetry_verified,'version',s.version)
 INTO result FROM iot.stations s JOIN iot.organizations o ON o.organization_id=s.organization_id
 WHERE (s.station_id=identifier_uuid OR s.station_code=identifier)
   AND iam.capability_allows_station(s.station_id);
 RETURN result;
END $function$;

COMMIT;
