\set ON_ERROR_STOP on
-- Explicit user requirement: concurrent batches at one station, one batch in several ponds.
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='027_multi_active_aquaculture_batches' AND contract_checksum<>encode(public.digest('027_multi_active_aquaculture_batches:v1:2026-10-09','sha256'),'hex')) THEN RAISE EXCEPTION '027 checksum mismatch'; END IF;
END $$;
DROP INDEX IF EXISTS iot.production_batches_one_active_station_uq;
CREATE INDEX IF NOT EXISTS production_batches_active_station_idx ON iot.production_batches(station_id,batch_id) WHERE status='ACTIVE';
CREATE OR REPLACE FUNCTION admin_rpc.transition_batch(
  identifier TEXT, expected_version BIGINT, target_status TEXT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE row_value iot.production_batches%ROWTYPE;
DECLARE before_value JSONB; DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  actor := iam.require_capability('batch.transition');
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO row_value FROM iot.production_batches
  WHERE batch_id::text = identifier OR batch_code = identifier
  ORDER BY (batch_code = identifier) DESC LIMIT 1 FOR UPDATE;
  IF row_value.batch_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF row_value.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF row_value.status = 'ACTIVE' AND target_status = 'CANCELLED'
    THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_CANCEL_CHANGE_REQUEST_REQUIRED'; END IF;
  IF NOT ((row_value.status = 'PLANNED' AND target_status IN ('ACTIVE', 'CANCELLED'))
       OR (row_value.status = 'ACTIVE' AND target_status = 'COMPLETED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID';
  END IF;
  IF target_status = 'ACTIVE' THEN
    IF NOT EXISTS (SELECT 1 FROM iot.stations
      WHERE station_id = row_value.station_id AND status = 'ACTIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:BATCH_ACTIVE_STATION_REQUIRED';
    END IF;

  END IF;
  IF target_status='ACTIVE' AND EXISTS(SELECT 1 FROM iot.production_batches b WHERE b.station_id=row_value.station_id AND b.status='ACTIVE' AND b.batch_id<>row_value.batch_id)
   AND EXISTS(SELECT 1 FROM iot.sensors sensor JOIN iot.gateways g USING(gateway_id) WHERE g.station_id=row_value.station_id AND sensor.status='ACTIVE' AND sensor.metric_code/100 IN(422,423,424)) THEN
    RAISE EXCEPTION 'HUAI_REASON:BATCH_SCOPED_DEVICE_BINDING_REQUIRED';
  END IF;
  before_value := admin_rpc.batch_json(row_value);
  UPDATE iot.production_batches SET status = target_status
  WHERE batch_id = row_value.batch_id RETURNING * INTO row_value;
  result := admin_rpc.batch_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'production_batch',
    row_value.batch_id::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;
ALTER FUNCTION admin_rpc.transition_batch(text,bigint,text,jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.transition_batch(text,bigint,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.transition_batch(text,bigint,text,jsonb) TO huahai_admin_login;
GRANT USAGE ON SCHEMA service_rpc TO huahai_admin_rpc_owner;
CREATE OR REPLACE FUNCTION admin_rpc.real_case_contract_ready() RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
 SELECT to_regprocedure('admin_rpc.pond_case_profiles(uuid)') IS NOT NULL
 AND to_regprocedure('admin_rpc.pond_case_pause(uuid,uuid,bigint,jsonb)') IS NOT NULL
 AND to_regprocedure('service_rpc.pond_case_commit(uuid,bigint,bigint,jsonb)') IS NOT NULL
 AND to_regclass('iot.production_batches_one_active_station_uq') IS NULL
 AND EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='026_real_pond_case_chain' AND status='APPLIED' AND contract_checksum=encode(public.digest('026_real_pond_case_chain:v1:2026-10-09','sha256'),'hex'))
 AND EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='027_multi_active_aquaculture_batches' AND status='APPLIED' AND contract_checksum=encode(public.digest('027_multi_active_aquaculture_batches:v1:2026-10-09','sha256'),'hex'))
$$;
ALTER FUNCTION admin_rpc.real_case_contract_ready() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.real_case_contract_ready() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.real_case_contract_ready() TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('027_multi_active_aquaculture_batches',encode(public.digest('027_multi_active_aquaculture_batches:v1:2026-10-09','sha256'),'hex'),'APPLIED',now(),now(),'{"multiple_active_batches":true,"no_historical_reassignment":true}')
ON CONFLICT(migration_key) DO UPDATE SET last_verified_at=now() WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
