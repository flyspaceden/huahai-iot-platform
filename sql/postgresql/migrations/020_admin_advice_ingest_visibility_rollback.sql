\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='020_admin_advice_ingest_visibility'
      AND status IN ('APPLIED','ROLLED_BACK_PRESERVED')
      AND contract_checksum=encode(public.digest(
        '020_admin_advice_ingest_visibility:v1:2026-09-05','sha256'),'hex')) THEN
    RAISE EXCEPTION '020 advice ingest visibility contract not installed';
  END IF;
END $$;
-- Removing this policy deliberately restores fail-closed evidence visibility.
-- No data, existing policy, function, role, or table privilege is changed.
DROP POLICY IF EXISTS admin_advice_ingest_trigger_scope ON iot.ingest_messages;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rolled_back_at',now(),'data_preserved',true)
WHERE migration_key='020_admin_advice_ingest_visibility';
COMMIT;
