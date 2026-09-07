\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='014_admin_ingest_scope_projection' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '014_admin_ingest_scope_projection:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '014 projection contract not installed'; END IF;
END $$;
ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION admin_rpc.ingest_scope_projection_contract_status()
  FROM huahai_admin_login;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rolled_back_at',now(),'evidence_preserved',true,
    'projection_and_audit_preserved',true,'admin_login_disabled',true)
WHERE migration_key='014_admin_ingest_scope_projection';
COMMIT;
