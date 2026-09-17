\set ON_ERROR_STOP on

-- Bounded source-document metadata and deferred extraction jobs.
-- Upload bytes stay in this scoped database table; no caller-controlled path,
-- OCR vendor, model selection, code execution, or template publication is
-- introduced here.  The catalog/editor remains the only publication path.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iam.request_capabilities') IS NULL
     OR to_regprocedure('iam.require_capability(text)') IS NULL
     OR to_regprocedure('iam.capability_allows(uuid,uuid)') IS NULL
     OR to_regprocedure('admin_rpc.write_success_audit(uuid,jsonb,text,text,jsonb,jsonb)') IS NULL THEN
    RAISE EXCEPTION '006_sensor_documents requires the reviewed admin RPC contract';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_data_rpc_owner')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_login') THEN
    RAISE EXCEPTION '006_sensor_documents requires the reviewed admin roles';
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_sensor_document_worker') THEN
    CREATE ROLE huahai_sensor_document_worker NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_sensor_document_rpc_owner') THEN
    CREATE ROLE huahai_sensor_document_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END $$;

-- The worker RPC is deliberately independent of the catalog migration.  A
-- successful extraction stores a durable, server-bound draft payload in this
-- queue; the authenticated catalog API later creates the human-owned DRAFT.
-- This also lets deployments enable document quarantine/queueing before the
-- optional template catalog is installed.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_schema_owner') THEN
    CREATE ROLE huahai_schema_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS service_rpc;
ALTER SCHEMA service_rpc OWNER TO huahai_schema_owner;
REVOKE ALL ON SCHEMA service_rpc FROM PUBLIC;
GRANT USAGE ON SCHEMA service_rpc TO huahai_sensor_document_worker;
GRANT USAGE ON SCHEMA service_rpc TO huahai_sensor_document_rpc_owner;
GRANT USAGE ON SCHEMA iot TO huahai_sensor_document_rpc_owner;
ALTER ROLE huahai_sensor_document_worker NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_sensor_document_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

CREATE TABLE iot.sensor_documents (
  document_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  template_id TEXT NOT NULL CHECK (template_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  hardware_revision TEXT CHECK (hardware_revision IS NULL OR octet_length(hardware_revision) <= 128),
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
  media_type TEXT NOT NULL CHECK (media_type IN (
    'image/png', 'image/jpeg', 'application/pdf',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
  )),
  size_bytes BIGINT NOT NULL CHECK (size_bytes BETWEEN 1 AND 8388608),
  sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  content BYTEA NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 8388608),
  state TEXT NOT NULL CHECK (state IN ('QUARANTINED', 'READY', 'EXTRACTING', 'UNSUPPORTED', 'REJECTED')),
  quarantine_reason TEXT CHECK (quarantine_reason IS NULL OR quarantine_reason ~ '^[A-Z0-9_]{1,128}$'),
  validation_label TEXT NOT NULL CHECK (validation_label IN (
    'STRUCTURE_VALIDATED_NOT_SCANNED', 'QUARANTINED_PARSER_UNSUPPORTED'
  )),
  revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
  uploaded_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  original_request_actor UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (size_bytes = octet_length(content)),
  CHECK (
    (state = 'READY' AND media_type IN ('image/png', 'image/jpeg') AND quarantine_reason IS NULL)
    OR (state = 'QUARANTINED' AND media_type IN (
      'application/pdf',
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    ) AND quarantine_reason = 'PARSER_UNSUPPORTED')
    OR state IN ('EXTRACTING', 'UNSUPPORTED', 'REJECTED')
  ),
  UNIQUE (document_id, organization_id)
);
COMMENT ON TABLE iot.sensor_documents IS
  'Scoped bounded source bytes and server-detected signature; bytes are never returned by metadata RPCs.';

CREATE TABLE iot.sensor_document_evidence (
  evidence_id UUID PRIMARY KEY,
  document_id UUID NOT NULL REFERENCES iot.sensor_documents(document_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  source_ref TEXT NOT NULL CHECK (source_ref ~ '^sensor-document:[0-9a-f-]{36}$'),
  sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  media_type TEXT NOT NULL,
  size_bytes BIGINT NOT NULL CHECK (size_bytes BETWEEN 1 AND 8388608),
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (document_id, evidence_id),
  FOREIGN KEY (document_id, organization_id)
    REFERENCES iot.sensor_documents(document_id, organization_id)
);
COMMENT ON TABLE iot.sensor_document_evidence IS
  'Immutable server-generated source hash evidence for each uploaded document.';

CREATE TABLE iot.sensor_extraction_jobs (
  job_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id UUID NOT NULL REFERENCES iot.sensor_documents(document_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  expected_document_revision BIGINT NOT NULL CHECK (expected_document_revision > 0),
  requested_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
    status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'UNSUPPORTED', 'CANCELLED')
  ),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 5),
  lease_until TIMESTAMPTZ,
  lease_token UUID,
  worker_id TEXT CHECK (worker_id IS NULL OR worker_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
  provider_code TEXT CHECK (provider_code IS NULL OR provider_code ~ '^[A-Za-z0-9_.:-]{1,64}$'),
  provider_model TEXT CHECK (provider_model IS NULL OR provider_model ~ '^[A-Za-z0-9_.:-]{1,128}$'),
  -- Durable boundary marker.  Once set, an expired lease must be terminally
  -- marked uncertain rather than automatically resubmitted to a provider.
  provider_attempt_started_at TIMESTAMPTZ,
  error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[A-Z0-9_]{1,128}$'),
  draft_payload JSONB CHECK (
    draft_payload IS NULL OR (
      jsonb_typeof(draft_payload) = 'object' AND octet_length(draft_payload::text) <= 65536
    )
  ),
  draft_id UUID,
  revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (document_id, organization_id)
    REFERENCES iot.sensor_documents(document_id, organization_id),
  CHECK (status <> 'SUCCEEDED' OR draft_payload IS NOT NULL),
  CHECK (status IN ('PENDING', 'RUNNING') OR lease_until IS NULL),
  CHECK (status <> 'RUNNING' OR worker_id IS NOT NULL)
);
COMMENT ON TABLE iot.sensor_extraction_jobs IS
  'Durable bounded extraction queue; completion stores a reviewable draft payload only.';

