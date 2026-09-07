\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='011_admin_mfa_lifecycle' AND contract_checksum=encode(public.digest(
      '011_admin_mfa_lifecycle:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '011 MFA lifecycle contract not installed'; END IF;
END $$;
REVOKE EXECUTE ON FUNCTION
  admin_rpc.encrypt_totp_envelope(TEXT,TEXT),
  admin_rpc.get_pending_mfa_envelope(UUID),
  admin_rpc.start_mfa_enrollment(UUID,BYTEA,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.confirm_mfa_enrollment(UUID,BIGINT,TEXT[],TIMESTAMPTZ,JSONB),
  admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ),
  admin_rpc.mfa_lifecycle_contract_status()
FROM huahai_admin_login;
ALTER ROLE huahai_admin_login NOLOGIN;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rpc_execute_revoked',true,'credentials_preserved',true,
    'recovery_evidence_preserved',true,'009_v2_marker_preserved',true)
WHERE migration_key='011_admin_mfa_lifecycle';
COMMIT;
