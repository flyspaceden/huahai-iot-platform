\set ON_ERROR_STOP on
BEGIN;
-- Remove entrypoints but preserve persisted records for audit/recovery.
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_cached(UUID,TEXT,JSONB);
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_require_manager();
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_unit(UUID);
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_snapshot(UUID);
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_write(UUID,TEXT,BIGINT,JSONB,JSONB,JSONB);
-- Keep the narrow status function so startup can distinguish a preserved rollback.
DROP FUNCTION IF EXISTS iot.aquaculture_public_snapshot(TEXT);
REVOKE ALL ON iot.aquaculture_units,iot.aquaculture_rule_versions,iot.aquaculture_runs FROM huahai_admin_data_rpc_owner;
REVOKE ALL ON iot.aquaculture_units FROM huahai_aquaculture_public_owner;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now() WHERE migration_key='021_aquaculture_alerts';
COMMIT;
