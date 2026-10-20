\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DROP FUNCTION IF EXISTS admin_rpc.onboard_admin_user(TEXT,TEXT,TEXT,TEXT,UUID[],UUID[],TEXT,TIMESTAMPTZ,JSONB);
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now()
WHERE migration_key='028_unified_user_onboarding';
COMMIT;
