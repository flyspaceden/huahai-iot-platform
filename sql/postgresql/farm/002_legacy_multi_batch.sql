-- Additive local candidate. Legacy stations retain their single-active-batch guard.
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE iot.production_batches ADD COLUMN farm_managed boolean NOT NULL DEFAULT false;
DROP INDEX iot.production_batches_one_active_station_uq;
CREATE UNIQUE INDEX production_batches_one_active_station_uq
 ON iot.production_batches(station_id) WHERE status='ACTIVE' AND NOT farm_managed;
CREATE OR REPLACE FUNCTION iot.enforce_batch_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.farm_managed THEN
    IF current_user <> 'huahai_farm_runtime'
       OR nullif(current_setting('farm.actor_id',true),'') IS NULL
       OR NOT EXISTS (SELECT 1 FROM iot.stations s WHERE s.station_id=NEW.station_id
         AND s.organization_id::text=current_setting('farm.organization_id',true) AND s.status='ACTIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID';
    END IF;
    IF TG_OP='INSERT' THEN
      IF NEW.status<>'ACTIVE' THEN RAISE EXCEPTION 'farm batches begin ACTIVE'; END IF;
      RETURN NEW;
    END IF;
    IF NOT OLD.farm_managed OR
       (to_jsonb(NEW)-ARRAY['status','end_date','updated_at','version']) IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['status','end_date','updated_at','version']) THEN
      RAISE EXCEPTION 'farm batch identity is immutable';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
      SELECT 1 FROM farm.batch_profiles p JOIN farm.batch_lifecycle_events e
        ON e.lifecycle_event_id=p.last_lifecycle_event_id AND e.batch_id=p.batch_id
      JOIN farm.record_revisions r ON r.revision_id=e.trigger_revision_id
      WHERE p.batch_id=NEW.batch_id AND p.organization_id::text=current_setting('farm.organization_id',true)
        AND r.submitted_by::text=current_setting('farm.actor_id',true)
        AND ((OLD.status='ACTIVE' AND NEW.status='COMPLETED' AND e.action='AUTO_COMPLETE')
          OR (OLD.status='COMPLETED' AND NEW.status='ACTIVE' AND e.action='AUTO_REOPEN')
          OR (OLD.status IN ('ACTIVE','COMPLETED') AND NEW.status='CANCELLED' AND e.action='AUTO_CANCEL'))
    ) THEN RAISE EXCEPTION 'farm lifecycle evidence is required'; END IF;
    RETURN NEW;
  END IF;
  IF TG_OP='UPDATE' AND OLD.farm_managed THEN
    RAISE EXCEPTION 'farm ownership is immutable';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PLANNED' THEN
      RAISE EXCEPTION 'production batch initial status must be PLANNED';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status <> 'PLANNED' AND (
    NEW.station_id IS DISTINCT FROM OLD.station_id
    OR NEW.batch_code IS DISTINCT FROM OLD.batch_code
    OR NEW.species IS DISTINCT FROM OLD.species
    OR NEW.start_date IS DISTINCT FROM OLD.start_date
  ) THEN
    RAISE EXCEPTION 'active or terminal batch identity is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'PLANNED' AND NEW.status IN ('ACTIVE', 'CANCELLED')) OR
    (OLD.status = 'ACTIVE' AND NEW.status IN ('COMPLETED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid production batch transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.stations
    WHERE station_id = NEW.station_id AND status = 'ACTIVE'
  ) THEN
    RAISE EXCEPTION 'ACTIVE batch requires ACTIVE station';
  END IF;
  IF OLD.status IN ('COMPLETED', 'CANCELLED') AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal production batch is immutable';
  END IF;
  RETURN NEW;
END
$$;

CREATE FUNCTION farm.require_batch_profile() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.farm_managed AND NOT EXISTS(SELECT 1 FROM farm.batch_profiles p
   WHERE p.batch_id=NEW.batch_id AND p.station_id=NEW.station_id
     AND p.organization_id::text=current_setting('farm.organization_id',true)) THEN
   RAISE EXCEPTION 'farm batch requires a matching profile in the same transaction';
 END IF;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION farm.require_batch_profile() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER farm_batch_profile_guard AFTER INSERT ON iot.production_batches
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION farm.require_batch_profile();
CREATE OR REPLACE FUNCTION admin_rpc.batch_json(row_value iot.production_batches)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'batch_id', row_value.batch_id, 'station_id', row_value.station_id,
    'batch_code', row_value.batch_code, 'commodity', row_value.species,
    'planned_started_at', row_value.traceability #>> '{admin_phase3,planned_started_at}',
    'status', row_value.status, 'source_type', CASE WHEN row_value.farm_managed THEN 'MANUAL' ELSE 'ADMIN_MANAGED' END,
    'farm_managed', row_value.farm_managed, 'version', row_value.version
  )
$$;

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
  IF row_value.farm_managed THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_FARM_WORKFLOW_REQUIRED'; END IF;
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
    IF EXISTS (SELECT 1 FROM iot.production_batches AS other
      WHERE other.station_id = row_value.station_id AND other.status = 'ACTIVE'
        AND other.batch_id <> row_value.batch_id AND NOT other.farm_managed) THEN
      RAISE EXCEPTION 'HUAI_REASON:BATCH_ACTIVE_STATION_CONFLICT';
    END IF;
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
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_ACTIVE_STATION_CONFLICT';
END
$$;

COMMIT;
