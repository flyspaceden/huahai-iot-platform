\set ON_ERROR_STOP on

-- Bounded manual discard for sensor-template drafts.
--
-- Discard is a state transition (DRAFT -> REJECTED), never row removal.  The
-- evidence/source rows and the idempotency/audit history remain queryable.
-- Published drafts are terminal and cannot be discarded.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_template_drafts') IS NULL
     OR to_regclass('iot.sensor_template_evidence') IS NULL
     OR to_regclass('iot.sensor_template_writes') IS NULL
     OR to_regprocedure('iam.require_capability(text)') IS NULL
     OR to_regprocedure('iam.capability_allows(uuid,uuid)') IS NULL
     OR to_regprocedure('admin_rpc.write_success_audit(uuid,jsonb,text,text,jsonb,jsonb)') IS NULL THEN
    RAISE EXCEPTION '015_draft_discard requires 002_template_catalog';
  END IF;
END
$$;

-- The 002 trigger allowed only DRAFT -> DRAFT and DRAFT -> PUBLISHED.  Keep
-- all source/body fields and publication metadata immutable for the new
-- terminal transition, while retaining the existing publication guard.
CREATE OR REPLACE FUNCTION iot.reject_sensor_template_draft_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.draft_id IS DISTINCT FROM OLD.draft_id
     OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
     OR NEW.template_id IS DISTINCT FROM OLD.template_id
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'sensor template draft identity is immutable';
  END IF;
  IF OLD.status = 'DRAFT' AND NEW.status = 'DRAFT' THEN
    IF NEW.revision <> OLD.revision + 1
       OR NEW.published_version IS NOT NULL
       OR NEW.published_at IS NOT NULL
       OR NEW.published_by IS NOT NULL THEN
      RAISE EXCEPTION 'sensor template draft has an invalid edit transition';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'DRAFT' AND NEW.status = 'REJECTED' THEN
    IF NEW.revision <> OLD.revision + 1
       OR NEW.manufacturer IS DISTINCT FROM OLD.manufacturer
       OR NEW.model_name IS DISTINCT FROM OLD.model_name
       OR NEW.hardware_revision IS DISTINCT FROM OLD.hardware_revision
       OR NEW.protocol_type IS DISTINCT FROM OLD.protocol_type
       OR NEW.source_ref IS DISTINCT FROM OLD.source_ref
       OR NEW.description IS DISTINCT FROM OLD.description
       OR NEW.candidate IS DISTINCT FROM OLD.candidate
       OR NEW.unresolved_issues IS DISTINCT FROM OLD.unresolved_issues
       OR NEW.sample_frames IS DISTINCT FROM OLD.sample_frames
       OR NEW.published_version IS NOT NULL
       OR NEW.published_at IS NOT NULL
       OR NEW.published_by IS NOT NULL THEN
      RAISE EXCEPTION 'sensor template draft has an invalid discard transition';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'DRAFT' AND NEW.status = 'PUBLISHED' THEN
    IF NEW.revision <> OLD.revision + 1
       OR NEW.published_version IS NULL
       OR NEW.published_at IS NULL
       OR NEW.published_by IS NULL THEN
      RAISE EXCEPTION 'sensor template draft has an invalid publication transition';
    END IF;
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'sensor template draft has an invalid terminal transition';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_discard(
  target_draft UUID, expected_revision BIGINT, confirmation BOOLEAN,
  key_hash_value TEXT, request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; draft iot.sensor_template_drafts%ROWTYPE;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB; before_value JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_draft IS NULL OR expected_revision IS NULL OR expected_revision <= 0
     OR confirmation IS DISTINCT FROM true OR trace IS NULL
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_DISCARD_REQUEST_INVALID';
  END IF;

  -- Serialize retries for one actor/key before reading the immutable result.
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73240));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_template_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::char(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;

  SELECT * INTO draft
  FROM iot.sensor_template_drafts
  WHERE draft_id = target_draft
  FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(draft.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF draft.status <> 'DRAFT' THEN
    RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_DRAFT_NOT_DISCARDABLE';
  END IF;
  IF draft.revision <> expected_revision THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
  END IF;

  before_value := admin_rpc.sensor_template_draft_json(draft.draft_id);
  UPDATE iot.sensor_template_drafts
  SET status = 'REJECTED', revision = draft.revision + 1
  WHERE draft_id = draft.draft_id;
  result := admin_rpc.sensor_template_draft_json(draft.draft_id);
  INSERT INTO iot.sensor_template_writes (
    actor_id, organization_id, key_hash, request_hash, result
  ) VALUES (
    actor, draft.organization_id, key_hash_value::char(64), request_hash_value::char(64), result
  );
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.template.draft.discard',
      'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(),
        'organization_id', draft.organization_id,
        'reason_code', 'SENSOR_TEMPLATE_DRAFT_DISCARDED'
      )
    ),
    'sensor_template_draft', draft.draft_id::text, before_value, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

ALTER FUNCTION admin_rpc.sensor_template_draft_discard(UUID,BIGINT,BOOLEAN,TEXT,TEXT,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION
  admin_rpc.sensor_template_draft_discard(UUID,BIGINT,BOOLEAN,TEXT,TEXT,UUID)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_template_draft_discard(UUID,BIGINT,BOOLEAN,TEXT,TEXT,UUID)
  TO huahai_admin_login;

COMMIT;
