\set ON_ERROR_STOP on

-- Bounded multi-photo source batches.  006 remains the single-document
-- contract; this additive migration adds ordered PNG/JPEG membership and a
-- single extraction job whose first document is retained as the legacy job
-- anchor.  No PDF/DOCX parser, provider, or publication path is introduced.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_documents') IS NULL
     OR to_regclass('iot.sensor_document_evidence') IS NULL
     OR to_regclass('iot.sensor_extraction_jobs') IS NULL
     OR to_regprocedure('iam.require_capability(text)') IS NULL
     OR to_regprocedure('iam.capability_allows(uuid,uuid)') IS NULL THEN
    RAISE EXCEPTION '012_sensor_document_batches requires 006_sensor_documents';
  END IF;
END $$;

CREATE TABLE iot.sensor_document_batches (
  batch_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  template_id TEXT NOT NULL CHECK (template_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  hardware_revision TEXT CHECK (
    hardware_revision IS NULL OR octet_length(hardware_revision) <= 128
  ),
  item_count INTEGER NOT NULL CHECK (item_count BETWEEN 2 AND 8),
  total_bytes BIGINT NOT NULL CHECK (total_bytes BETWEEN 1 AND 8388608),
  revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  original_request_actor UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (batch_id, organization_id)
);

CREATE TABLE iot.sensor_document_batch_items (
  batch_id UUID NOT NULL,
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  document_id UUID NOT NULL,
  page_index INTEGER NOT NULL CHECK (page_index BETWEEN 1 AND 8),
  original_filename TEXT NOT NULL CHECK (
    btrim(original_filename) <> '' AND octet_length(original_filename) <= 255
    AND original_filename NOT IN ('.', '..')
    AND original_filename !~ '[/\\[:cntrl:]]'
    AND position(chr(8234) IN original_filename) = 0
    AND position(chr(8235) IN original_filename) = 0
    AND position(chr(8236) IN original_filename) = 0
    AND position(chr(8237) IN original_filename) = 0
    AND position(chr(8238) IN original_filename) = 0
    AND position(chr(8294) IN original_filename) = 0
    AND position(chr(8295) IN original_filename) = 0
    AND position(chr(8296) IN original_filename) = 0
    AND position(chr(8297) IN original_filename) = 0
  ),
  media_type TEXT NOT NULL CHECK (media_type IN ('image/png', 'image/jpeg')),
  size_bytes BIGINT NOT NULL CHECK (size_bytes BETWEEN 1 AND 8388608),
  sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (batch_id, page_index),
  UNIQUE (batch_id, document_id),
  FOREIGN KEY (batch_id, organization_id)
    REFERENCES iot.sensor_document_batches(batch_id, organization_id),
  FOREIGN KEY (document_id, organization_id)
    REFERENCES iot.sensor_documents(document_id, organization_id)
);

CREATE INDEX sensor_document_batch_items_document_idx
  ON iot.sensor_document_batch_items (document_id);
CREATE INDEX sensor_document_batches_scope_idx
  ON iot.sensor_document_batches (organization_id, created_at DESC, batch_id);

ALTER TABLE iot.sensor_extraction_jobs
  ADD COLUMN batch_id UUID;
ALTER TABLE iot.sensor_extraction_jobs
  ADD CONSTRAINT sensor_extraction_job_batch_fk
  FOREIGN KEY (batch_id, organization_id)
  REFERENCES iot.sensor_document_batches(batch_id, organization_id);
ALTER TABLE iot.sensor_extraction_jobs
  ADD COLUMN IF NOT EXISTS provider_model TEXT CHECK (
    provider_model IS NULL OR provider_model ~ '^[A-Za-z0-9_.:-]{1,128}$'
  );
CREATE INDEX sensor_extraction_jobs_batch_idx
  ON iot.sensor_extraction_jobs (batch_id, created_at DESC)
  WHERE batch_id IS NOT NULL;

CREATE OR REPLACE FUNCTION iot.sensor_document_batch_immutable()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION 'sensor document batch identity and membership are immutable';
END
$$;
DROP TRIGGER IF EXISTS sensor_document_batch_no_update_delete
  ON iot.sensor_document_batches;
CREATE TRIGGER sensor_document_batch_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_document_batches
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_document_batch_immutable();
DROP TRIGGER IF EXISTS sensor_document_batch_item_no_update_delete
  ON iot.sensor_document_batch_items;
CREATE TRIGGER sensor_document_batch_item_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_document_batch_items
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_document_batch_immutable();

CREATE OR REPLACE FUNCTION iot.sensor_extraction_job_batch_immutable()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.batch_id IS DISTINCT FROM OLD.batch_id THEN
    RAISE EXCEPTION 'sensor extraction job batch identity is immutable';
  END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS sensor_extraction_job_batch_identity_guard
  ON iot.sensor_extraction_jobs;
CREATE TRIGGER sensor_extraction_job_batch_identity_guard
  BEFORE UPDATE ON iot.sensor_extraction_jobs
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_extraction_job_batch_immutable();

ALTER TABLE iot.sensor_document_batches OWNER TO huahai_admin_data_rpc_owner;
ALTER TABLE iot.sensor_document_batch_items OWNER TO huahai_admin_data_rpc_owner;
ALTER TABLE iot.sensor_document_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_document_batches FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_document_batch_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_document_batch_items FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.sensor_document_batches, iot.sensor_document_batch_items
  FROM PUBLIC, huahai_admin_login;
CREATE POLICY sensor_document_batch_scope ON iot.sensor_document_batches
  TO huahai_admin_data_rpc_owner
  USING (iam.capability_allows(organization_id, NULL))
  WITH CHECK (iam.capability_allows(organization_id, NULL));
CREATE POLICY sensor_document_batch_item_scope ON iot.sensor_document_batch_items
  TO huahai_admin_data_rpc_owner
  USING (iam.capability_allows(organization_id, NULL))
  WITH CHECK (iam.capability_allows(organization_id, NULL));
CREATE POLICY sensor_document_batch_worker_scope ON iot.sensor_document_batches
  TO huahai_sensor_document_rpc_owner USING(true) WITH CHECK(true);
CREATE POLICY sensor_document_batch_item_worker_scope ON iot.sensor_document_batch_items
  TO huahai_sensor_document_rpc_owner USING(true) WITH CHECK(true);
GRANT SELECT, INSERT ON iot.sensor_document_batches TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON iot.sensor_document_batch_items TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.sensor_document_batches, iot.sensor_document_batch_items
  TO huahai_sensor_document_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_job_json(target_job UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, iot
AS $$
  SELECT jsonb_build_object(
    'job_id', job.job_id,
    'document_id', job.document_id,
    'batch_id', job.batch_id,
    'organization_id', job.organization_id,
    'expected_document_revision', job.expected_document_revision,
    'requested_by', job.requested_by,
    'status', job.status,
    'attempts', job.attempts,
    'max_attempts', job.max_attempts,
    'lease_until', job.lease_until,
    'worker_id', job.worker_id,
    'provider_code', job.provider_code,
    'provider_attempt_started_at', job.provider_attempt_started_at,
    'provider_attempt_started', job.provider_attempt_started_at IS NOT NULL,
    'provider_model', job.provider_model,
    'error_code', job.error_code,
    'draft_payload', job.draft_payload,
    'draft_id', job.draft_id,
    'revision', job.revision,
    'created_at', job.created_at,
    'updated_at', job.updated_at
  )
  FROM iot.sensor_extraction_jobs AS job
  WHERE job.job_id = target_job
$$;
ALTER FUNCTION admin_rpc.sensor_extraction_job_json(UUID)
  OWNER TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION service_rpc.sensor_extraction_worker_job_json(target_job UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
  SELECT jsonb_build_object(
    'job_id', job.job_id,
    'document_id', job.document_id,
    'batch_id', job.batch_id,
    'organization_id', job.organization_id,
    'expected_document_revision', job.expected_document_revision,
    'requested_by', job.requested_by,
    'status', job.status,
    'attempts', job.attempts,
    'max_attempts', job.max_attempts,
    'lease_until', job.lease_until,
    'lease_token', job.lease_token,
    'worker_id', job.worker_id,
    'provider_code', job.provider_code,
    'provider_attempt_started_at', job.provider_attempt_started_at,
    'provider_attempt_started', job.provider_attempt_started_at IS NOT NULL,
    'provider_model', job.provider_model,
    'error_code', job.error_code,
    'draft_payload', job.draft_payload,
    'draft_id', job.draft_id,
    'revision', job.revision,
    'created_at', job.created_at,
    'updated_at', job.updated_at
  )
  FROM iot.sensor_extraction_jobs AS job
  WHERE job.job_id = target_job
$$;
ALTER FUNCTION service_rpc.sensor_extraction_worker_job_json(UUID)
  OWNER TO huahai_sensor_document_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_batch_json(target_batch UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iot
AS $$
  SELECT jsonb_build_object(
    'batch_id', batch.batch_id,
    'organization_id', batch.organization_id,
    'template_id', batch.template_id,
    'hardware_revision', batch.hardware_revision,
    'item_count', batch.item_count,
    'total_bytes', batch.total_bytes,
    'revision', batch.revision,
    'created_by', batch.created_by,
    'original_request_actor', batch.original_request_actor,
    'latest_job_id', (
      SELECT job.job_id FROM iot.sensor_extraction_jobs AS job
      WHERE job.batch_id = batch.batch_id
      ORDER BY job.created_at DESC, job.job_id DESC LIMIT 1
    ),
    'created_at', batch.created_at,
    'updated_at', batch.updated_at,
    'documents', coalesce((
      SELECT jsonb_agg(
        admin_rpc.sensor_document_json(document.document_id)
        || jsonb_build_object('page_index', item.page_index)
        ORDER BY item.page_index)
      FROM iot.sensor_document_batch_items AS item
      JOIN iot.sensor_documents AS document
        ON document.document_id = item.document_id
       AND document.organization_id = item.organization_id
      WHERE item.batch_id = batch.batch_id
    ), '[]'::jsonb)
  )
  FROM iot.sensor_document_batches AS batch
  WHERE batch.batch_id = target_batch
$$;
ALTER FUNCTION admin_rpc.sensor_document_batch_json(UUID)
  OWNER TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_batch_get(target_batch UUID)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.read');
  SELECT organization_id INTO organization_value
  FROM iot.sensor_document_batches WHERE batch_id = target_batch;
  IF organization_value IS NULL OR NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  result := admin_rpc.sensor_document_batch_json(target_batch);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_batch_list(target_organization UUID DEFAULT NULL)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID;
BEGIN
  actor := iam.require_capability('sensor.read');
  IF target_organization IS NOT NULL
     AND NOT iam.capability_allows(target_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN coalesce((
    SELECT jsonb_agg(admin_rpc.sensor_document_batch_json(batch.batch_id)
      ORDER BY batch.created_at DESC, batch.batch_id)
    FROM iot.sensor_document_batches AS batch
    WHERE (target_organization IS NULL OR batch.organization_id = target_organization)
      AND iam.capability_allows(batch.organization_id, NULL)
  ), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_batch_create(
  payload JSONB, key_hash_value TEXT, request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE
  actor UUID;
  organization_value UUID;
  batch_id_value UUID;
  cached JSONB;
  cached_hash CHAR(64);
  result JSONB;
  document_id_value UUID;
  document_id_text TEXT;
  document_ids UUID[] := ARRAY[]::UUID[];
  document_row iot.sensor_documents%ROWTYPE;
  item_count_value INTEGER;
  total_bytes_value BIGINT;
  total_seen BIGINT := 0;
  item_position INTEGER := 0;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF trace IS NULL OR payload IS NULL OR jsonb_typeof(payload) <> 'object'
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$'
     OR payload - ARRAY[
       'organization_id', 'template_id', 'hardware_revision', 'document_ids'
     ] <> '{}'::jsonb THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_REQUEST_INVALID';
  END IF;
  IF payload->>'organization_id' IS NULL
     OR payload->>'organization_id' !~ '^[0-9A-Fa-f-]{32,36}$'
     OR payload->>'template_id' IS NULL
     OR jsonb_typeof(payload->'document_ids') IS DISTINCT FROM 'array'
     OR jsonb_array_length(payload->'document_ids') NOT BETWEEN 2 AND 8 THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_REQUEST_INVALID';
  END IF;
  organization_value := (payload->>'organization_id')::UUID;
  item_count_value := jsonb_array_length(payload->'document_ids');
  IF payload->>'hardware_revision' IS NOT NULL
     AND octet_length(payload->>'hardware_revision') > 128
     OR NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_REQUEST_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::TEXT || ':' || key_hash_value, 73251));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_document_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::CHAR(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::CHAR(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  batch_id_value := gen_random_uuid();
  IF EXISTS (
    SELECT 1 FROM jsonb_array_elements_text(payload->'document_ids') AS item(value)
    GROUP BY item.value HAVING count(*) > 1
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_DOCUMENT_DUPLICATE';
  END IF;
  FOR document_id_text IN
    SELECT value FROM jsonb_array_elements_text(payload->'document_ids')
  LOOP
    item_position := item_position + 1;
    IF document_id_text !~ '^[0-9A-Fa-f-]{36}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_ITEM_INVALID';
    END IF;
    BEGIN
      document_id_value := document_id_text::UUID;
    EXCEPTION WHEN invalid_text_representation THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_ITEM_INVALID';
    END;
    BEGIN
      SELECT * INTO document_row FROM iot.sensor_documents
      WHERE document_id = document_id_value FOR SHARE;
    EXCEPTION WHEN invalid_text_representation THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_ITEM_INVALID';
    END;
    IF NOT FOUND OR document_row.organization_id <> organization_value
       OR document_row.template_id <> payload->>'template_id'
       OR document_row.hardware_revision IS DISTINCT FROM payload->>'hardware_revision'
       OR document_row.media_type NOT IN ('image/png', 'image/jpeg')
       OR document_row.state <> 'READY'
       OR document_row.validation_label <> 'STRUCTURE_VALIDATED_NOT_SCANNED'
       OR document_row.quarantine_reason IS NOT NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_ITEM_INVALID';
    END IF;
    total_seen := total_seen + document_row.size_bytes;
    IF total_seen > 8388608 THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_SIZE_INVALID';
    END IF;
    document_ids := array_append(document_ids, document_row.document_id);
  END LOOP;
  IF item_position <> item_count_value OR total_seen < 1 THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_SIZE_INVALID';
  END IF;
  INSERT INTO iot.sensor_document_batches(
    batch_id, organization_id, template_id, hardware_revision,
    item_count, total_bytes, created_by, original_request_actor
  ) VALUES (
    batch_id_value, organization_value, payload->>'template_id', payload->>'hardware_revision',
    item_count_value, total_seen, actor, actor
  );
  item_position := 0;
  FOREACH document_id_value IN ARRAY document_ids
  LOOP
    item_position := item_position + 1;
    SELECT * INTO document_row FROM iot.sensor_documents
    WHERE document_id = document_id_value FOR SHARE;
    INSERT INTO iot.sensor_document_batch_items(
      batch_id, organization_id, document_id, page_index, original_filename,
      media_type, size_bytes, sha256
    ) VALUES (
      batch_id_value, organization_value, document_row.document_id, item_position,
      document_row.original_filename, document_row.media_type, document_row.size_bytes,
      document_row.sha256
    );
  END LOOP;
  result := admin_rpc.sensor_document_batch_json(batch_id_value);
  INSERT INTO iot.sensor_document_writes(
    actor_id, organization_id, key_hash, request_hash, result
  ) VALUES (
    actor, organization_value, key_hash_value::CHAR(64), request_hash_value::CHAR(64), result
  );
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.document.batch.create',
      'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(),
        'organization_id', organization_value,
        'reason_code', 'SENSOR_DOCUMENT_BATCH_CREATED'
      )
    ),
    'sensor_document_batch', batch_id_value::TEXT, NULL, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_batch_extraction_enqueue(
  target_batch UUID, expected_revision BIGINT, key_hash_value TEXT,
  request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; batch iot.sensor_document_batches%ROWTYPE;
DECLARE first_document UUID; cached JSONB; cached_hash CHAR(64); job_id_value UUID; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_batch IS NULL OR expected_revision IS NULL OR expected_revision <= 0
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$' OR trace IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_EXTRACTION_REQUEST_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::TEXT || ':' || key_hash_value, 73252));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_document_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::CHAR(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::CHAR(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  SELECT * INTO batch FROM iot.sensor_document_batches
  WHERE batch_id = target_batch FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(batch.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF batch.revision <> expected_revision THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
  END IF;
  IF batch.item_count <> (
    SELECT count(*) FROM iot.sensor_document_batch_items WHERE batch_id = target_batch
  ) OR EXISTS (
    SELECT 1 FROM iot.sensor_document_batch_items item
    JOIN iot.sensor_documents document ON document.document_id = item.document_id
    WHERE item.batch_id = target_batch
      AND (document.organization_id <> batch.organization_id
        OR document.template_id <> batch.template_id
        OR document.hardware_revision IS DISTINCT FROM batch.hardware_revision
        OR document.state <> 'READY'
        OR document.sha256 <> item.sha256
        OR document.size_bytes <> item.size_bytes)
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_CONTENT_INVALID';
  END IF;
  SELECT document_id INTO first_document
  FROM iot.sensor_document_batch_items
  WHERE batch_id = target_batch AND page_index = 1;
  IF first_document IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_CONTENT_INVALID';
  END IF;
  job_id_value := gen_random_uuid();
  INSERT INTO iot.sensor_extraction_jobs(
    job_id, document_id, batch_id, organization_id,
    expected_document_revision, requested_by
  ) VALUES (
    job_id_value, first_document, target_batch, batch.organization_id, 1, actor
  );
  result := admin_rpc.sensor_extraction_job_json(job_id_value);
  INSERT INTO iot.sensor_document_writes(
    actor_id, organization_id, key_hash, request_hash, result
  ) VALUES (
    actor, batch.organization_id, key_hash_value::CHAR(64), request_hash_value::CHAR(64), result
  );
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.document.batch.extract.enqueue',
      'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(),
        'organization_id', batch.organization_id,
        'reason_code', 'SENSOR_DOCUMENT_BATCH_EXTRACTION_QUEUED'
      )
    ),
    'sensor_extraction_job', job_id_value::TEXT, NULL, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_batch(
  target_job UUID, target_attempt INTEGER, target_lease UUID
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
DECLARE batch iot.sensor_document_batches%ROWTYPE;
DECLARE documents JSONB; contents JSONB;
BEGIN
  IF target_job IS NULL OR target_attempt IS NULL OR target_attempt < 1
     OR target_attempt > 5 OR target_lease IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  SELECT * INTO job FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job AND candidate.status = 'RUNNING'
    AND candidate.attempts = target_attempt AND candidate.lease_token = target_lease
    AND candidate.lease_until IS NOT NULL AND candidate.lease_until > clock_timestamp()
    AND candidate.batch_id IS NOT NULL
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID'; END IF;
  SELECT * INTO batch FROM iot.sensor_document_batches
  WHERE batch_id = job.batch_id;
  IF NOT FOUND OR batch.organization_id <> job.organization_id THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_CONTENT_INVALID';
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'document_id', document.document_id,
    'organization_id', document.organization_id,
    'template_id', document.template_id,
    'hardware_revision', document.hardware_revision,
    'original_filename', document.original_filename,
    'media_type', document.media_type,
    'size_bytes', document.size_bytes,
    'sha256', document.sha256,
    'state', document.state,
    'quarantine_reason', document.quarantine_reason,
    'validation_label', document.validation_label,
    'revision', document.revision,
    'uploaded_by', document.uploaded_by,
    'original_request_actor', document.original_request_actor,
    'page_index', item.page_index,
    'created_at', document.created_at,
    'updated_at', document.updated_at,
    'evidence', '[]'::jsonb
  ) ORDER BY item.page_index), '[]'::jsonb),
  jsonb_agg(replace(replace(encode(document.content, 'base64'), E'\n', ''), E'\r', '')
    ORDER BY item.page_index)
  INTO documents, contents
  FROM iot.sensor_document_batch_items AS item
  JOIN iot.sensor_documents AS document
    ON document.document_id = item.document_id
   AND document.organization_id = item.organization_id
  WHERE item.batch_id = batch.batch_id
    AND document.state = 'READY'
    AND document.sha256 = item.sha256
    AND document.size_bytes = item.size_bytes;
  IF jsonb_array_length(documents) <> batch.item_count
     OR jsonb_array_length(contents) <> batch.item_count THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_BATCH_CONTENT_INVALID';
  END IF;
  RETURN jsonb_build_object(
    'batch', jsonb_build_object(
      'batch_id', batch.batch_id,
      'organization_id', batch.organization_id,
      'template_id', batch.template_id,
      'hardware_revision', batch.hardware_revision,
      'item_count', batch.item_count,
      'total_bytes', batch.total_bytes,
      'revision', batch.revision,
      'created_by', batch.created_by,
      'original_request_actor', batch.original_request_actor,
      'documents', documents,
      'created_at', batch.created_at,
      'updated_at', batch.updated_at
    ),
    'documents', documents,
    'contents_base64', contents
  );
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_mark_provider(
  target_job UUID, target_attempt INTEGER, target_lease UUID,
  provider_code_value TEXT, provider_model_value TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
BEGIN
  IF target_job IS NULL OR target_attempt IS NULL OR target_attempt < 1
     OR target_attempt > 5 OR target_lease IS NULL
     OR provider_code_value IS NULL
     OR provider_code_value !~ '^[A-Za-z0-9_.:-]{1,64}$'
     OR provider_model_value IS NOT NULL
        AND provider_model_value !~ '^[A-Za-z0-9_.:-]{1,128}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_PROVIDER_CONTEXT_INVALID';
  END IF;
  SELECT * INTO job FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job AND candidate.status = 'RUNNING'
    AND candidate.attempts = target_attempt AND candidate.lease_token = target_lease
    AND candidate.lease_until IS NOT NULL AND candidate.lease_until > clock_timestamp()
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID'; END IF;
  IF job.provider_attempt_started_at IS NOT NULL THEN
    IF job.provider_code IS NOT DISTINCT FROM provider_code_value
       AND job.provider_model IS NOT DISTINCT FROM provider_model_value THEN
      RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_PROVIDER_CONTEXT_CONFLICT';
  END IF;
  UPDATE iot.sensor_extraction_jobs
  SET provider_code = provider_code_value,
      provider_model = provider_model_value,
      provider_attempt_started_at = clock_timestamp(),
      updated_at = clock_timestamp(),
      revision = job.revision + 1
  WHERE job_id = target_job;
  RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_batch_complete(
  target_job UUID, target_attempt INTEGER, target_lease UUID,
  draft_payload_value JSONB, provider_code_value TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
DECLARE batch iot.sensor_document_batches%ROWTYPE;
BEGIN
  IF target_job IS NULL OR target_attempt IS NULL OR target_attempt < 1
     OR target_attempt > 5 OR target_lease IS NULL
     OR draft_payload_value IS NULL OR jsonb_typeof(draft_payload_value) <> 'object'
     OR octet_length(draft_payload_value::text) > 65536
     OR provider_code_value IS NOT NULL
        AND provider_code_value !~ '^[A-Za-z0-9_.:-]{1,64}$'
     OR draft_payload_value - ARRAY[
       'organization_id', 'template_id', 'manufacturer', 'model_name',
       'hardware_revision', 'protocol', 'source_ref', 'description',
       'candidate', 'evidence', 'unresolved_issues', 'sample_frames'
     ] <> '{}'::jsonb
     OR draft_payload_value->>'organization_id' IS NULL
     OR draft_payload_value->>'template_id' IS NULL
     OR draft_payload_value->>'source_ref' IS NULL
     OR draft_payload_value->>'protocol' IS DISTINCT FROM 'MODBUS_RTU'
     OR jsonb_typeof(draft_payload_value->'evidence') IS DISTINCT FROM 'array'
     OR jsonb_array_length(draft_payload_value->'evidence') > 64
     OR draft_payload_value ? 'candidate'
        AND draft_payload_value->'candidate' IS NOT NULL
        AND jsonb_typeof(draft_payload_value->'candidate') IS DISTINCT FROM 'object'
     OR (
       (NOT (draft_payload_value ? 'candidate')
         OR draft_payload_value->'candidate' IS NULL)
       AND coalesce(
         CASE WHEN jsonb_typeof(draft_payload_value->'unresolved_issues') = 'array'
           THEN jsonb_array_length(draft_payload_value->'unresolved_issues')
           ELSE 0 END, 0
       ) = 0
     )
     OR draft_payload_value ? 'unresolved_issues'
        AND jsonb_typeof(draft_payload_value->'unresolved_issues') IS DISTINCT FROM 'array'
     OR draft_payload_value ? 'sample_frames'
        AND jsonb_typeof(draft_payload_value->'sample_frames') IS DISTINCT FROM 'array'
     OR jsonb_typeof(draft_payload_value->'unresolved_issues') = 'array'
        AND jsonb_array_length(draft_payload_value->'unresolved_issues') > 64
     OR jsonb_typeof(draft_payload_value->'sample_frames') = 'array'
        AND jsonb_array_length(draft_payload_value->'sample_frames') > 64 THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_DRAFT_INVALID';
  END IF;
  SELECT * INTO job FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF job.status = 'SUCCEEDED' THEN
    IF job.batch_id IS NOT NULL AND job.draft_payload = draft_payload_value
       AND job.draft_id IS NULL
       AND job.provider_code IS NOT DISTINCT FROM coalesce(provider_code_value, job.provider_code) THEN
      RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_JOB_STATE_CONFLICT';
  END IF;
  IF job.batch_id IS NULL OR job.status <> 'RUNNING'
     OR job.attempts <> target_attempt
     OR job.lease_token IS DISTINCT FROM target_lease
     OR job.lease_until IS NULL OR job.lease_until <= clock_timestamp() THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  SELECT * INTO batch FROM iot.sensor_document_batches
  WHERE batch_id = job.batch_id;
  IF NOT FOUND OR batch.organization_id <> job.organization_id
     OR draft_payload_value->>'organization_id' IS DISTINCT FROM batch.organization_id::TEXT
     OR draft_payload_value->>'template_id' IS DISTINCT FROM batch.template_id
     OR draft_payload_value->>'source_ref' IS DISTINCT FROM ('sensor-document-batch:' || batch.batch_id::TEXT)
     OR (
       SELECT count(*) FROM iot.sensor_document_batch_items item
       JOIN iot.sensor_documents document ON document.document_id = item.document_id
       WHERE item.batch_id = batch.batch_id
         AND EXISTS (
           SELECT 1 FROM jsonb_array_elements(draft_payload_value->'evidence') evidence
           WHERE evidence->>'source_ref' = 'sensor-document:' || document.document_id::TEXT
             AND evidence->>'sha256' = document.sha256
         )
     ) <> batch.item_count THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_DRAFT_PROVENANCE_INVALID';
  END IF;
  IF job.attempts <> target_attempt OR job.lease_token IS DISTINCT FROM target_lease
     OR job.lease_until <= clock_timestamp() THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  UPDATE iot.sensor_extraction_jobs SET
    status = 'SUCCEEDED', draft_payload = draft_payload_value, draft_id = NULL,
    provider_code = coalesce(provider_code_value, job.provider_code),
    lease_until = NULL, lease_token = NULL,
    worker_id = NULL, error_code = NULL, updated_at = clock_timestamp(),
    revision = job.revision + 1
  WHERE job_id = target_job;
  RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
END
$$;

ALTER FUNCTION admin_rpc.sensor_document_batch_json(UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_batch_get(UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_batch_list(UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_batch_create(JSONB,TEXT,TEXT,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_batch_extraction_enqueue(UUID,BIGINT,TEXT,TEXT,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_batch(UUID,INTEGER,UUID)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_batch_complete(UUID,INTEGER,UUID,JSONB,TEXT)
  OWNER TO huahai_sensor_document_rpc_owner;

REVOKE ALL ON FUNCTION
  admin_rpc.sensor_document_batch_json(UUID),
  admin_rpc.sensor_document_batch_get(UUID),
  admin_rpc.sensor_document_batch_list(UUID),
  admin_rpc.sensor_document_batch_create(JSONB,TEXT,TEXT,UUID),
  admin_rpc.sensor_document_batch_extraction_enqueue(UUID,BIGINT,TEXT,TEXT,UUID),
  service_rpc.sensor_extraction_worker_job_json(UUID),
  service_rpc.sensor_document_extraction_batch(UUID,INTEGER,UUID),
  service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT),
  service_rpc.sensor_document_extraction_batch_complete(UUID,INTEGER,UUID,JSONB,TEXT)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_document_batch_get(UUID),
  admin_rpc.sensor_document_batch_list(UUID),
  admin_rpc.sensor_document_batch_create(JSONB,TEXT,TEXT,UUID),
  admin_rpc.sensor_document_batch_extraction_enqueue(UUID,BIGINT,TEXT,TEXT,UUID)
  TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  service_rpc.sensor_document_extraction_batch(UUID,INTEGER,UUID),
  service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT),
  service_rpc.sensor_document_extraction_batch_complete(UUID,INTEGER,UUID,JSONB,TEXT)
  TO huahai_sensor_document_worker;

COMMIT;
