-- 首次安装：仅补齐历史016的传感器状态函数，不安装演示数据或伪造016标记。
-- 004完整函数或已匹配016 schema阶段才可进入；011及未知后叠校验拒绝回退。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
DO $clean_sensor_bootstrap$
DECLARE previous pg_proc%ROWTYPE; current_proc pg_proc%ROWTYPE; source_hash text;
DECLARE installed iam.schema_migrations%ROWTYPE;
BEGIN
 SELECT * INTO previous FROM pg_proc WHERE oid=to_regprocedure('iot.enforce_sensor_state()');
 IF NOT FOUND THEN RAISE EXCEPTION '缺少已审核的传感器状态函数，不能补充安装'; END IF;
 source_hash:=encode(public.digest(previous.prosrc,'sha256'),'hex');
 IF previous.proowner IS DISTINCT FROM (SELECT oid FROM pg_roles WHERE rolname='huahai_admin_rpc_owner')
  OR previous.prolang IS DISTINCT FROM (SELECT oid FROM pg_language WHERE lanname='plpgsql')
  OR previous.prorettype<>'pg_catalog.trigger'::regtype OR previous.pronargs<>0
  OR previous.proallargtypes IS NOT NULL OR previous.proargmodes IS NOT NULL OR previous.proargnames IS NOT NULL
  OR previous.prokind<>'f' OR previous.proretset OR previous.provariadic<>0
  OR previous.provolatile<>'v' OR previous.proparallel<>'u' OR previous.proisstrict OR previous.proleakproof
  OR previous.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, iot']::text[]
  OR NOT ((source_hash='2648611174d65b48a6932afa3005cb7295a5b8e8972273b129d7fc3c2766c8e0' AND previous.prosecdef)
    OR (source_hash='da1cf192103bfa59f13ed5a7da8c7099ea160e62ff640e0c5d62bfd52289dc92' AND NOT previous.prosecdef))
 THEN RAISE EXCEPTION '传感器状态函数不是完整已核基线，禁止覆盖或回退后叠校验'; END IF;
 IF to_regclass('iot.simple_device_management') IS NOT NULL
  OR to_regprocedure('iot.simple_device_management_enabled()') IS NOT NULL
 THEN RAISE EXCEPTION '已有设备管理迁移，不适用首次安装补充'; END IF;
 SELECT * INTO installed FROM iam.schema_migrations WHERE migration_key='bootstrap_001_sensor_state_without_demo';
 IF FOUND THEN
  IF installed.contract_checksum<>'79fb83dd01acce64b5f826827b825720ed9309317744dba2951678baf7b43e79' OR installed.status<>'APPLIED'
   OR source_hash<>'da1cf192103bfa59f13ed5a7da8c7099ea160e62ff640e0c5d62bfd52289dc92' OR previous.prosecdef
  THEN RAISE EXCEPTION '首次安装补充标记或函数状态有差异，请先核对'; END IF;
  RETURN;
 END IF;
 IF source_hash='2648611174d65b48a6932afa3005cb7295a5b8e8972273b129d7fc3c2766c8e0' THEN
  EXECUTE $sensor_state_definition$
CREATE OR REPLACE FUNCTION iot.enforce_sensor_state()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,iot AS $$
BEGIN
  IF TG_OP='INSERT' AND NEW.status<>'INACTIVE' THEN
    RAISE EXCEPTION 'sensor initial status must be INACTIVE'; END IF;
  IF TG_OP='UPDATE' AND NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status='INACTIVE' AND NEW.status='ACTIVE') OR
    (OLD.status='ACTIVE' AND NEW.status IN ('INACTIVE','CALIBRATION_DUE','FAULT')) OR
    (OLD.status IN ('CALIBRATION_DUE','FAULT') AND NEW.status IN ('ACTIVE','INACTIVE'))
  ) THEN RAISE EXCEPTION 'invalid sensor state transition % -> %',OLD.status,NEW.status; END IF;
  IF NEW.status='ACTIVE' AND NOT (
    EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
      WHERE calibration.sensor_id=NEW.sensor_id AND calibration.revoked_at IS NULL
        AND calibration.source_type<>'LEGACY_IMPORT'
        AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
        AND calibration.quality_status='VERIFIED'
        AND calibration.valid_from<=now() AND calibration.due_at>now())
    OR EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
      JOIN iot.gateways gateway ON gateway.gateway_id=NEW.gateway_id
      JOIN iot.stations station ON station.station_id=gateway.station_id
      WHERE calibration.sensor_id=NEW.sensor_id AND calibration.revoked_at IS NULL
        AND station.data_truth='TEST_ONLY' AND station.source_type='TEST_GENERATOR'
        AND station.field_telemetry_verified=false
        AND calibration.source_type='LEGACY_IMPORT'
        AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
        AND calibration.quality_status='UNVERIFIED'
        AND calibration.parameters @> '{"test_generator":true}'::jsonb
        AND calibration.valid_from<=now()
        AND (calibration.due_at IS NULL OR calibration.due_at>now()))
  ) THEN RAISE EXCEPTION 'ACTIVE sensor requires a current calibration version'; END IF;
  RETURN NEW;
END $$;
$sensor_state_definition$;
 END IF;
 SELECT * INTO current_proc FROM pg_proc WHERE oid=previous.oid;
 IF current_proc.oid IS DISTINCT FROM previous.oid OR current_proc.proowner IS DISTINCT FROM previous.proowner
  OR current_proc.proacl IS DISTINCT FROM previous.proacl OR current_proc.prosecdef
  OR current_proc.proconfig IS DISTINCT FROM previous.proconfig
  OR encode(public.digest(current_proc.prosrc,'sha256'),'hex')<>'da1cf192103bfa59f13ed5a7da8c7099ea160e62ff640e0c5d62bfd52289dc92'
 THEN RAISE EXCEPTION '补充安装后的函数、所有者或授权不符'; END IF;
 INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
 VALUES('bootstrap_001_sensor_state_without_demo','79fb83dd01acce64b5f826827b825720ed9309317744dba2951678baf7b43e79','APPLIED',now(),now(),
  jsonb_build_object('schema_only',true,'source_file','migrations/016_demo_multisite_test_metadata.sql',
   'source_function_body_sha256','da1cf192103bfa59f13ed5a7da8c7099ea160e62ff640e0c5d62bfd52289dc92',
   'security','INVOKER','owner_acl_preserved',true,'installs_demo_data',false,'writes_legacy_016_marker',false));
END
$clean_sensor_bootstrap$;
COMMIT;
