-- 缺少旧自助接入链的独立库：只补真实关闭开关，不改校准、状态迁移或设备资格。
-- 本文件可在001_self_service前执行；已有完整开关时只核对，不覆盖设置。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $bootstrap$
DECLARE has_table boolean:=to_regclass('iot.simple_device_management') IS NOT NULL;
DECLARE has_helper boolean:=to_regprocedure('iot.simple_device_management_enabled()') IS NOT NULL;
DECLARE definition record;names text[];types text[];
BEGIN
 IF has_table IS DISTINCT FROM has_helper THEN RAISE EXCEPTION 'Closed bootstrap requires an intact switch/helper pair'; END IF;
 IF has_table THEN
  SELECT array_agg(a.attname::text ORDER BY a.attnum),array_agg(format_type(a.atttypid,a.atttypmod) ORDER BY a.attnum)
  INTO names,types FROM pg_attribute a WHERE a.attrelid='iot.simple_device_management'::regclass AND a.attnum>0 AND NOT a.attisdropped;
  IF names<>ARRAY['singleton','enabled','changed_at','reason'] OR types<>ARRAY['boolean','boolean','timestamp with time zone','text']
   OR (SELECT count(*) FROM iot.simple_device_management)<>1 OR NOT EXISTS(SELECT 1 FROM iot.simple_device_management WHERE singleton) THEN
   RAISE EXCEPTION 'Closed bootstrap switch schema mismatch'; END IF;
  SELECT p.prosrc,p.prosecdef,p.proconfig,l.lanname INTO definition FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
   WHERE p.oid='iot.simple_device_management_enabled()'::regprocedure;
  IF definition.lanname<>'sql' OR NOT definition.prosecdef
   OR definition.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, iot']
   OR lower(regexp_replace(definition.prosrc,'\s+','','g'))<>
    'selectcoalesce((selectenabledfromiot.simple_device_managementwheresingleton),false)' THEN
   RAISE EXCEPTION 'Closed bootstrap helper contract mismatch'; END IF;
  RETURN;
 END IF;
 CREATE TABLE iot.simple_device_management (
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),enabled boolean NOT NULL DEFAULT false,
  changed_at timestamptz NOT NULL DEFAULT now(),reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 1 AND 1024)
 );
 INSERT INTO iot.simple_device_management(singleton,enabled,reason)
 VALUES(true,false,'Closed local bootstrap: device-management activation remains unapproved');
 ALTER TABLE iot.simple_device_management OWNER TO huahai_schema_owner;
 REVOKE ALL ON iot.simple_device_management FROM PUBLIC,huahai_admin_login;
 GRANT SELECT ON iot.simple_device_management TO huahai_admin_data_rpc_owner;
 EXECUTE $helper$
  CREATE FUNCTION iot.simple_device_management_enabled() RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
   SELECT coalesce((SELECT enabled FROM iot.simple_device_management WHERE singleton),false)
  $$
 $helper$;
 ALTER FUNCTION iot.simple_device_management_enabled() OWNER TO huahai_admin_data_rpc_owner;
 REVOKE ALL ON FUNCTION iot.simple_device_management_enabled() FROM PUBLIC;
 GRANT EXECUTE ON FUNCTION iot.simple_device_management_enabled()
  TO huahai_admin_rpc_owner,huahai_admin_data_rpc_owner,huahai_mqtt,huahai_mqtt_provisioner;
END $bootstrap$;
COMMIT;
