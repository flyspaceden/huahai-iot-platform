\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='012_admin_calibration_write'
      AND contract_checksum=encode(public.digest(
        '012_admin_calibration_write:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '012 calibration contract not installed'; END IF;
END $$;
ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION
  admin_rpc.create_calibration_change_request(TEXT,BIGINT,JSONB,TIMESTAMPTZ,JSONB),
  admin_rpc.submit_calibration_change_request(UUID,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_calibration_change_request(UUID,UUID,TEXT,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.apply_calibration_change_request(UUID,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.page_sensor_calibrations_keyset(UUID,TEXT,INTEGER),
  admin_rpc.calibration_write_contract_status()
FROM huahai_admin_login;
INSERT INTO iam.security_audit_events(actor_hint,action,target_hint,result,original_result,
  reason_code,context_hash,occurred_at)
VALUES('migration-principal','schema:rollback-preserve','012_admin_calibration_write',
  'RECORDED','RECORDED','ADMIN_CALIBRATION_RPC_DISABLED_EVIDENCE_PRESERVED',
  encode(public.digest(jsonb_build_object(
    'candidates',(SELECT count(*) FROM iot.sensor_calibration_candidates),
    'calibrations',(SELECT count(*) FROM iot.sensor_calibrations),
    'applications',(SELECT count(*) FROM iam.change_request_applications),
    'audit_logs',(SELECT count(*) FROM iot.audit_logs))::text,'sha256'),'hex'),now());
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rpc_execute_revoked',true,
    'candidates_preserved',true,'calibrations_preserved',true,
    'applications_preserved',true,'immutable_guards_preserved',true)
WHERE migration_key='012_admin_calibration_write';
COMMIT;
