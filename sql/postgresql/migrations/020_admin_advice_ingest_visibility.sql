\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

-- Restore only authenticated, tenant-scoped message visibility for the
-- existing SECURITY DEFINER evidence guards. No login grants or write policy.
DO $$
DECLARE prerequisite TEXT;
BEGIN
  FOREACH prerequisite IN ARRAY ARRAY[
    '013_admin_operations_bounded','014_admin_ingest_scope_projection','015_admin_password_change'
  ] LOOP
    IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
      WHERE migration_key=prerequisite AND status='APPLIED'
        AND contract_checksum=encode(public.digest(prerequisite||':v1:2026-09-03','sha256'),'hex')) THEN
      RAISE EXCEPTION '020 requires exact APPLIED prerequisite: %', prerequisite;
    END IF;
  END LOOP;
  IF to_regprocedure('iam.capability_allows_gateway(uuid)') IS NULL THEN
    RAISE EXCEPTION '020 requires gateway capability helper';
  END IF;
  IF NOT EXISTS(SELECT 1 FROM pg_class WHERE oid='iot.ingest_messages'::regclass
      AND relrowsecurity AND relforcerowsecurity) THEN
    RAISE EXCEPTION '020 requires FORCE RLS on ingest_messages';
  END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='020_admin_advice_ingest_visibility'
      AND contract_checksum<>encode(public.digest(
        '020_admin_advice_ingest_visibility:v1:2026-09-05','sha256'),'hex')) THEN
    RAISE EXCEPTION '020_admin_advice_ingest_visibility checksum mismatch';
  END IF;
END $$;

DROP POLICY IF EXISTS admin_advice_ingest_trigger_scope ON iot.ingest_messages;
CREATE POLICY admin_advice_ingest_trigger_scope ON iot.ingest_messages
  FOR SELECT TO huahai_admin_rpc_owner
  USING (gateway_id IS NOT NULL AND iam.capability_allows_gateway(gateway_id));

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,
  applied_at,last_verified_at,details)
VALUES('020_admin_advice_ingest_visibility',encode(public.digest(
  '020_admin_advice_ingest_visibility:v1:2026-09-05','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('read_only_policy',true,
    'requires_transaction_capability',true,'no_device_dispatch',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details
WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
