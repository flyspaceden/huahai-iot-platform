\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='015_admin_password_change' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '015_admin_password_change:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '015 password change contract not installed'; END IF;
END $$;
ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION admin_rpc.change_own_password(
  CHAR,UUID,TEXT,TEXT,TIMESTAMPTZ,JSONB) FROM huahai_admin_login;
REVOKE UPDATE(password_hash,password_changed_at,updated_at,version)
  ON TABLE iam.admin_users FROM huahai_admin_rpc_owner;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rolled_back_at',now(),'evidence_preserved',true,
    'password_state_preserved',true,'admin_login_disabled',true)
WHERE migration_key='015_admin_password_change';
COMMIT;
