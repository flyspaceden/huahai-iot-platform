\set ON_ERROR_STOP on

-- Evidence-preserving rollback. Safe targeted RLS policies, indexes, the
-- derived rejection summary, and its trigger remain installed.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='013_admin_operations_bounded' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '013_admin_operations_bounded:v1:2026-09-03','sha256'),'hex'))
    THEN RAISE EXCEPTION '013 bounded operations contract not installed'; END IF;
END $$;

ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION admin_rpc.operations_bounded_contract_status()
  FROM huahai_admin_login;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',
  last_verified_at=now(),details=details||jsonb_build_object(
    'rolled_back_at',now(),'evidence_preserved',true,
    'summary_and_indexes_preserved',true,'admin_login_disabled',true)
WHERE migration_key='013_admin_operations_bounded';

COMMIT;
