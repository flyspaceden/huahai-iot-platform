\set ON_ERROR_STOP on

-- Evidence-preserving rollback: disable the administration LOGIN and revoke
-- the Phase 6 read surface. Inbox and rejection evidence, RLS, and service
-- ingestion policies remain intact.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='010_admin_operations_readonly' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '010_admin_operations_readonly:v1:2026-09-03','sha256'),'hex'))
    THEN RAISE EXCEPTION '010 rollback requires exact APPLIED contract'; END IF;
END $$;

ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION
  admin_rpc.page_ingest_messages(UUID,UUID,TEXT,TIMESTAMPTZ,UUID,INTEGER),
  admin_rpc.page_ingest_rejections(TEXT,TIMESTAMPTZ,TEXT,INTEGER),
  admin_rpc.postgres_operations_health(TIMESTAMPTZ),
  admin_rpc.operations_readonly_contract_status()
FROM huahai_admin_login;

UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rolled_back_at',now(),
    'evidence_preserved',true,'admin_login_disabled',true)
WHERE migration_key='010_admin_operations_readonly';

COMMIT;