CREATE TABLE iot.sensor_document_writes (
  actor_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  key_hash CHAR(64) NOT NULL CHECK (key_hash ~ '^[0-9a-f]{64}$'),
  request_hash CHAR(64) NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
  result JSONB NOT NULL CHECK (jsonb_typeof(result) = 'object'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (actor_id, key_hash)
);

CREATE INDEX sensor_documents_scope_idx
  ON iot.sensor_documents (organization_id, created_at DESC, document_id);
CREATE INDEX sensor_extraction_jobs_claim_idx
  ON iot.sensor_extraction_jobs (status, lease_until, created_at, job_id)
  WHERE status = 'PENDING';
CREATE INDEX sensor_extraction_jobs_scope_idx
  ON iot.sensor_extraction_jobs (organization_id, created_at DESC, job_id);

CREATE OR REPLACE FUNCTION iot.reject_sensor_document_immutable()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION 'sensor document content and evidence are immutable';
END
$$;
DROP TRIGGER IF EXISTS sensor_documents_no_update_delete ON iot.sensor_documents;
CREATE TRIGGER sensor_documents_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_documents
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_document_immutable();
DROP TRIGGER IF EXISTS sensor_document_evidence_no_update_delete ON iot.sensor_document_evidence;
CREATE TRIGGER sensor_document_evidence_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_document_evidence
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_document_immutable();
DROP TRIGGER IF EXISTS sensor_document_writes_no_update_delete ON iot.sensor_document_writes;
CREATE TRIGGER sensor_document_writes_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_document_writes
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_document_immutable();

CREATE OR REPLACE FUNCTION iot.enforce_sensor_extraction_job_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.job_id IS DISTINCT FROM OLD.job_id
     OR NEW.document_id IS DISTINCT FROM OLD.document_id
     OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
     OR NEW.expected_document_revision IS DISTINCT FROM OLD.expected_document_revision
     OR NEW.requested_by IS DISTINCT FROM OLD.requested_by
     OR NEW.max_attempts IS DISTINCT FROM OLD.max_attempts
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'sensor extraction job identity is immutable';
  END IF;
  IF NEW.attempts < OLD.attempts THEN RAISE EXCEPTION 'sensor extraction attempts cannot decrease'; END IF;
  IF NEW.revision <> OLD.revision + 1 THEN RAISE EXCEPTION 'sensor extraction revision must increase by one'; END IF;
  IF OLD.provider_attempt_started_at IS NOT NULL
     AND NEW.provider_attempt_started_at IS DISTINCT FROM OLD.provider_attempt_started_at THEN
    RAISE EXCEPTION 'sensor provider attempt marker is immutable';
  END IF;
  IF NEW.status = 'PENDING' AND NEW.provider_attempt_started_at IS NOT NULL THEN
    RAISE EXCEPTION 'sensor provider attempt cannot be automatically retried';
  END IF;
  IF OLD.status IN ('SUCCEEDED', 'FAILED', 'UNSUPPORTED', 'CANCELLED') THEN
    RAISE EXCEPTION 'terminal sensor extraction job is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'PENDING' AND NEW.status IN ('RUNNING', 'FAILED', 'UNSUPPORTED', 'CANCELLED')) OR
    (OLD.status = 'RUNNING' AND NEW.status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'UNSUPPORTED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid sensor extraction job transition';
  END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS sensor_extraction_job_transition_guard ON iot.sensor_extraction_jobs;
CREATE TRIGGER sensor_extraction_job_transition_guard
  BEFORE UPDATE ON iot.sensor_extraction_jobs
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_sensor_extraction_job_transition();

-- Database-side structural checks mirror the upload boundary's image parser.
-- They prevent a direct invocation of the protected upload RPC from turning a
-- magic-byte-only payload into READY.  Malware scanning remains a separate
-- trust boundary and is explicitly reflected by validation_label.
CREATE OR REPLACE FUNCTION iot.sensor_document_png_structure_valid(payload BYTEA)
RETURNS BOOLEAN
LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, iot
AS $$
DECLARE
  position_value INTEGER := 9;
  payload_size INTEGER := octet_length(payload);
  chunk_length INTEGER;
  chunk_end INTEGER;
  width_value BIGINT;
  height_value BIGINT;
  chunk_type BYTEA;
  chunk_crc BIGINT;
  stored_crc BIGINT;
  byte_index INTEGER;
  crc_table CONSTANT BIGINT[] := ARRAY[
    0, 498536548, 997073096, 651767980,
    1994146192, 1802195444, 1303535960, 1342533948,
    3988292384, 4027552580, 3604390888, 3412177804,
    2607071920, 2262029012, 2685067896, 3183342108
  ];
  saw_ihdr BOOLEAN := false;
  saw_idat BOOLEAN := false;
BEGIN
  IF payload_size < 33
     OR substring(payload FROM 1 FOR 8) <> decode('89504e470d0a1a0a', 'hex') THEN
    RETURN false;
  END IF;
  WHILE position_value + 11 <= payload_size LOOP
    chunk_length := get_byte(payload, position_value - 1) * 16777216
      + get_byte(payload, position_value) * 65536
      + get_byte(payload, position_value + 1) * 256
      + get_byte(payload, position_value + 2);
    IF chunk_length < 0 THEN RETURN false; END IF;
    chunk_end := position_value + 12 + chunk_length;
    IF chunk_end > payload_size + 1 THEN RETURN false; END IF;
    -- PNG CRC32 covers the four-byte chunk type and chunk data.  Keep this
    -- bounded integer implementation in the database too: the protected
    -- upload RPC must not be weaker than the Python upload validator.
    chunk_crc := 4294967295;
    FOR byte_index IN position_value + 3 .. position_value + 6 + chunk_length LOOP
      chunk_crc := chunk_crc # get_byte(payload, byte_index);
      chunk_crc := (chunk_crc >> 4) # crc_table[(chunk_crc & 15)::INTEGER + 1];
      chunk_crc := (chunk_crc >> 4) # crc_table[(chunk_crc & 15)::INTEGER + 1];
    END LOOP;
    chunk_crc := chunk_crc # 4294967295;
    stored_crc := get_byte(payload, chunk_end - 5)::BIGINT * 16777216
      + get_byte(payload, chunk_end - 4)::BIGINT * 65536
      + get_byte(payload, chunk_end - 3)::BIGINT * 256
      + get_byte(payload, chunk_end - 2)::BIGINT;
    IF chunk_crc <> stored_crc THEN RETURN false; END IF;
    chunk_type := substring(payload FROM position_value + 4 FOR 4);
    IF NOT saw_ihdr THEN
      IF chunk_type <> decode('49484452', 'hex') OR chunk_length <> 13 THEN
        RETURN false;
      END IF;
      width_value := get_byte(payload, position_value + 7) * 16777216
        + get_byte(payload, position_value + 8) * 65536
        + get_byte(payload, position_value + 9) * 256
        + get_byte(payload, position_value + 10);
      height_value := get_byte(payload, position_value + 11) * 16777216
        + get_byte(payload, position_value + 12) * 65536
        + get_byte(payload, position_value + 13) * 256
        + get_byte(payload, position_value + 14);
      IF width_value < 1 OR width_value > 16384
         OR height_value < 1 OR height_value > 16384
         OR width_value * height_value > 16777216 THEN
        RETURN false;
      END IF;
      saw_ihdr := true;
    ELSIF chunk_type = decode('49484452', 'hex') THEN
      RETURN false;
    END IF;
    IF chunk_type = decode('49444154', 'hex') THEN saw_idat := true; END IF;
    IF chunk_type = decode('49454e44', 'hex') THEN
      RETURN chunk_length = 0 AND saw_idat AND chunk_end = payload_size + 1;
    END IF;
    position_value := chunk_end;
  END LOOP;
  RETURN false;
END
$$;

CREATE OR REPLACE FUNCTION iot.sensor_document_jpeg_structure_valid(payload BYTEA)
RETURNS BOOLEAN
LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, iot
AS $$
DECLARE
  position_value INTEGER := 3;
  payload_size INTEGER := octet_length(payload);
  marker INTEGER;
  segment_length INTEGER;
  width_value INTEGER;
  height_value INTEGER;
  saw_sof BOOLEAN := false;
BEGIN
  IF payload_size < 4
     OR substring(payload FROM 1 FOR 3) <> decode('ffd8ff', 'hex')
     OR substring(payload FROM payload_size - 1 FOR 2) <> decode('ffd9', 'hex') THEN
    RETURN false;
  END IF;
  WHILE position_value < payload_size - 1 LOOP
    IF get_byte(payload, position_value - 1) <> 255 THEN
      position_value := position_value + 1;
      CONTINUE;
    END IF;
    WHILE position_value < payload_size AND get_byte(payload, position_value - 1) = 255 LOOP
      position_value := position_value + 1;
    END LOOP;
    IF position_value >= payload_size THEN EXIT; END IF;
    marker := get_byte(payload, position_value - 1);
    position_value := position_value + 1;
    IF marker IN (216, 217) THEN CONTINUE; END IF;
    IF marker = 0 OR position_value + 1 > payload_size THEN RETURN false; END IF;
    segment_length := get_byte(payload, position_value - 1) * 256
      + get_byte(payload, position_value);
    IF segment_length < 2 OR position_value + segment_length > payload_size + 1 THEN
      RETURN false;
    END IF;
    IF marker = 218 THEN
      RETURN saw_sof;
    END IF;
    IF marker BETWEEN 192 AND 195 OR marker BETWEEN 197 AND 199
       OR marker BETWEEN 201 AND 203 OR marker BETWEEN 205 AND 207 THEN
      IF segment_length < 7 THEN RETURN false; END IF;
      height_value := get_byte(payload, position_value + 2) * 256
        + get_byte(payload, position_value + 3);
      width_value := get_byte(payload, position_value + 4) * 256
        + get_byte(payload, position_value + 5);
      IF width_value < 1 OR width_value > 16384
         OR height_value < 1 OR height_value > 16384
         OR width_value::BIGINT * height_value > 16777216 THEN
        RETURN false;
      END IF;
      saw_sof := true;
    END IF;
    position_value := position_value + segment_length;
  END LOOP;
  RETURN saw_sof;
END
$$;
ALTER FUNCTION iot.sensor_document_png_structure_valid(BYTEA)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION iot.sensor_document_jpeg_structure_valid(BYTEA)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION
  iot.sensor_document_png_structure_valid(BYTEA),
  iot.sensor_document_jpeg_structure_valid(BYTEA)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  iot.sensor_document_png_structure_valid(BYTEA),
  iot.sensor_document_jpeg_structure_valid(BYTEA)
  TO huahai_admin_data_rpc_owner;

DO $$
DECLARE relation_name TEXT;
BEGIN
  FOREACH relation_name IN ARRAY ARRAY[
    'sensor_documents', 'sensor_document_evidence',
    'sensor_extraction_jobs', 'sensor_document_writes'
  ] LOOP
    EXECUTE format('ALTER TABLE iot.%I OWNER TO huahai_admin_data_rpc_owner', relation_name);
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY', relation_name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY', relation_name);
    EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC, huahai_admin_login', relation_name);
    EXECUTE format(
      'CREATE POLICY sensor_document_scope ON iot.%I '
      'TO huahai_admin_data_rpc_owner '
      'USING (iam.capability_allows(organization_id, NULL)) '
      'WITH CHECK (iam.capability_allows(organization_id, NULL))', relation_name
    );
  END LOOP;
  EXECUTE 'CREATE POLICY sensor_document_worker_scope ON iot.sensor_documents '
       'TO huahai_sensor_document_rpc_owner USING(true) WITH CHECK(true)';
  EXECUTE 'CREATE POLICY sensor_document_evidence_worker_scope ON iot.sensor_document_evidence '
       'TO huahai_sensor_document_rpc_owner USING(true) WITH CHECK(true)';
  EXECUTE 'CREATE POLICY sensor_extraction_jobs_worker_scope ON iot.sensor_extraction_jobs '
       'TO huahai_sensor_document_rpc_owner USING(true) WITH CHECK(true)';
  EXECUTE 'CREATE POLICY sensor_document_writes_worker_scope ON iot.sensor_document_writes '
       'TO huahai_sensor_document_rpc_owner USING(true) WITH CHECK(true)';
END
$$;
GRANT SELECT, INSERT ON iot.sensor_documents TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON iot.sensor_document_evidence TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT, UPDATE ON iot.sensor_extraction_jobs TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON iot.sensor_document_writes TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.sensor_documents, iot.sensor_extraction_jobs TO huahai_sensor_document_rpc_owner;
GRANT SELECT ON iot.sensor_document_evidence TO huahai_sensor_document_rpc_owner;
GRANT UPDATE ON iot.sensor_extraction_jobs TO huahai_sensor_document_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_evidence_json(target_document UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, iot
AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'evidence_id', evidence.evidence_id,
    'source_ref', evidence.source_ref,
    'sha256', evidence.sha256,
    'media_type', evidence.media_type,
    'size_bytes', evidence.size_bytes
  ) ORDER BY evidence.evidence_id), '[]'::jsonb)
  FROM iot.sensor_document_evidence AS evidence
  WHERE evidence.document_id = target_document
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_json(target_document UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, iot, admin_rpc
AS $$
  SELECT jsonb_build_object(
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
    'latest_job_id', (
      SELECT job.job_id
      FROM iot.sensor_extraction_jobs AS job
      WHERE job.document_id = document.document_id
      ORDER BY job.created_at DESC, job.job_id DESC
      LIMIT 1
    ),
    'created_at', document.created_at,
    'updated_at', document.updated_at,
    'evidence', admin_rpc.sensor_document_evidence_json(document.document_id)
  )
  FROM iot.sensor_documents AS document
  WHERE document.document_id = target_document
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_job_json(target_job UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, iot
AS $$
  SELECT jsonb_build_object(
    'job_id', job.job_id,
    'document_id', job.document_id,
    'organization_id', job.organization_id,
    'expected_document_revision', job.expected_document_revision,
    'requested_by', job.requested_by,
    'status', job.status,
    'attempts', job.attempts,
    'max_attempts', job.max_attempts,
    'lease_until', job.lease_until,
    'worker_id', job.worker_id,
    'provider_code', job.provider_code,
    'provider_model', job.provider_model,
    'provider_attempt_started_at', job.provider_attempt_started_at,
    'provider_attempt_started', job.provider_attempt_started_at IS NOT NULL,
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

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_list(target_organization UUID DEFAULT NULL)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID;
BEGIN
  actor := iam.require_capability('sensor.read');
  IF target_organization IS NOT NULL AND NOT iam.capability_allows(target_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN coalesce((
    SELECT jsonb_agg(admin_rpc.sensor_document_json(document.document_id)
      ORDER BY document.created_at DESC, document.document_id)
    FROM iot.sensor_documents AS document
    WHERE (target_organization IS NULL OR document.organization_id = target_organization)
      AND iam.capability_allows(document.organization_id, NULL)
  ), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_get(target_document UUID)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.read');
  SELECT organization_id INTO organization_value FROM iot.sensor_documents WHERE document_id = target_document;
  IF organization_value IS NULL OR NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  result := admin_rpc.sensor_document_json(target_document);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_content_get(target_document UUID)
RETURNS BYTEA
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; content_value BYTEA;
BEGIN
  actor := iam.require_capability('sensor.read');
  SELECT organization_id, content INTO organization_value, content_value
  FROM iot.sensor_documents WHERE document_id = target_document;
  IF organization_value IS NULL OR NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN content_value;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_get(target_job UUID)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.read');
  SELECT organization_id INTO organization_value FROM iot.sensor_extraction_jobs WHERE job_id = target_job;
  IF organization_value IS NULL OR NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  result := admin_rpc.sensor_extraction_job_json(target_job);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_document_upload(
  payload JSONB, content BYTEA, key_hash_value TEXT, request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; document_id_value UUID;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB; media TEXT; state_value TEXT;
DECLARE reason_value TEXT; filename_value TEXT; suffix TEXT;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF trace IS NULL OR payload IS NULL OR jsonb_typeof(payload) <> 'object'
     OR content IS NULL OR octet_length(content) NOT BETWEEN 1 AND 8388608
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$'
     OR payload - ARRAY[
       'organization_id', 'template_id', 'hardware_revision', 'filename',
       'media_type', 'size_bytes', 'sha256', 'state', 'quarantine_reason',
       'validation_label'
     ] <> '{}'::jsonb THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_REQUEST_INVALID';
  END IF;
  IF payload->>'organization_id' IS NULL OR payload->>'organization_id' !~ '^[0-9A-Fa-f-]{32,36}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:ORGANIZATION_ID_INVALID';
  END IF;
  organization_value := (payload->>'organization_id')::uuid;
  IF NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  filename_value := payload->>'filename';
  suffix := lower(split_part(filename_value, '.', array_length(string_to_array(filename_value, '.'), 1)));
  media := payload->>'media_type';
  IF payload->>'size_bytes' IS NULL OR payload->>'size_bytes' !~ '^[1-9][0-9]*$'
     OR (payload->>'size_bytes')::bigint <> octet_length(content)
     OR payload->>'sha256' IS NULL OR payload->>'sha256' !~ '^[0-9a-f]{64}$'
     OR payload->>'sha256' <> encode(public.digest(content, 'sha256'), 'hex')
     OR filename_value IS NULL OR btrim(filename_value) = ''
     OR filename_value IN ('.', '..') OR octet_length(filename_value) > 255
     OR filename_value ~ '[/\\[:cntrl:]]'
     OR position(chr(8234) IN filename_value) > 0
     OR position(chr(8235) IN filename_value) > 0
     OR position(chr(8236) IN filename_value) > 0
     OR position(chr(8237) IN filename_value) > 0
     OR position(chr(8238) IN filename_value) > 0
     OR position(chr(8294) IN filename_value) > 0
     OR position(chr(8295) IN filename_value) > 0
     OR position(chr(8296) IN filename_value) > 0
     OR position(chr(8297) IN filename_value) > 0
     OR media NOT IN ('image/png', 'image/jpeg', 'application/pdf',
       'application/vnd.openxmlformats-officedocument.wordprocessingml.document') THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_REQUEST_INVALID';
  END IF;
  IF media = 'image/png' AND (
       NOT iot.sensor_document_png_structure_valid(content) OR suffix <> 'png'
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_SIGNATURE_INVALID';
  ELSIF media = 'image/jpeg' AND (
       NOT iot.sensor_document_jpeg_structure_valid(content)
       OR suffix NOT IN ('jpg', 'jpeg')
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_SIGNATURE_INVALID';
  ELSIF media = 'application/pdf' AND (
       substring(content FROM 1 FOR 5) <> convert_to('%PDF-', 'UTF8') OR suffix <> 'pdf'
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_SIGNATURE_INVALID';
  ELSIF media = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' AND (
       substring(content FROM 1 FOR 4) <> decode('504b0304', 'hex') OR suffix <> 'docx'
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_SIGNATURE_INVALID';
  END IF;
  IF media IN ('image/png', 'image/jpeg') THEN state_value := 'READY'; reason_value := NULL;
  ELSE state_value := 'QUARANTINED'; reason_value := 'PARSER_UNSUPPORTED'; END IF;
  IF payload->>'state' IS DISTINCT FROM state_value
     OR (payload->>'quarantine_reason') IS DISTINCT FROM reason_value
     OR payload->>'validation_label' IS DISTINCT FROM (CASE
       WHEN state_value = 'READY' THEN 'STRUCTURE_VALIDATED_NOT_SCANNED'
       ELSE 'QUARANTINED_PARSER_UNSUPPORTED' END) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_STATE_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73250));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_document_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::char(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::char(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  document_id_value := gen_random_uuid();
  INSERT INTO iot.sensor_documents (
    document_id, organization_id, template_id, hardware_revision, original_filename,
    media_type, size_bytes, sha256, content, state, quarantine_reason, uploaded_by,
    original_request_actor, validation_label
  ) VALUES (
    document_id_value, organization_value, payload->>'template_id', payload->>'hardware_revision',
    filename_value, media, octet_length(content), payload->>'sha256', content,
    state_value, reason_value, actor, actor, payload->>'validation_label'
  );
  INSERT INTO iot.sensor_document_evidence (
    evidence_id, document_id, organization_id, source_ref, sha256, media_type, size_bytes, created_by
  ) VALUES (
    document_id_value, document_id_value, organization_value,
    'sensor-document:' || document_id_value::text, payload->>'sha256', media,
    octet_length(content), actor
  );
  result := admin_rpc.sensor_document_json(document_id_value);
  INSERT INTO iot.sensor_document_writes(actor_id, organization_id, key_hash, request_hash, result)
  VALUES (actor, organization_value, key_hash_value::char(64), request_hash_value::char(64), result);
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.document.upload', 'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(), 'organization_id', organization_value,
        'reason_code', 'SENSOR_DOCUMENT_UPLOADED'
      )
    ),
    'sensor_document', document_id_value::text, NULL, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_enqueue(
  target_document UUID, expected_revision BIGINT, key_hash_value TEXT,
  request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; document iot.sensor_documents%ROWTYPE; job_id_value UUID;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_document IS NULL OR expected_revision IS NULL OR expected_revision <= 0
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$' OR trace IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_REQUEST_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73250));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_document_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::char(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::char(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  SELECT * INTO document FROM iot.sensor_documents WHERE document_id = target_document FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(document.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF document.revision <> expected_revision THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF document.state <> 'READY' THEN RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_PARSER_UNSUPPORTED'; END IF;
  job_id_value := gen_random_uuid();
  INSERT INTO iot.sensor_extraction_jobs(
    job_id, document_id, organization_id, expected_document_revision, requested_by
  ) VALUES (job_id_value, document.document_id, document.organization_id, expected_revision, actor);
  result := admin_rpc.sensor_extraction_job_json(job_id_value);
  INSERT INTO iot.sensor_document_writes(actor_id, organization_id, key_hash, request_hash, result)
  VALUES (actor, document.organization_id, key_hash_value::char(64), request_hash_value::char(64), result);
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.document.extract.enqueue', 'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(), 'organization_id', document.organization_id,
        'reason_code', 'SENSOR_EXTRACTION_QUEUED'
      )
    ),
    'sensor_extraction_job', job_id_value::text, NULL, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_claim(worker TEXT)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; job iot.sensor_extraction_jobs%ROWTYPE; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF worker IS NULL OR worker !~ '^[A-Za-z0-9_.:-]{1,128}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:WORKER_ID_INVALID';
  END IF;
  LOOP
    SELECT * INTO job FROM iot.sensor_extraction_jobs candidate
    WHERE (
      (candidate.status = 'PENDING' AND candidate.attempts < candidate.max_attempts)
      OR (
        candidate.status = 'RUNNING'
        AND candidate.lease_until < now()
        AND (
          candidate.provider_attempt_started_at IS NOT NULL
          OR candidate.attempts < candidate.max_attempts
        )
      )
    )
      AND iam.capability_allows(candidate.organization_id, NULL)
    ORDER BY candidate.created_at, candidate.job_id
    FOR UPDATE SKIP LOCKED LIMIT 1;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF job.status = 'RUNNING' AND job.provider_attempt_started_at IS NOT NULL THEN
      UPDATE iot.sensor_extraction_jobs SET
        status = 'FAILED', error_code = 'AI_PROVIDER_RESULT_UNCERTAIN',
        lease_until = NULL, lease_token = NULL, worker_id = NULL,
        updated_at = clock_timestamp(), revision = job.revision + 1
      WHERE job_id = job.job_id;
      CONTINUE;
    END IF;
    UPDATE iot.sensor_extraction_jobs SET
      status = 'RUNNING', attempts = job.attempts + 1, worker_id = worker,
      lease_until = now() + interval '5 minutes', lease_token = gen_random_uuid(),
      error_code = NULL, updated_at = clock_timestamp(), revision = job.revision + 1
    WHERE job_id = job.job_id;
    result := admin_rpc.sensor_extraction_job_json(job.job_id);
    RETURN result;
  END LOOP;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_complete(
  target_job UUID, draft_payload_value JSONB, draft_id_value UUID DEFAULT NULL,
  provider_code_value TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; job iot.sensor_extraction_jobs%ROWTYPE; result JSONB;
DECLARE document iot.sensor_documents%ROWTYPE;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_job IS NULL OR draft_payload_value IS NULL
     OR jsonb_typeof(draft_payload_value) <> 'object'
     OR octet_length(draft_payload_value::text) > 65536
     OR (provider_code_value IS NOT NULL AND provider_code_value !~ '^[A-Za-z0-9_.:-]{1,64}$')
     OR (
       (NOT (draft_payload_value ? 'candidate')
         OR draft_payload_value->'candidate' IS NULL)
       AND coalesce(
         CASE WHEN jsonb_typeof(draft_payload_value->'unresolved_issues') = 'array'
           THEN jsonb_array_length(draft_payload_value->'unresolved_issues')
           ELSE 0 END, 0
       ) = 0
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_DRAFT_INVALID';
  END IF;
  SELECT * INTO job FROM iot.sensor_extraction_jobs WHERE job_id = target_job FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(job.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF job.status = 'SUCCEEDED'
     AND job.draft_payload = draft_payload_value
     AND job.draft_id IS NOT DISTINCT FROM draft_id_value THEN
    RETURN admin_rpc.sensor_extraction_job_json(target_job);
  END IF;
  IF job.status <> 'RUNNING' THEN RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_JOB_STATE_CONFLICT'; END IF;
  SELECT * INTO document FROM iot.sensor_documents WHERE document_id = job.document_id;
  IF NOT FOUND OR document.organization_id <> job.organization_id
     OR draft_payload_value->>'organization_id' IS DISTINCT FROM job.organization_id::text
     OR draft_payload_value->>'template_id' IS DISTINCT FROM document.template_id
     OR draft_payload_value->>'source_ref' IS DISTINCT FROM ('sensor-document:' || document.document_id::text)
     OR jsonb_typeof(draft_payload_value->'evidence') IS DISTINCT FROM 'array'
     OR NOT EXISTS (
       SELECT 1 FROM jsonb_array_elements(draft_payload_value->'evidence') evidence
       WHERE evidence->>'source_ref' = 'sensor-document:' || document.document_id::text
         AND evidence->>'sha256' = document.sha256
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_DRAFT_PROVENANCE_INVALID';
  END IF;
  UPDATE iot.sensor_extraction_jobs SET
    status = 'SUCCEEDED', draft_payload = draft_payload_value, draft_id = draft_id_value,
    provider_code = coalesce(provider_code_value, job.provider_code),
    lease_until = NULL, worker_id = NULL, error_code = NULL, revision = job.revision + 1
  WHERE job_id = target_job;
  result := admin_rpc.sensor_extraction_job_json(target_job);
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_fail(
  target_job UUID, error_code_value TEXT, retryable BOOLEAN
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; job iot.sensor_extraction_jobs%ROWTYPE; next_status TEXT;
DECLARE final_error_code TEXT; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_job IS NULL OR error_code_value IS NULL OR error_code_value !~ '^[A-Z0-9_]{1,128}$'
     OR retryable IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_FAILURE_INVALID';
  END IF;
  SELECT * INTO job FROM iot.sensor_extraction_jobs WHERE job_id = target_job FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(job.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF job.status NOT IN ('PENDING', 'RUNNING') THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_JOB_STATE_CONFLICT';
  END IF;
  final_error_code := error_code_value;
  IF job.provider_attempt_started_at IS NOT NULL THEN
    -- A provider request may have been accepted even when the worker later
    -- saw a timeout/crash.  Never automatically submit that request again.
    next_status := 'FAILED';
    final_error_code := 'AI_PROVIDER_RESULT_UNCERTAIN';
  ELSIF retryable AND job.attempts < job.max_attempts THEN
    next_status := 'PENDING';
  ELSE
    next_status := 'FAILED';
  END IF;
  UPDATE iot.sensor_extraction_jobs SET
    status = next_status, error_code = final_error_code,
    lease_until = NULL, lease_token = NULL, worker_id = NULL,
    updated_at = clock_timestamp(), revision = job.revision + 1
  WHERE job_id = target_job;
  result := admin_rpc.sensor_extraction_job_json(target_job);
  RETURN result;
END
$$;

-- -------------------------------------------------------------------------
-- Dedicated background-worker RPCs
-- -------------------------------------------------------------------------
--
-- These functions intentionally do not call iam.require_capability() and do
-- not depend on an admin session.  The only caller is the NOLOGIN worker role
-- above, and every mutating operation carries the claimed attempt and opaque
-- lease token.  A late worker therefore cannot finish or fail a subsequently
-- reclaimed attempt.  Completion stores only the bounded, server-bound draft
-- payload; an authenticated catalog request remains responsible for creating
-- the user-attributed DRAFT and for publication.

CREATE OR REPLACE FUNCTION service_rpc.sensor_extraction_worker_job_json(target_job UUID)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
  SELECT jsonb_build_object(
    'job_id', job.job_id,
    'document_id', job.document_id,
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
    'provider_model', job.provider_model,
    'provider_attempt_started_at', job.provider_attempt_started_at,
    'provider_attempt_started', job.provider_attempt_started_at IS NOT NULL,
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

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_claim(worker TEXT)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
BEGIN
  IF worker IS NULL OR worker !~ '^[A-Za-z0-9_.:-]{1,128}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:WORKER_ID_INVALID';
  END IF;
  LOOP
    SELECT * INTO job
    FROM iot.sensor_extraction_jobs AS candidate
    WHERE (
      (candidate.status = 'PENDING' AND candidate.attempts < candidate.max_attempts)
      OR (
        candidate.status = 'RUNNING'
        AND candidate.lease_until IS NOT NULL
        AND candidate.lease_until <= clock_timestamp()
        AND (
          candidate.provider_attempt_started_at IS NOT NULL
          OR candidate.attempts < candidate.max_attempts
        )
      )
    )
    ORDER BY candidate.created_at, candidate.job_id
    FOR UPDATE SKIP LOCKED
    LIMIT 1;
    IF NOT FOUND THEN
      RETURN NULL;
    END IF;
    IF job.status = 'RUNNING' AND job.provider_attempt_started_at IS NOT NULL THEN
      UPDATE iot.sensor_extraction_jobs
      SET status = 'FAILED',
          error_code = 'AI_PROVIDER_RESULT_UNCERTAIN',
          lease_until = NULL,
          lease_token = NULL,
          worker_id = NULL,
          updated_at = clock_timestamp(),
          revision = job.revision + 1
      WHERE job_id = job.job_id;
      CONTINUE;
    END IF;
    UPDATE iot.sensor_extraction_jobs
    SET status = 'RUNNING',
        attempts = job.attempts + 1,
        worker_id = worker,
        lease_until = clock_timestamp() + interval '5 minutes',
        lease_token = gen_random_uuid(),
        error_code = NULL,
        updated_at = clock_timestamp(),
        revision = job.revision + 1
    WHERE job_id = job.job_id;
    RETURN service_rpc.sensor_extraction_worker_job_json(job.job_id);
  END LOOP;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_document(
  target_job UUID, target_attempt INTEGER, target_lease UUID
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
DECLARE document iot.sensor_documents%ROWTYPE;
DECLARE evidence JSONB;
BEGIN
  IF target_job IS NULL OR target_attempt IS NULL OR target_attempt < 1
     OR target_attempt > 5 OR target_lease IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  SELECT * INTO job
  FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job
    AND candidate.status = 'RUNNING'
    AND candidate.attempts = target_attempt
    AND candidate.lease_token = target_lease
    AND candidate.lease_until IS NOT NULL
    AND candidate.lease_until > clock_timestamp()
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  SELECT * INTO document
  FROM iot.sensor_documents AS source
  WHERE source.document_id = job.document_id;
  IF NOT FOUND OR document.organization_id <> job.organization_id
     OR document.revision <> job.expected_document_revision
     OR document.state <> 'READY' THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_VERSION_CONFLICT';
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'evidence_id', source_evidence.evidence_id,
    'source_ref', source_evidence.source_ref,
    'sha256', source_evidence.sha256,
    'media_type', source_evidence.media_type,
    'size_bytes', source_evidence.size_bytes
  ) ORDER BY source_evidence.evidence_id), '[]'::jsonb)
  INTO evidence
  FROM iot.sensor_document_evidence AS source_evidence
  WHERE source_evidence.document_id = document.document_id;
  RETURN jsonb_build_object(
    'document', jsonb_build_object(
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
      'created_at', document.created_at,
      'updated_at', document.updated_at,
      'evidence', evidence
    ),
    -- PostgreSQL's base64 encoder wraps long values; remove only its
    -- deterministic line breaks before crossing the strict JSON boundary.
    'content_base64', replace(replace(encode(document.content, 'base64'), E'\n', ''), E'\r', '')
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
     OR (provider_model_value IS NOT NULL
         AND provider_model_value !~ '^[A-Za-z0-9_.:-]{1,128}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_PROVIDER_CONTEXT_INVALID';
  END IF;
  SELECT * INTO job
  FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job
    AND candidate.status = 'RUNNING'
    AND candidate.attempts = target_attempt
    AND candidate.lease_token = target_lease
    AND candidate.lease_until IS NOT NULL
    AND candidate.lease_until > clock_timestamp()
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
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

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_complete(
  target_job UUID,
  target_attempt INTEGER,
  target_lease UUID,
  draft_payload_value JSONB,
  draft_id_value UUID DEFAULT NULL,
  provider_code_value TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
DECLARE document iot.sensor_documents%ROWTYPE;
BEGIN
  IF target_job IS NULL OR target_attempt IS NULL OR target_attempt < 1
     OR target_attempt > 5 OR target_lease IS NULL
     OR draft_payload_value IS NULL
     OR jsonb_typeof(draft_payload_value) <> 'object'
     OR octet_length(draft_payload_value::text) > 65536
     OR draft_id_value IS NOT NULL
     OR (provider_code_value IS NOT NULL
       AND provider_code_value !~ '^[A-Za-z0-9_.:-]{1,64}$')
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
     OR (jsonb_typeof(draft_payload_value->'evidence') = 'array'
       AND jsonb_array_length(draft_payload_value->'evidence') > 64)
     OR (
       (NOT (draft_payload_value ? 'candidate')
         OR draft_payload_value->'candidate' IS NULL)
       AND coalesce(
         CASE WHEN jsonb_typeof(draft_payload_value->'unresolved_issues') = 'array'
           THEN jsonb_array_length(draft_payload_value->'unresolved_issues')
           ELSE 0 END, 0
       ) = 0
     )
     OR (draft_payload_value ? 'candidate'
       AND draft_payload_value->'candidate' IS NOT NULL
       AND jsonb_typeof(draft_payload_value->'candidate') IS DISTINCT FROM 'object')
     OR (draft_payload_value ? 'unresolved_issues'
       AND jsonb_typeof(draft_payload_value->'unresolved_issues') IS DISTINCT FROM 'array')
     OR (draft_payload_value ? 'sample_frames'
       AND jsonb_typeof(draft_payload_value->'sample_frames') IS DISTINCT FROM 'array')
     OR (jsonb_typeof(draft_payload_value->'unresolved_issues') = 'array'
       AND jsonb_array_length(draft_payload_value->'unresolved_issues') > 64)
     OR (jsonb_typeof(draft_payload_value->'sample_frames') = 'array'
       AND jsonb_array_length(draft_payload_value->'sample_frames') > 64) THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_DRAFT_INVALID';
  END IF;
  SELECT * INTO job
  FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  -- A completed payload is idempotent, but a different payload must never
  -- overwrite the durable result or manufacture a fake catalog draft id.
  IF job.status = 'SUCCEEDED' THEN
    IF job.draft_payload = draft_payload_value
       AND job.draft_id IS NULL
       AND job.provider_code IS NOT DISTINCT FROM coalesce(provider_code_value, job.provider_code) THEN
      RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_JOB_STATE_CONFLICT';
  END IF;
  IF job.status <> 'RUNNING'
     OR job.attempts <> target_attempt
     OR job.lease_token IS DISTINCT FROM target_lease
     OR job.lease_until IS NULL
     OR job.lease_until <= clock_timestamp() THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  SELECT * INTO document
  FROM iot.sensor_documents AS source
  WHERE source.document_id = job.document_id;
  IF NOT FOUND OR document.organization_id <> job.organization_id
     OR document.revision <> job.expected_document_revision
     OR draft_payload_value->>'organization_id' IS DISTINCT FROM job.organization_id::text
     OR draft_payload_value->>'template_id' IS DISTINCT FROM document.template_id
     OR draft_payload_value->>'source_ref' IS DISTINCT FROM ('sensor-document:' || document.document_id::text)
     OR (jsonb_typeof(draft_payload_value->'evidence') = 'array' AND NOT EXISTS (
       SELECT 1
       FROM jsonb_array_elements(draft_payload_value->'evidence') AS evidence
       WHERE evidence->>'source_ref' = 'sensor-document:' || document.document_id::text
         AND evidence->>'sha256' = document.sha256
     )) THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_DRAFT_PROVENANCE_INVALID';
  END IF;
  UPDATE iot.sensor_extraction_jobs
  SET status = 'SUCCEEDED',
      draft_payload = draft_payload_value,
      draft_id = NULL,
      provider_code = coalesce(provider_code_value, job.provider_code),
      lease_until = NULL,
      lease_token = NULL,
      worker_id = NULL,
      error_code = NULL,
      updated_at = clock_timestamp(),
      revision = job.revision + 1
  WHERE job_id = target_job;
  RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_document_extraction_fail(
  target_job UUID,
  target_attempt INTEGER,
  target_lease UUID,
  error_code_value TEXT,
  retryable BOOLEAN
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, service_rpc
AS $$
DECLARE job iot.sensor_extraction_jobs%ROWTYPE;
DECLARE next_status TEXT; final_error_code TEXT;
BEGIN
  IF target_job IS NULL OR target_attempt IS NULL OR target_attempt < 1
     OR target_attempt > 5 OR target_lease IS NULL
     OR error_code_value IS NULL OR error_code_value !~ '^[A-Z0-9_]{1,128}$'
     OR retryable IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_FAILURE_INVALID';
  END IF;
  SELECT * INTO job
  FROM iot.sensor_extraction_jobs AS candidate
  WHERE candidate.job_id = target_job
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF job.status NOT IN ('RUNNING')
     OR job.attempts <> target_attempt
     OR job.lease_token IS DISTINCT FROM target_lease
     OR job.lease_until IS NULL
     OR job.lease_until <= clock_timestamp() THEN
    RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_LEASE_INVALID';
  END IF;
  final_error_code := error_code_value;
  IF job.provider_attempt_started_at IS NOT NULL THEN
    -- Once the marker is durable, the provider may have accepted the request;
    -- never turn an expired/crashed invocation into an automatic resubmit.
    next_status := 'FAILED';
    final_error_code := 'AI_PROVIDER_RESULT_UNCERTAIN';
  ELSIF retryable AND job.attempts < job.max_attempts THEN
    next_status := 'PENDING';
  ELSE
    next_status := 'FAILED';
  END IF;
  UPDATE iot.sensor_extraction_jobs
  SET status = next_status,
      error_code = final_error_code,
      lease_until = NULL,
      lease_token = NULL,
      worker_id = NULL,
      updated_at = clock_timestamp(),
      revision = job.revision + 1
  WHERE job_id = target_job;
  RETURN service_rpc.sensor_extraction_worker_job_json(target_job);
END
$$;

ALTER FUNCTION service_rpc.sensor_extraction_worker_job_json(UUID)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_claim(TEXT)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_document(UUID,INTEGER,UUID)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_complete(UUID,INTEGER,UUID,JSONB,UUID,TEXT)
  OWNER TO huahai_sensor_document_rpc_owner;
ALTER FUNCTION service_rpc.sensor_document_extraction_fail(UUID,INTEGER,UUID,TEXT,BOOLEAN)
  OWNER TO huahai_sensor_document_rpc_owner;
REVOKE ALL ON FUNCTION
  service_rpc.sensor_extraction_worker_job_json(UUID),
  service_rpc.sensor_document_extraction_claim(TEXT),
  service_rpc.sensor_document_extraction_document(UUID,INTEGER,UUID),
  service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT),
  service_rpc.sensor_document_extraction_complete(UUID,INTEGER,UUID,JSONB,UUID,TEXT),
  service_rpc.sensor_document_extraction_fail(UUID,INTEGER,UUID,TEXT,BOOLEAN)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  service_rpc.sensor_document_extraction_claim(TEXT),
  service_rpc.sensor_document_extraction_document(UUID,INTEGER,UUID),
  service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT),
  service_rpc.sensor_document_extraction_complete(UUID,INTEGER,UUID,JSONB,UUID,TEXT),
  service_rpc.sensor_document_extraction_fail(UUID,INTEGER,UUID,TEXT,BOOLEAN)
  TO huahai_sensor_document_worker;

ALTER FUNCTION admin_rpc.sensor_document_evidence_json(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_json(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_extraction_job_json(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_list(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_get(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_content_get(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_extraction_get(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_document_upload(JSONB,BYTEA,TEXT,TEXT,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_extraction_enqueue(UUID,BIGINT,TEXT,TEXT,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_extraction_claim(TEXT) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_extraction_complete(UUID,JSONB,UUID,TEXT) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_extraction_fail(UUID,TEXT,BOOLEAN) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION
  admin_rpc.sensor_document_list(UUID), admin_rpc.sensor_document_get(UUID),
  admin_rpc.sensor_document_content_get(UUID),
  admin_rpc.sensor_extraction_get(UUID), admin_rpc.sensor_document_upload(JSONB,BYTEA,TEXT,TEXT,UUID),
  admin_rpc.sensor_extraction_enqueue(UUID,BIGINT,TEXT,TEXT,UUID),
  admin_rpc.sensor_extraction_claim(TEXT), admin_rpc.sensor_extraction_complete(UUID,JSONB,UUID,TEXT),
  admin_rpc.sensor_extraction_fail(UUID,TEXT,BOOLEAN)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_document_list(UUID), admin_rpc.sensor_document_get(UUID),
  admin_rpc.sensor_document_content_get(UUID),
  admin_rpc.sensor_extraction_get(UUID), admin_rpc.sensor_document_upload(JSONB,BYTEA,TEXT,TEXT,UUID),
  admin_rpc.sensor_extraction_enqueue(UUID,BIGINT,TEXT,TEXT,UUID)
  TO huahai_admin_login;

COMMIT;
