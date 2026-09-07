\set ON_ERROR_STOP on
BEGIN;
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_real_get(UUID);
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_real_snapshot(UUID);
DROP FUNCTION IF EXISTS admin_rpc.aquaculture_real_write(UUID,UUID,JSONB,BIGINT,JSONB);
REVOKE ALL ON iot.aquaculture_live_configs,iot.aquaculture_live_config_revisions FROM huahai_admin_data_rpc_owner;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now() WHERE migration_key='022_aquaculture_live_configs';
COMMIT;
