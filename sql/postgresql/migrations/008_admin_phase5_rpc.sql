\set ON_ERROR_STOP on

-- Phase 5 production administration RPC: append-only telemetry corrections,
-- versioned protocol-registry governance, and deterministic database-local
-- export candidates.  It deliberately does not register TDengine query/delete,
-- OSS signing/upload, external attestation, or any feeder execution RPC.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
DECLARE expected_phase4_checksum CONSTANT TEXT := encode(public.digest(
  '007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination', 'sha256'), 'hex');
DECLARE expected_phase5_checksum CONSTANT TEXT := encode(public.digest(
  '008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export', 'sha256'), 'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='007_admin_phase4_rpc' AND status='APPLIED'
      AND contract_checksum=expected_phase4_checksum) THEN
    RAISE EXCEPTION '008 requires exact APPLIED 007_admin_phase4_rpc v3 contract';
  END IF;
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
    WHERE migration_key='008_admin_phase5_rpc';
  IF installed_checksum IS NOT NULL AND installed_checksum<>expected_phase5_checksum THEN
    RAISE EXCEPTION '008_admin_phase5_rpc checksum mismatch';
  END IF;
END
$$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Preserve every Phase 1–4 mapping and add the Phase 5 repository actions.
-- authorize_request fails closed when this function returns NULL.
CREATE OR REPLACE FUNCTION iam.permission_for_admin_action(target_action TEXT)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT CASE target_action
    WHEN 'organization.read' THEN 'organization:read'
    WHEN 'organization.create' THEN 'organization:update'
    WHEN 'organization.update' THEN 'organization:update'
    WHEN 'organization.transition' THEN 'organization:update'
    WHEN 'station.read' THEN 'station:read'
    WHEN 'station.create' THEN 'station:update'
    WHEN 'station.update' THEN 'station:update'
    WHEN 'station.transition' THEN 'station:update'
    WHEN 'gateway.read' THEN 'gateway:read'
    WHEN 'gateway.create' THEN 'gateway:update'
    WHEN 'gateway.update' THEN 'gateway:update'
    WHEN 'gateway.quarantine' THEN 'gateway:update'
    WHEN 'gateway.credential.register_hash' THEN 'gateway:credential:rotate'
    WHEN 'gateway.activate' THEN 'gateway:activate'
    WHEN 'gateway.revoke' THEN 'gateway:revoke'
    WHEN 'sensor.read' THEN 'sensor:read'
    WHEN 'sensor.create' THEN 'sensor:update'
    WHEN 'sensor.update' THEN 'sensor:update'
    WHEN 'sensor.transition' THEN 'sensor:update'
    WHEN 'sensor.calibrate' THEN 'sensor:calibrate'
    WHEN 'metric.read' THEN 'metric:read'
    WHEN 'metric.change' THEN 'metric:change'
    WHEN 'audit.read' THEN 'audit:read'
    WHEN 'audit.export' THEN 'audit:export'
    WHEN 'admin_job.read' THEN 'admin_job:read'
    WHEN 'telemetry.read' THEN 'telemetry:read'
    WHEN 'telemetry.correct' THEN 'telemetry:correct'
    WHEN 'batch.read' THEN 'batch:read'
    WHEN 'batch.create' THEN 'batch:update'
    WHEN 'batch.update' THEN 'batch:update'
    WHEN 'batch.transition' THEN 'batch:update'
    WHEN 'batch.cancel' THEN 'batch:cancel'
    WHEN 'inspection.read' THEN 'inspection:read'
    WHEN 'inspection.create' THEN 'inspection:create'
    WHEN 'inspection.revise' THEN 'inspection:create'
    WHEN 'inspection.cancel' THEN 'inspection:create'
    WHEN 'inspection.attachment.register' THEN 'inspection:create'
    WHEN 'inspection.finalize' THEN 'inspection:finalize'
    WHEN 'alert.read' THEN 'alert:read'
    WHEN 'alert.ack' THEN 'alert:ack'
    WHEN 'alert.resolve' THEN 'alert:dispose'
    WHEN 'alert.suppress' THEN 'alert:dispose'
    WHEN 'advice.read' THEN 'advice:read'
    WHEN 'advice.review' THEN 'advice:review'
    WHEN 'feeding.read' THEN 'feeding:read'
    WHEN 'feeding.plan.create' THEN 'advice:create'
    WHEN 'feeding.plan.submit' THEN 'advice:create'
    WHEN 'feeding.plan.review' THEN 'feeding:review'
    WHEN 'feeding.command.prepare' THEN 'feeding:prepare'
    WHEN 'feeding.safety_lock.create' THEN 'feeding:safety_lock'
    WHEN 'feeding.safety_lock.release_request' THEN 'feeding:safety_release'
    WHEN 'feeding.safety_lock.release' THEN 'feeding:safety_release'
    ELSE NULL END
$$;

-- Correction bindings are stored beside the immutable correction content so a
-- later review proves exactly which observation and chain leaf was approved.
ALTER TABLE iot.telemetry_corrections
  ADD COLUMN IF NOT EXISTS target_object_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS payload_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS scope_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS base_version BIGINT NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS submitted_leaf_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS review_request_consumed_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;

-- The Phase 0 column-level UNIQUE constraints also covered rejected/pending
-- children, which could permanently occupy a parent. Only an APPROVED child is
-- a chain edge; concurrent pending reviews are resolved by the approval lock
-- and leaf revalidation below.
ALTER TABLE iot.telemetry_corrections
  DROP CONSTRAINT IF EXISTS telemetry_corrections_supersedes_correction_id_key,
  DROP CONSTRAINT IF EXISTS telemetry_corrections_revokes_correction_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS telemetry_corrections_one_approved_supersession_uq
  ON iot.telemetry_corrections(supersedes_correction_id)
  WHERE status='APPROVED' AND supersedes_correction_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS telemetry_corrections_one_approved_revocation_uq
  ON iot.telemetry_corrections(revokes_correction_id)
  WHERE status='APPROVED' AND revokes_correction_id IS NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='phase5_correction_binding_ck'
    AND conrelid='iot.telemetry_corrections'::regclass) THEN
    ALTER TABLE iot.telemetry_corrections ADD CONSTRAINT phase5_correction_binding_ck CHECK (
      (target_object_hash IS NULL AND payload_hash IS NULL AND scope_hash IS NULL
        AND submitted_leaf_hash IS NULL)
      OR (target_object_hash ~ '^[0-9a-f]{64}$' AND payload_hash ~ '^[0-9a-f]{64}$'
        AND scope_hash ~ '^[0-9a-f]{64}$' AND submitted_leaf_hash ~ '^[0-9a-f]{64}$'
        AND base_version > 0 AND version > 0)
    ) NOT VALID;
  END IF;
END
$$;

-- Proposed protocol snapshots cannot be stored in metric_definition_versions
-- before ADD is applied because that table intentionally references the frozen
-- current registry.  This immutable candidate table is the review envelope.
CREATE TABLE IF NOT EXISTS iot.metric_change_candidates (
  request_id UUID PRIMARY KEY REFERENCES iam.change_requests(request_id),
  action TEXT NOT NULL CHECK (action IN ('ADD','CHANGE','DEPRECATE')),
  code INTEGER NOT NULL CHECK (code BETWEEN 10000 AND 99999),
  proposed_version_no INTEGER NOT NULL CHECK (proposed_version_no > 0),
  direction_domain TEXT NOT NULL CHECK (
    direction_domain IN ('DISPLAY','CONTROL','STATION_REPORT','TERMINAL_REPORT')),
  name TEXT NOT NULL CHECK (btrim(name)<>''),
  unit VARCHAR(24),
  value_type VARCHAR(16) NOT NULL CHECK (value_type IN ('NUMBER','INTEGER','STRING','BOOLEAN','JSON')),
  recommended_interval_seconds INTEGER CHECK (recommended_interval_seconds > 0),
  display_interval_seconds INTEGER CHECK (display_interval_seconds > 0),
  valid_min DOUBLE PRECISION,
  valid_max DOUBLE PRECISION,
  allowed_station_types TEXT[] NOT NULL DEFAULT '{}',
  registry_status TEXT NOT NULL CHECK (
    registry_status IN ('ACTIVE','PENDING_CONFIRMATION','TEST_ONLY','DEPRECATED')),
  protocol_version VARCHAR(16) NOT NULL CHECK (btrim(protocol_version)<>''),
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
  source_document_ref TEXT NOT NULL CHECK (btrim(source_document_ref)<>''),
  compatibility_plan TEXT,
  schema_change_required BOOLEAN NOT NULL DEFAULT false CHECK (NOT schema_change_required),
  snapshot_hash CHAR(64) NOT NULL CHECK (snapshot_hash ~ '^[0-9a-f]{64}$'),
  production_eligible BOOLEAN NOT NULL,
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL,
  CHECK (valid_min IS NULL OR valid_max IS NULL OR valid_min<=valid_max),
  CHECK (
    (code BETWEEN 20000 AND 29999 AND direction_domain='DISPLAY') OR
    (code BETWEEN 30000 AND 39999 AND direction_domain='CONTROL') OR
    (code BETWEEN 40000 AND 49999 AND direction_domain='STATION_REPORT') OR
    (code BETWEEN 60000 AND 69999 AND direction_domain='TERMINAL_REPORT')
  ),
  UNIQUE(code, proposed_version_no),
  UNIQUE(code, snapshot_hash)
);

ALTER TABLE iot.admin_jobs
  ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS iot.admin_job_artifacts (
  artifact_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID NOT NULL UNIQUE REFERENCES iot.admin_jobs(job_id),
  manifest JSONB NOT NULL CHECK (jsonb_typeof(manifest)='object'),
  manifest_sha256 CHAR(64) NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
  classification TEXT NOT NULL CHECK (
    classification IN ('TEST_ONLY','AI_DERIVED_UNVERIFIED','FIELD_UNVERIFIED','PRODUCTION_EVIDENCE_CANDIDATE')),
  production_attestation_eligible BOOLEAN NOT NULL DEFAULT false,
  oss_upload_status TEXT NOT NULL DEFAULT 'NOT_ATTEMPTED' CHECK (oss_upload_status='NOT_ATTEMPTED'),
  signature_status TEXT NOT NULL DEFAULT 'NOT_CONFIGURED' CHECK (signature_status='NOT_CONFIGURED'),
  attestation_status TEXT NOT NULL DEFAULT 'NOT_SUBMITTED' CHECK (attestation_status='NOT_SUBMITTED'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(manifest_sha256, job_id)
);

-- Field acceptance is a separate append-only fact. It cannot be inferred from
-- a DEVICE label and this migration intentionally exposes no runtime write RPC
-- for it. Controlled commissioning/import tooling may append it as the schema
-- release principal after verifying the real device and evidence hash.
CREATE TABLE IF NOT EXISTS iot.observation_field_verifications (
  verification_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  observation_event_id UUID NOT NULL UNIQUE REFERENCES iot.observation_events(event_id),
  verification_method TEXT NOT NULL CHECK (verification_method='FIELD_ACCEPTANCE'),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  verified_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  verified_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE iot.metric_change_candidates OWNER TO huahai_schema_owner;
ALTER TABLE iot.admin_job_artifacts OWNER TO huahai_schema_owner;
ALTER TABLE iot.observation_field_verifications OWNER TO huahai_schema_owner;

CREATE OR REPLACE FUNCTION iot.reject_phase5_immutable_mutation()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
  RAISE EXCEPTION '% is immutable Phase 5 evidence',TG_TABLE_SCHEMA||'.'||TG_TABLE_NAME;
END
$$;

DROP TRIGGER IF EXISTS metric_change_candidates_immutable ON iot.metric_change_candidates;
CREATE TRIGGER metric_change_candidates_immutable BEFORE UPDATE OR DELETE
  ON iot.metric_change_candidates FOR EACH ROW EXECUTE FUNCTION iot.reject_phase5_immutable_mutation();
DROP TRIGGER IF EXISTS admin_job_artifacts_immutable ON iot.admin_job_artifacts;
CREATE TRIGGER admin_job_artifacts_immutable BEFORE UPDATE OR DELETE
  ON iot.admin_job_artifacts FOR EACH ROW EXECUTE FUNCTION iot.reject_phase5_immutable_mutation();
DROP TRIGGER IF EXISTS observation_field_verifications_immutable ON iot.observation_field_verifications;
CREATE TRIGGER observation_field_verifications_immutable BEFORE UPDATE OR DELETE
  ON iot.observation_field_verifications FOR EACH ROW
  EXECUTE FUNCTION iot.reject_phase5_immutable_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_phase5_correction_binding()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
  IF TG_OP='INSERT' AND NEW.target_object_hash IS NOT NULL THEN
    IF NEW.status<>'PENDING_REVIEW' OR NEW.version<>1 OR NEW.review_request_consumed_at IS NOT NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:CORRECTION_STATE_INVALID'; END IF;
    RETURN NEW;
  END IF;
  IF TG_OP='UPDATE' AND OLD.target_object_hash IS NOT NULL THEN
    IF NEW.target_object_hash IS DISTINCT FROM OLD.target_object_hash
      OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash
      OR NEW.scope_hash IS DISTINCT FROM OLD.scope_hash
      OR NEW.base_version IS DISTINCT FROM OLD.base_version
      OR NEW.submitted_leaf_hash IS DISTINCT FROM OLD.submitted_leaf_hash
      OR NEW.version<>OLD.version+1 THEN
      RAISE EXCEPTION 'HUAI_REASON:CORRECTION_BINDING_IMMUTABLE'; END IF;
    IF OLD.status<>'PENDING_REVIEW' OR NEW.status NOT IN ('APPROVED','REJECTED')
      OR NEW.review_request_consumed_at IS NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:CORRECTION_STATE_INVALID'; END IF;
  END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS phase5_correction_binding_guard ON iot.telemetry_corrections;
CREATE TRIGGER phase5_correction_binding_guard BEFORE INSERT OR UPDATE
  ON iot.telemetry_corrections FOR EACH ROW EXECUTE FUNCTION iot.enforce_phase5_correction_binding();

CREATE OR REPLACE FUNCTION iam.phase5_capability_action_is(expected_actions TEXT[])
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS (SELECT 1 FROM iam.request_capabilities AS capability
    WHERE capability.backend_pid=pg_backend_pid()
      AND capability.transaction_id=txid_current()
      AND capability.action=ANY(expected_actions))
$$;

-- These Phase 5 tables are reachable only inside an authorized SECURITY
-- DEFINER RPC. Runtime roles retain only the reads their existing workers need;
-- the data-RPC owner does not receive an unconditional service-policy bypass.
ALTER TABLE iot.telemetry_corrections ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.telemetry_corrections FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.metric_definition_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.metric_definition_versions FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.metric_change_candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.metric_change_candidates FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_job_artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_job_artifacts FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.observation_field_verifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.observation_field_verifications FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS phase5_service_corrections ON iot.telemetry_corrections;
CREATE POLICY phase5_service_corrections ON iot.telemetry_corrections USING (
  current_user IN ('huahai_ai','huahai_backup'))
WITH CHECK (current_user='huahai_backup');
DROP POLICY IF EXISTS phase5_admin_corrections ON iot.telemetry_corrections;
CREATE POLICY phase5_admin_corrections ON iot.telemetry_corrections
  USING (iam.capability_allows_station(station_id))
  WITH CHECK (iam.capability_allows_station(station_id));
DROP POLICY IF EXISTS phase5_service_metric_versions ON iot.metric_definition_versions;
CREATE POLICY phase5_service_metric_versions ON iot.metric_definition_versions USING (
  current_user IN ('huahai_ingest','huahai_worker',
    'huahai_api','huahai_ai','huahai_backup','huahai_runtime'))
WITH CHECK (current_user='huahai_backup');
DROP POLICY IF EXISTS phase5_admin_metric_versions ON iot.metric_definition_versions;
CREATE POLICY phase5_admin_metric_versions ON iot.metric_definition_versions
  USING (iam.phase5_capability_action_is(ARRAY['metric.read','metric.change']))
  WITH CHECK (iam.phase5_capability_action_is(ARRAY['metric.change']));
DROP POLICY IF EXISTS phase5_admin_metric_candidates ON iot.metric_change_candidates;
CREATE POLICY phase5_admin_metric_candidates ON iot.metric_change_candidates
  USING (current_user='huahai_backup'
    OR iam.phase5_capability_action_is(ARRAY['metric.read','metric.change']))
  WITH CHECK (current_user='huahai_backup'
    OR iam.phase5_capability_action_is(ARRAY['metric.change']));
DROP POLICY IF EXISTS phase5_admin_jobs ON iot.admin_jobs;
CREATE POLICY phase5_admin_jobs ON iot.admin_jobs
  USING (current_user='huahai_backup' OR (
    iam.phase5_capability_action_is(ARRAY['admin_job.read','audit.export'])
    AND organization_id IS NOT NULL AND iam.capability_allows(organization_id,station_id)))
  WITH CHECK (current_user='huahai_backup' OR (
    iam.phase5_capability_action_is(ARRAY['audit.export'])
    AND organization_id IS NOT NULL AND iam.capability_allows(organization_id,station_id)));
DROP POLICY IF EXISTS phase5_admin_job_artifacts ON iot.admin_job_artifacts;
CREATE POLICY phase5_admin_job_artifacts ON iot.admin_job_artifacts
  USING (current_user='huahai_backup' OR (
    iam.phase5_capability_action_is(ARRAY['admin_job.read','audit.export'])
    AND EXISTS (SELECT 1 FROM iot.admin_jobs AS job WHERE job.job_id=admin_job_artifacts.job_id)))
  WITH CHECK (current_user='huahai_backup' OR (
    iam.phase5_capability_action_is(ARRAY['audit.export'])
    AND EXISTS (SELECT 1 FROM iot.admin_jobs AS job WHERE job.job_id=admin_job_artifacts.job_id)));
DROP POLICY IF EXISTS phase5_service_observation_verifications ON iot.observation_field_verifications;
CREATE POLICY phase5_service_observation_verifications ON iot.observation_field_verifications
  USING (current_user IN ('huahai_schema_owner','huahai_backup'))
  WITH CHECK (current_user IN ('huahai_schema_owner','huahai_backup'));
DROP POLICY IF EXISTS phase5_admin_observation_verifications ON iot.observation_field_verifications;
CREATE POLICY phase5_admin_observation_verifications ON iot.observation_field_verifications
  USING (iam.capability_allows_station((SELECT event.station_id
    FROM iot.observation_events AS event
    WHERE event.event_id=observation_field_verifications.observation_event_id)));

-- JSON and binding helpers -------------------------------------------------

CREATE OR REPLACE FUNCTION admin_rpc.phase5_direction_for(code_value INTEGER)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT CASE
    WHEN code_value BETWEEN 20000 AND 29999 THEN 'DISPLAY'
    WHEN code_value BETWEEN 30000 AND 39999 THEN 'CONTROL'
    WHEN code_value BETWEEN 40000 AND 49999 THEN 'STATION_REPORT'
    WHEN code_value BETWEEN 60000 AND 69999 THEN 'TERMINAL_REPORT'
    ELSE NULL END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_observation_json(identifier UUID)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog,iot AS $$
  SELECT jsonb_build_object(
    'event_id',event.event_id,'ingest_message_id',event.ingest_message_id,
    'station_id',event.station_id,'gateway_id',message.gateway_id,'sensor_id',sensor.sensor_id,
    'metric_code',event.metric_code,'observed_at',event.observed_at,'value_text',event.value_text,
    'source_type',event.source_type,'quality',event.quality,'time_source',event.time_source,
    'trace_id',message.trace_id,'import_batch',event.metadata->>'import_batch',
    'metadata',event.metadata,'version',1,'field_verified',EXISTS (
      SELECT 1 FROM iot.observation_field_verifications AS verification
      WHERE verification.observation_event_id=event.event_id))
  FROM iot.observation_events AS event
  JOIN iot.ingest_messages AS message ON message.message_id=event.ingest_message_id
  LEFT JOIN LATERAL (
    SELECT candidate.sensor_id FROM iot.sensors AS candidate
    WHERE candidate.gateway_id=message.gateway_id AND candidate.metric_code=event.metric_code
    ORDER BY CASE candidate.status WHEN 'ACTIVE' THEN 0 ELSE 1 END,candidate.sensor_id LIMIT 1
  ) AS sensor ON true
  WHERE event.event_id=identifier
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_current_correction_leaf(
  observation_identifier UUID, correction_type_value TEXT
) RETURNS iot.telemetry_corrections LANGUAGE plpgsql STABLE
SET search_path=pg_catalog,iot AS $$
DECLARE result iot.telemetry_corrections%ROWTYPE; DECLARE leaf_count INTEGER;
BEGIN
  SELECT count(*),min(correction_id::text)::uuid INTO leaf_count,result.correction_id
  FROM iot.telemetry_corrections AS candidate
  WHERE candidate.observation_event_id=observation_identifier
    AND candidate.correction_type=correction_type_value AND candidate.status='APPROVED'
    AND candidate.target_object_hash IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM iot.telemetry_corrections AS child
      WHERE child.status='APPROVED' AND child.target_object_hash IS NOT NULL
        AND (child.supersedes_correction_id=candidate.correction_id
          OR child.revokes_correction_id=candidate.correction_id));
  IF leaf_count>1 THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_CHAIN_FORKED'; END IF;
  IF leaf_count=1 THEN SELECT * INTO result FROM iot.telemetry_corrections
    WHERE correction_id=result.correction_id; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_correction_leaf_hash(row_value iot.telemetry_corrections)
RETURNS CHAR(64) LANGUAGE SQL STABLE SET search_path=pg_catalog AS $$
  SELECT encode(public.digest(CASE WHEN row_value.correction_id IS NULL
    THEN jsonb_build_object('leaf',NULL)::text
    ELSE jsonb_build_object('correction_id',row_value.correction_id,
      'payload_hash',row_value.payload_hash,'version',row_value.version,'status',row_value.status)::text
    END,'sha256'),'hex')::char(64)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_correction_json(row_value iot.telemetry_corrections)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog,iot AS $$
  SELECT jsonb_build_object(
    'correction_id',row_value.correction_id,'observation_event_id',row_value.observation_event_id,
    'ingest_message_id',row_value.ingest_message_id,'station_id',row_value.station_id,
    'sensor_id',row_value.sensor_id,'metric_code',row_value.metric_code,
    'observed_at',row_value.observed_at,'original_value',event.value_text,
    'original_source_type',event.source_type,'original_quality',event.quality,
    'original_trace_id',coalesce(row_value.original_trace_id,message.trace_id),
    'correction_type',row_value.correction_type,'operation',row_value.operation,
    'replacement_quality',row_value.replacement_quality,'corrected_value',row_value.corrected_value,
    'reason',row_value.reason,'evidence_hash',row_value.evidence_hash,
    'supersedes_correction_id',row_value.supersedes_correction_id,
    'revokes_correction_id',row_value.revokes_correction_id,
    'target_object_hash',row_value.target_object_hash,'payload_hash',row_value.payload_hash,
    'scope_hash',row_value.scope_hash,'base_version',row_value.base_version,
    'submitted_leaf_hash',row_value.submitted_leaf_hash,'status',row_value.status,
    'submitted_by',row_value.submitted_by,'created_at',row_value.created_at,
    'approved_by',row_value.approved_by,'reviewed_at',row_value.reviewed_at,
    'review_request_consumed_at',row_value.review_request_consumed_at,'version',row_value.version)
  FROM iot.observation_events AS event
  JOIN iot.ingest_messages AS message ON message.message_id=event.ingest_message_id
  WHERE event.event_id=row_value.observation_event_id
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_metric_snapshot_json(
  code_value INTEGER,version_value INTEGER,direction_value TEXT,name_value TEXT,unit_value TEXT,
  value_type_value TEXT,recommended_value INTEGER,display_value INTEGER,valid_min_value DOUBLE PRECISION,
  valid_max_value DOUBLE PRECISION,station_types_value TEXT[],registry_status_value TEXT,
  protocol_value TEXT,metadata_value JSONB,source_value TEXT,compatibility_value TEXT,
  snapshot_hash_value CHAR(64),production_eligible_value BOOLEAN,effective_value BOOLEAN,
  created_by_value UUID,created_at_value TIMESTAMPTZ,status_value TEXT
) RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT jsonb_build_object('code',code_value,'version_no',version_value,
    'direction_domain',direction_value,'name',name_value,'unit',unit_value,
    'value_type',value_type_value,'recommended_interval_seconds',recommended_value,
    'display_interval_seconds',display_value,'valid_min',valid_min_value,'valid_max',valid_max_value,
    'allowed_station_types',station_types_value,'registry_status',registry_status_value,
    'protocol_version',protocol_value,'metadata',metadata_value,
    'source_document_ref',source_value,'compatibility_plan',compatibility_value,
    'snapshot_hash',snapshot_hash_value,'production_eligible',production_eligible_value,
    'effective',effective_value,'created_by',created_by_value,'created_at',created_at_value,
    'status',status_value)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_metric_version_json(row_value iot.metric_definition_versions)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog AS $$
  SELECT admin_rpc.phase5_metric_snapshot_json(row_value.code,row_value.version_no,
    row_value.direction_domain,row_value.name,row_value.unit,row_value.value_type,
    row_value.recommended_interval_seconds,row_value.display_interval_seconds,
    row_value.valid_min,row_value.valid_max,row_value.allowed_station_types,
    row_value.registry_status,row_value.protocol_version,row_value.metadata,
    row_value.source_document_ref,row_value.compatibility_plan,row_value.snapshot_hash,
    row_value.registry_status='ACTIVE' AND mod(row_value.code,100) NOT BETWEEN 90 AND 99,
    row_value.status='EFFECTIVE',row_value.created_by,row_value.created_at,row_value.status)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_metric_candidate_json(row_value iot.metric_change_candidates)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog AS $$
  SELECT admin_rpc.phase5_metric_snapshot_json(row_value.code,row_value.proposed_version_no,
    row_value.direction_domain,row_value.name,row_value.unit,row_value.value_type,
    row_value.recommended_interval_seconds,row_value.display_interval_seconds,
    row_value.valid_min,row_value.valid_max,row_value.allowed_station_types,
    row_value.registry_status,row_value.protocol_version,row_value.metadata,
    row_value.source_document_ref,row_value.compatibility_plan,row_value.snapshot_hash,
    row_value.production_eligible,false,row_value.created_by,row_value.created_at,'DRAFT')
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_metric_request_json(identifier UUID)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog,iam,iot AS $$
  SELECT jsonb_build_object('request_id',request.request_id,'action',candidate.action,
    'code',candidate.code,'direction_domain',candidate.direction_domain,
    'proposed_version',admin_rpc.phase5_metric_candidate_json(candidate),
    'base_version',coalesce(request.base_version,0),'payload_hash',request.payload_hash,
    'object_hash',request.evidence_hash,'scope_hash',request.scope_hash,'status',request.status,
    'submitted_by',request.submitted_by,'submitted_at',request.submitted_at,
    'review',(SELECT jsonb_build_object('reviewer_id',review.reviewer_id,
      'decision',CASE review.decision WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END,
      'payload_hash',review.payload_hash,'object_hash',review.evidence_hash,
      'scope_hash',review.scope_hash,'base_version',coalesce(review.base_version,0),
      'reviewed_at',review.reviewed_at) FROM iam.change_request_reviews AS review
      WHERE review.request_id=request.request_id ORDER BY review.sequence_no LIMIT 1),
    'applied_by',request.applied_by,'applied_at',request.applied_at,
    'application_result_hash',request.application_result_hash,
    'application_consumed_at',application.consumed_at,'version',request.version)
  FROM iam.change_requests AS request
  JOIN iot.metric_change_candidates AS candidate ON candidate.request_id=request.request_id
  LEFT JOIN iam.change_request_applications AS application ON application.request_id=request.request_id
  WHERE request.request_id=identifier
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_job_json(row_value iot.admin_jobs,include_manifest BOOLEAN)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog,iot AS $$
  SELECT jsonb_build_object('job_id',row_value.job_id,'job_type',row_value.job_type,
    'organization_id',row_value.organization_id,'station_id',row_value.station_id,
    'input_hash',row_value.input_hash,'plan_hash',row_value.plan_hash,'status',row_value.status,
    'created_by',row_value.created_by,'created_at',row_value.created_at,
    'started_at',row_value.started_at,'finished_at',row_value.finished_at,
    'error_code',row_value.error_code,'attempts',row_value.attempts,'version',row_value.version,
    'artifact',(SELECT jsonb_build_object('manifest_sha256',artifact.manifest_sha256,
      'classification',artifact.classification,
      'production_attestation_eligible',artifact.production_attestation_eligible,
      'oss_upload_status',artifact.oss_upload_status,'signature_status',artifact.signature_status,
      'oss_object_ref',NULL,'signature',NULL,
      'manifest',CASE WHEN include_manifest THEN artifact.manifest ELSE NULL END)
      FROM iot.admin_job_artifacts AS artifact WHERE artifact.job_id=row_value.job_id),
    'cleanup_plan',NULL)
$$;

-- Bounded keyset reads ----------------------------------------------------

CREATE OR REPLACE FUNCTION admin_rpc.get_phase5_observation(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE parsed UUID; DECLARE station_value UUID; DECLARE organization_value UUID;
BEGIN
  PERFORM iam.require_capability('telemetry.read');
  IF identifier !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN RETURN NULL; END IF;
  parsed:=identifier::uuid;
  SELECT event.station_id,station.organization_id INTO station_value,organization_value
    FROM iot.observation_events AS event JOIN iot.stations AS station
      ON station.station_id=event.station_id WHERE event.event_id=parsed;
  IF station_value IS NULL THEN RETURN NULL; END IF;
  IF NOT iam.capability_allows(organization_value,station_value)
    THEN RETURN NULL; END IF;
  RETURN admin_rpc.phase5_observation_json(parsed);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_phase5_corrections(
  after_value TEXT,limit_value INTEGER,station_value TEXT,observation_value TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE parsed_station UUID; DECLARE parsed_observation UUID;
BEGIN
  PERFORM iam.require_capability('telemetry.read');
  IF limit_value<1 OR limit_value>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF station_value IS NOT NULL THEN parsed_station:=station_value::uuid; END IF;
  IF observation_value IS NOT NULL THEN parsed_observation:=observation_value::uuid; END IF;
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.phase5_correction_json(item)
      ORDER BY item.correction_id::text)
    FROM (SELECT correction.* FROM iot.telemetry_corrections AS correction
      WHERE correction.target_object_hash IS NOT NULL
        AND correction.correction_id::text>coalesce(after_value,'')
        AND (parsed_station IS NULL OR correction.station_id=parsed_station)
        AND (parsed_observation IS NULL OR correction.observation_event_id=parsed_observation)
      ORDER BY correction.correction_id::text LIMIT limit_value+1) AS item),'[]'::jsonb);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_phase5_correction(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE item iot.telemetry_corrections%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('telemetry.read');
  IF identifier !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN RETURN NULL; END IF;
  SELECT * INTO item FROM iot.telemetry_corrections
    WHERE correction_id=identifier::uuid AND target_object_hash IS NOT NULL;
  IF item.correction_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.phase5_correction_json(item);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_phase5_metric_versions(
  code_value INTEGER,after_value TEXT,limit_value INTEGER
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE after_version BIGINT:=0;
BEGIN
  PERFORM iam.require_capability('metric.read');
  IF limit_value<1 OR limit_value>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF coalesce(after_value,'')<>'' THEN
    IF after_value !~ '^[0-9]{20}$' THEN RAISE EXCEPTION 'HUAI_REASON:CURSOR_INVALID'; END IF;
    after_version:=after_value::bigint;
  END IF;
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.phase5_metric_version_json(item)
      ORDER BY item.version_no)
    FROM (SELECT version.* FROM iot.metric_definition_versions AS version
      WHERE version.code=code_value AND version.version_no>after_version
      ORDER BY version.version_no LIMIT limit_value+1) AS item),'[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_phase5_metric_requests(
  after_value TEXT,limit_value INTEGER,status_value TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
BEGIN
  PERFORM iam.require_capability('metric.read');
  IF limit_value<1 OR limit_value>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.phase5_metric_request_json(item.request_id)
      ORDER BY item.request_id::text)
    FROM (SELECT request.request_id FROM iam.change_requests AS request
      JOIN iot.metric_change_candidates AS candidate ON candidate.request_id=request.request_id
      WHERE request.request_id::text>coalesce(after_value,'')
        AND (status_value IS NULL OR request.status=status_value)
      ORDER BY request.request_id::text LIMIT limit_value+1) AS item),'[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_phase5_metric_request(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
BEGIN
  PERFORM iam.require_capability('metric.read');
  IF identifier !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN RETURN NULL; END IF;
  RETURN admin_rpc.phase5_metric_request_json(identifier::uuid);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_phase5_jobs(
  after_value TEXT,limit_value INTEGER,status_value TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
BEGIN
  PERFORM iam.require_capability('admin_job.read');
  IF limit_value<1 OR limit_value>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.phase5_job_json(item,false)
      ORDER BY item.job_id::text)
    FROM (SELECT job.* FROM iot.admin_jobs AS job
      WHERE job.job_type='AUDIT_EXPORT' AND job.job_id::text>coalesce(after_value,'')
        AND (status_value IS NULL OR job.status=status_value)
      ORDER BY job.job_id::text LIMIT limit_value+1) AS item),'[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_phase5_job(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE item iot.admin_jobs%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('admin_job.read');
  IF identifier !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    THEN RETURN NULL; END IF;
  SELECT * INTO item FROM iot.admin_jobs WHERE job_id=identifier::uuid AND job_type='AUDIT_EXPORT';
  IF item.job_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.phase5_job_json(item,true);
END
$$;

-- Writes ------------------------------------------------------------------

CREATE OR REPLACE FUNCTION admin_rpc.phase5_select_checker(
  maker UUID,organization_value UUID,station_value UUID,permission_value TEXT,
  platform_only BOOLEAN DEFAULT false
) RETURNS UUID LANGUAGE plpgsql STABLE SET search_path=pg_catalog,iam AS $$
DECLARE checker UUID;
BEGIN
  SELECT users.user_id INTO checker FROM iam.admin_users AS users
  JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
  JOIN iam.roles AS role ON role.role_id=binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
  WHERE users.user_id<>maker AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
    AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
        AND credential.revoked_at IS NULL)
    AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())
    AND role.status='ACTIVE' AND permission.permission_code=permission_value
    AND ((platform_only AND role.role_code='PLATFORM_SUPER_ADMIN') OR
      (NOT platform_only AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN')))
    AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
      organization_value IS NOT NULL AND EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
          AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))
      AND (station_value IS NULL OR NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
        OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
          WHERE scope.user_id=users.user_id AND scope.station_id=station_value
            AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))))
  ORDER BY CASE role.role_code WHEN 'REVIEWER' THEN 0 ELSE 1 END,users.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  RETURN checker;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_phase5_correction(
  observation_identifier TEXT,correction_type_value TEXT,operation_value TEXT,
  replacement_quality_value TEXT,corrected_value_value TEXT,reason_value TEXT,
  evidence_hash_value CHAR(64),supersedes_identifier TEXT,revokes_identifier TEXT,
  base_version_value BIGINT,actor_value UUID,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE observation_value JSONB; DECLARE leaf iot.telemetry_corrections%ROWTYPE;
DECLARE correction_id_value UUID:=gen_random_uuid(); DECLARE request_id_value UUID:=gen_random_uuid();
DECLARE checker UUID; DECLARE organization_value UUID; DECLARE station_value UUID;
DECLARE sensor_value UUID; DECLARE supersedes_value UUID; DECLARE revokes_value UUID;
DECLARE payload_value JSONB; DECLARE payload_hash_value CHAR(64); DECLARE object_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE leaf_hash_value CHAR(64); DECLARE cached JSONB;
DECLARE row_value iot.telemetry_corrections%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('telemetry.correct');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF observation_identifier !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    OR base_version_value<>1 THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  observation_value:=admin_rpc.phase5_observation_json(observation_identifier::uuid);
  IF observation_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  station_value:=(observation_value->>'station_id')::uuid;
  SELECT organization_id INTO organization_value FROM iot.stations WHERE station_id=station_value;
  IF organization_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF NOT iam.capability_allows(organization_value,station_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF correction_type_value NOT IN ('INVALIDATE','RECLASSIFY_QUALITY','REPLACE_DISPLAY_VALUE')
    OR operation_value NOT IN ('APPLY','REVOKE') OR btrim(coalesce(reason_value,''))=''
    OR evidence_hash_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_PAYLOAD_INVALID'; END IF;
  IF NOT ((correction_type_value='INVALIDATE' AND replacement_quality_value IS NULL AND corrected_value_value IS NULL)
    OR (correction_type_value='RECLASSIFY_QUALITY' AND replacement_quality_value IN ('GOOD','SUSPECT','BAD','MISSING')
      AND corrected_value_value IS NULL)
    OR (correction_type_value='REPLACE_DISPLAY_VALUE' AND replacement_quality_value IS NULL
      AND btrim(coalesce(corrected_value_value,''))<>'')) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_PAYLOAD_INVALID'; END IF;
  IF supersedes_identifier IS NOT NULL THEN supersedes_value:=supersedes_identifier::uuid; END IF;
  IF revokes_identifier IS NOT NULL THEN revokes_value:=revokes_identifier::uuid; END IF;
  IF (operation_value='REVOKE' AND (revokes_value IS NULL OR supersedes_value IS NOT NULL))
    OR (operation_value='APPLY' AND revokes_value IS NOT NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_PARENT_INVALID'; END IF;
  leaf:=admin_rpc.phase5_current_correction_leaf(observation_identifier::uuid,correction_type_value);
  IF leaf.correction_id IS NULL AND coalesce(supersedes_value,revokes_value) IS NOT NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_PARENT_NOT_CURRENT_LEAF'; END IF;
  IF leaf.correction_id IS NOT NULL AND coalesce(supersedes_value,revokes_value) IS DISTINCT FROM leaf.correction_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_CURRENT_LEAF_REQUIRED'; END IF;
  IF operation_value='REVOKE' AND leaf.operation IS DISTINCT FROM 'APPLY'
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVOKE_APPLY_LEAF_REQUIRED'; END IF;
  object_hash_value:=encode(public.digest(observation_value::text,'sha256'),'hex');
  scope_hash_value:=encode(public.digest(jsonb_build_object('station_id',station_value,
    'sensor_id',observation_value->>'sensor_id','metric_code',(observation_value->>'metric_code')::integer,
    'observation_event_id',observation_identifier::uuid)::text,'sha256'),'hex');
  leaf_hash_value:=admin_rpc.phase5_correction_leaf_hash(leaf);
  payload_value:=jsonb_build_object('correction_type',correction_type_value,'operation',operation_value,
    'replacement_quality',replacement_quality_value,'corrected_value',corrected_value_value,
    'reason',reason_value,'evidence_hash',evidence_hash_value,
    'supersedes_correction_id',supersedes_value,'revokes_correction_id',revokes_value);
  payload_hash_value:=encode(public.digest(payload_value::text,'sha256'),'hex');
  checker:=admin_rpc.phase5_select_checker(actor,organization_value,station_value,'telemetry:correct',false);
  INSERT INTO iam.change_requests(request_id,action,object_type,object_id,organization_id,station_id,
    payload,payload_hash,base_version,scope_hash,evidence_hash,plan_hash,approval_policy,status,
    expires_at,created_by,intended_applier_id,created_at)
  VALUES(request_id_value,'telemetry:correct','telemetry_correction',correction_id_value::text,
    organization_value,station_value,payload_value,payload_hash_value,base_version_value,
    scope_hash_value,object_hash_value,leaf_hash_value,jsonb_build_object('required_approvals',1),
    'DRAFT',occurred_at+interval '24 hours',actor,checker,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=actor,submitted_at=occurred_at
    WHERE request_id=request_id_value;
  sensor_value:=nullif(observation_value->>'sensor_id','')::uuid;
  INSERT INTO iot.telemetry_corrections(correction_id,station_id,sensor_id,metric_code,observed_at,
    ingest_message_id,observation_event_id,original_trace_id,correction_type,operation,
    replacement_quality,corrected_value,reason,evidence_hash,supersedes_correction_id,
    revokes_correction_id,status,submitted_by,change_request_id,created_at,target_object_hash,
    payload_hash,scope_hash,base_version,submitted_leaf_hash,version)
  VALUES(correction_id_value,station_value,sensor_value,(observation_value->>'metric_code')::integer,
    (observation_value->>'observed_at')::timestamptz,(observation_value->>'ingest_message_id')::uuid,
    observation_identifier::uuid,(observation_value->>'trace_id')::uuid,correction_type_value,
    operation_value,replacement_quality_value,corrected_value_value,reason_value,evidence_hash_value,
    supersedes_value,revokes_value,'PENDING_REVIEW',actor,request_id_value,occurred_at,
    object_hash_value,payload_hash_value,scope_hash_value,base_version_value,leaf_hash_value,1)
  RETURNING * INTO row_value;
  result:=admin_rpc.phase5_correction_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'telemetry_correction',
    correction_id_value::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.review_phase5_correction(
  identifier TEXT,expected_version BIGINT,decision_value TEXT,reviewer_value UUID,
  supplied_payload_hash CHAR(64),supplied_object_hash CHAR(64),supplied_scope_hash CHAR(64),
  supplied_leaf_hash CHAR(64),occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE row_value iot.telemetry_corrections%ROWTYPE;
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE leaf iot.telemetry_corrections%ROWTYPE;
DECLARE observation_value JSONB; DECLARE result_hash_value CHAR(64); DECLARE cached JSONB;
DECLARE before_value JSONB; DECLARE result JSONB; DECLARE review_decision TEXT;
BEGIN
  actor:=iam.require_capability('telemetry.correct');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO row_value FROM iot.telemetry_corrections WHERE correction_id=identifier::uuid
    AND target_object_hash IS NOT NULL FOR UPDATE;
  IF row_value.correction_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF row_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF row_value.status<>'PENDING_REVIEW' OR row_value.review_request_consumed_at IS NOT NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEW_ALREADY_CONSUMED'; END IF;
  IF actor=row_value.submitted_by THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_SELF_REVIEW_FORBIDDEN'; END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=row_value.change_request_id FOR UPDATE;
  IF request_value.status<>'PENDING_REVIEW' OR request_value.expires_at<=occurred_at
    OR request_value.intended_applier_id<>actor THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=request_value.created_by AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='telemetry:correct'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=request_value.created_by AND role.role_code='PLATFORM_SUPER_ADMIN'
      AND role.status='ACTIVE' AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) AND (
    NOT EXISTS (SELECT 1 FROM iam.user_organization_scopes scope
      WHERE scope.user_id=request_value.created_by
        AND scope.organization_id=request_value.organization_id
        AND scope.valid_from<=transaction_timestamp()
        AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))
    OR (EXISTS (SELECT 1 FROM iam.user_station_scopes any_scope
      WHERE any_scope.user_id=request_value.created_by
        AND any_scope.valid_from<=transaction_timestamp()
        AND (any_scope.valid_until IS NULL OR any_scope.valid_until>transaction_timestamp()))
      AND NOT EXISTS (SELECT 1 FROM iam.user_station_scopes scope
        WHERE scope.user_id=request_value.created_by AND scope.station_id=request_value.station_id
          AND scope.valid_from<=transaction_timestamp()
          AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp())))) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='telemetry:correct'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT iam.capability_allows(request_value.organization_id,request_value.station_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_DECISION_INVALID'; END IF;
  IF (supplied_payload_hash,supplied_object_hash,supplied_scope_hash,supplied_leaf_hash)
    IS DISTINCT FROM (row_value.payload_hash,row_value.target_object_hash,row_value.scope_hash,row_value.submitted_leaf_hash)
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEW_BINDING_MISMATCH'; END IF;
  observation_value:=admin_rpc.phase5_observation_json(row_value.observation_event_id);
  IF observation_value IS NULL OR encode(public.digest(observation_value::text,'sha256'),'hex')<>row_value.target_object_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_TARGET_CHANGED'; END IF;
  leaf:=admin_rpc.phase5_current_correction_leaf(row_value.observation_event_id,row_value.correction_type);
  IF admin_rpc.phase5_correction_leaf_hash(leaf)<>row_value.submitted_leaf_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_LEAF_CHANGED'; END IF;
  review_decision:=CASE decision_value WHEN 'APPROVED' THEN 'APPROVE' ELSE 'REJECT' END;
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(request_value.request_id,actor,1,review_decision,request_value.action,
    request_value.object_type,request_value.object_id,request_value.organization_id,
    request_value.station_id,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,request_value.plan_hash,
    request_value.intended_applier_id,occurred_at);
  before_value:=admin_rpc.phase5_correction_json(row_value);
  IF decision_value='APPROVED' THEN
    UPDATE iam.change_requests SET status='APPROVED' WHERE request_id=request_value.request_id;
    result_hash_value:=encode(public.digest(jsonb_build_object('correction_id',row_value.correction_id,
      'status','APPROVED','reviewer_id',actor)::text,'sha256'),'hex');
    UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
      application_result_hash=result_hash_value,apply_result_ref=row_value.correction_id::text
      WHERE request_id=request_value.request_id;
    PERFORM iam.consume_applied_change_request(request_value.request_id,request_value.action,
      request_value.object_type,request_value.object_id,request_value.organization_id,
      request_value.station_id,request_value.base_version,request_value.payload_hash,
      request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  ELSE
    UPDATE iam.change_requests SET status='REJECTED' WHERE request_id=request_value.request_id;
  END IF;
  UPDATE iot.telemetry_corrections SET status=decision_value,approved_by=actor,
    reviewed_at=occurred_at,review_request_consumed_at=occurred_at,version=version+1
    WHERE correction_id=row_value.correction_id RETURNING * INTO row_value;
  result:=admin_rpc.phase5_correction_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'telemetry_correction',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_phase5_metric_request(
  action_value TEXT,code_value INTEGER,direction_value TEXT,name_value TEXT,unit_value TEXT,
  value_type_value TEXT,recommended_value INTEGER,display_value INTEGER,valid_min_value DOUBLE PRECISION,
  valid_max_value DOUBLE PRECISION,station_types_value TEXT[],registry_status_value TEXT,
  protocol_value TEXT,metadata_value JSONB,source_value TEXT,compatibility_value TEXT,
  schema_change_value BOOLEAN,base_version_value INTEGER,actor_value UUID,
  occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_id_value UUID:=gen_random_uuid(); DECLARE checker UUID;
DECLARE current_version iot.metric_definition_versions%ROWTYPE; DECLARE next_version INTEGER;
DECLARE normalized_status TEXT:=upper(registry_status_value); DECLARE normalized_type TEXT:=upper(value_type_value);
DECLARE snapshot_value JSONB; DECLARE payload_hash_value CHAR(64); DECLARE object_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF action_value NOT IN ('ADD','CHANGE','DEPRECATE') OR schema_change_value
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DDL_FORBIDDEN'; END IF;
  IF admin_rpc.phase5_direction_for(code_value) IS NULL
    OR admin_rpc.phase5_direction_for(code_value)<>direction_value
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DIRECTION_DOMAIN_MISMATCH'; END IF;
  IF normalized_type NOT IN ('NUMBER','INTEGER','STRING','BOOLEAN','JSON')
    OR normalized_status NOT IN ('ACTIVE','PENDING_CONFIRMATION','TEST_ONLY','DEPRECATED')
    OR btrim(coalesce(name_value,''))='' OR btrim(coalesce(protocol_value,''))=''
    OR btrim(coalesce(source_value,''))='' OR jsonb_typeof(metadata_value)<>'object'
    OR (valid_min_value IS NOT NULL AND valid_max_value IS NOT NULL AND valid_min_value>valid_max_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SNAPSHOT_INVALID'; END IF;
  SELECT version.* INTO current_version FROM iot.metric_definitions AS definition
    JOIN iot.metric_definition_versions AS version ON version.version_id=definition.current_version_id
    WHERE definition.code=code_value FOR UPDATE OF definition;
  IF action_value='ADD' THEN
    IF current_version.version_id IS NOT NULL OR base_version_value<>0
      THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_ALREADY_REGISTERED'; END IF;
    next_version:=1;
  ELSE
    IF current_version.version_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF current_version.version_no<>base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    next_version:=current_version.version_no+1;
  END IF;
  IF action_value='DEPRECATE' THEN normalized_status:='DEPRECATED'; END IF;
  IF mod(code_value,100) BETWEEN 90 AND 99 AND normalized_status NOT IN ('TEST_ONLY','DEPRECATED')
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN'; END IF;
  IF action_value='CHANGE' AND current_version.version_id IS NOT NULL AND compatibility_value IS NULL AND (
    current_version.name IS DISTINCT FROM name_value OR current_version.unit IS DISTINCT FROM unit_value
    OR current_version.value_type IS DISTINCT FROM normalized_type
    OR current_version.recommended_interval_seconds IS DISTINCT FROM recommended_value
    OR current_version.display_interval_seconds IS DISTINCT FROM display_value
    OR current_version.valid_min IS DISTINCT FROM valid_min_value
    OR current_version.valid_max IS DISTINCT FROM valid_max_value
    OR current_version.allowed_station_types IS DISTINCT FROM station_types_value
    OR current_version.metadata IS DISTINCT FROM metadata_value) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_COMPATIBILITY_PLAN_REQUIRED'; END IF;
  snapshot_value:=jsonb_build_object('code',code_value,'version_no',next_version,
    'direction_domain',direction_value,'name',btrim(name_value),'unit',unit_value,
    'value_type',normalized_type,'recommended_interval_seconds',recommended_value,
    'display_interval_seconds',display_value,'valid_min',valid_min_value,'valid_max',valid_max_value,
    'allowed_station_types',(SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') FROM unnest(station_types_value) value),
    'registry_status',normalized_status,'protocol_version',btrim(protocol_value),'metadata',metadata_value,
    'source_document_ref',btrim(source_value),'compatibility_plan',nullif(btrim(coalesce(compatibility_value,'')),''));
  payload_hash_value:=encode(public.digest(snapshot_value::text,'sha256'),'hex');
  object_hash_value:=encode(public.digest(CASE WHEN current_version.version_id IS NULL
    THEN jsonb_build_object('code',code_value,'absent',true)::text
    ELSE admin_rpc.phase5_metric_version_json(current_version)::text END,'sha256'),'hex');
  scope_hash_value:=encode(public.digest(jsonb_build_object('scope','PROTOCOL_REGISTRY')::text,'sha256'),'hex');
  checker:=admin_rpc.phase5_select_checker(actor,NULL,NULL,'metric:change',true);
  INSERT INTO iam.change_requests(request_id,action,object_type,object_id,payload,payload_hash,
    base_version,scope_hash,evidence_hash,approval_policy,status,expires_at,created_by,
    intended_applier_id,created_at)
  VALUES(request_id_value,'metric:change','metric_definition',code_value::text,snapshot_value,
    payload_hash_value,nullif(base_version_value,0),scope_hash_value,object_hash_value,
    jsonb_build_object('required_approvals',1),'DRAFT',occurred_at+interval '7 days',actor,checker,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=actor,submitted_at=occurred_at
    WHERE request_id=request_id_value;
  INSERT INTO iot.metric_change_candidates(request_id,action,code,proposed_version_no,
    direction_domain,name,unit,value_type,recommended_interval_seconds,display_interval_seconds,
    valid_min,valid_max,allowed_station_types,registry_status,protocol_version,metadata,
    source_document_ref,compatibility_plan,schema_change_required,snapshot_hash,
    production_eligible,created_by,created_at)
  VALUES(request_id_value,action_value,code_value,next_version,direction_value,btrim(name_value),
    unit_value,normalized_type,recommended_value,display_value,valid_min_value,valid_max_value,
    ARRAY(SELECT DISTINCT value FROM unnest(station_types_value) value ORDER BY value),
    normalized_status,btrim(protocol_value),metadata_value,btrim(source_value),
    nullif(btrim(coalesce(compatibility_value,'')),''),false,payload_hash_value,
    normalized_status='ACTIVE' AND mod(code_value,100) NOT BETWEEN 90 AND 99,actor,occurred_at)
  RETURNING * INTO candidate;
  result:=admin_rpc.phase5_metric_request_json(request_id_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',
    request_id_value::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.review_phase5_metric_request(
  identifier TEXT,expected_version BIGINT,decision_value TEXT,reviewer_value UUID,
  supplied_payload_hash CHAR(64),supplied_object_hash CHAR(64),supplied_scope_hash CHAR(64),
  base_version_value INTEGER,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB; DECLARE db_decision TEXT;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_ALREADY_CONSUMED'; END IF;
  IF actor=request_value.created_by THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_REVIEW_FORBIDDEN'; END IF;
  IF actor=request_value.intended_applier_id THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change') THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DECISION_INVALID'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash OR base_version_value<>coalesce(request_value.base_version,0)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_BINDING_MISMATCH'; END IF;
  db_decision:=CASE decision_value WHEN 'APPROVED' THEN 'APPROVE' ELSE 'REJECT' END;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(request_value.request_id,actor,1,db_decision,request_value.action,request_value.object_type,
    request_value.object_id,NULL,NULL,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,request_value.plan_hash,
    request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=decision_value WHERE request_id=request_value.request_id;
  result:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.apply_phase5_metric_request(
  identifier TEXT,expected_version BIGINT,actor_value UUID,supplied_payload_hash CHAR(64),
  supplied_object_hash CHAR(64),supplied_scope_hash CHAR(64),occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE current_definition iot.metric_definitions%ROWTYPE; DECLARE current_version iot.metric_definition_versions%ROWTYPE;
DECLARE version_id_value UUID:=gen_random_uuid(); DECLARE approving_reviewer UUID; DECLARE approving_at TIMESTAMPTZ;
DECLARE result_hash_value CHAR(64); DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB;
DECLARE applied_version iot.metric_definition_versions%ROWTYPE;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.applied_at IS NOT NULL
    OR EXISTS(SELECT 1 FROM iam.change_request_applications WHERE request_id=request_value.request_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=request_value.created_by THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_APPLY_FORBIDDEN'; END IF;
  IF actor<>request_value.intended_applier_id OR NOT EXISTS (
    SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='PLATFORM_SUPER_ADMIN' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_GLOBAL_APPLY_FORBIDDEN'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_APPLICATION_BINDING_MISMATCH'; END IF;
  SELECT review.reviewer_id,review.reviewed_at INTO approving_reviewer,approving_at
    FROM iam.change_request_reviews AS review WHERE review.request_id=request_value.request_id
      AND review.decision='APPROVE' ORDER BY review.sequence_no LIMIT 1;
  IF approving_reviewer IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=approving_reviewer THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=request_value.created_by AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=approving_reviewer AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
  SELECT definition.* INTO current_definition FROM iot.metric_definitions AS definition
    WHERE definition.code=candidate.code FOR UPDATE;
  IF current_definition.code IS NOT NULL THEN
    SELECT * INTO current_version FROM iot.metric_definition_versions
      WHERE version_id=current_definition.current_version_id FOR UPDATE;
  END IF;
  IF (candidate.action='ADD' AND current_definition.code IS NOT NULL)
    OR (candidate.action<>'ADD' AND (current_definition.code IS NULL
      OR current_version.version_no<>coalesce(request_value.base_version,0)
      OR encode(public.digest(admin_rpc.phase5_metric_version_json(current_version)::text,'sha256'),'hex')<>request_value.evidence_hash))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_BASE_VERSION_CHANGED'; END IF;
  IF admin_rpc.phase5_direction_for(candidate.code)<>candidate.direction_domain
    OR (mod(candidate.code,100) BETWEEN 90 AND 99 AND candidate.registry_status NOT IN ('TEST_ONLY','DEPRECATED'))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DIRECTION_DOMAIN_MISMATCH'; END IF;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  IF current_version.version_id IS NOT NULL THEN
    UPDATE iot.metric_definition_versions SET status='SUPERSEDED'
      WHERE version_id=current_version.version_id;
  END IF;
  INSERT INTO iot.metric_definition_versions(version_id,code,version_no,direction_domain,name,unit,
    value_type,recommended_interval_seconds,display_interval_seconds,valid_min,valid_max,
    allowed_station_types,registry_status,protocol_version,metadata,source_document_ref,
    compatibility_plan,snapshot_hash,status,change_request_id,created_by,approved_by,
    approved_at,effective_at,created_at)
  VALUES(version_id_value,candidate.code,candidate.proposed_version_no,candidate.direction_domain,
    candidate.name,candidate.unit,candidate.value_type,candidate.recommended_interval_seconds,
    candidate.display_interval_seconds,candidate.valid_min,candidate.valid_max,
    candidate.allowed_station_types,candidate.registry_status,candidate.protocol_version,
    candidate.metadata,candidate.source_document_ref,candidate.compatibility_plan,
    candidate.snapshot_hash,'EFFECTIVE',request_value.request_id,candidate.created_by,
    approving_reviewer,approving_at,occurred_at,candidate.created_at)
  RETURNING * INTO applied_version;
  IF current_definition.code IS NULL THEN
    INSERT INTO iot.metric_definitions(code,name,unit,value_type,recommended_interval_seconds,
      display_interval_seconds,valid_min,valid_max,allowed_station_types,registry_status,
      protocol_version,metadata,current_version_id,version)
    VALUES(candidate.code,candidate.name,candidate.unit,candidate.value_type,
      candidate.recommended_interval_seconds,candidate.display_interval_seconds,candidate.valid_min,
      candidate.valid_max,candidate.allowed_station_types,candidate.registry_status,
      candidate.protocol_version,candidate.metadata,version_id_value,1);
  ELSE
    UPDATE iot.metric_definitions SET name=candidate.name,unit=candidate.unit,
      value_type=candidate.value_type,recommended_interval_seconds=candidate.recommended_interval_seconds,
      display_interval_seconds=candidate.display_interval_seconds,valid_min=candidate.valid_min,
      valid_max=candidate.valid_max,allowed_station_types=candidate.allowed_station_types,
      registry_status=candidate.registry_status,protocol_version=candidate.protocol_version,
      metadata=candidate.metadata,current_version_id=version_id_value
      WHERE code=candidate.code;
  END IF;
  result_hash_value:=encode(public.digest(jsonb_build_object('request_id',request_value.request_id,
    'metric_snapshot_hash',candidate.snapshot_hash,'registry_only',true,
    'schema_statements_executed',0)::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash_value,apply_result_ref=candidate.code::text
    WHERE request_id=request_value.request_id;
  PERFORM iam.consume_applied_change_request(request_value.request_id,request_value.action,
    request_value.object_type,request_value.object_id,NULL,NULL,request_value.base_version,
    request_value.payload_hash,request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  result:=jsonb_build_object('request',admin_rpc.phase5_metric_request_json(request_value.request_id),
    'metric_version',admin_rpc.phase5_metric_version_json(applied_version),
    'registry_only',true,'schema_statements_executed',0);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_phase5_export_job(
  export_kind_value TEXT,organization_value UUID,station_value UUID,time_from_value TIMESTAMPTZ,
  time_to_value TIMESTAMPTZ,production_claim_value BOOLEAN,actor_value UUID,
  occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE job_id_value UUID:=gen_random_uuid(); DECLARE organization_row iot.organizations%ROWTYPE;
DECLARE station_row iot.stations%ROWTYPE; DECLARE manifest_value JSONB; DECLARE manifest_hash CHAR(64);
DECLARE input_hash_value CHAR(64); DECLARE classification_value TEXT; DECLARE test_only BOOLEAN;
DECLARE ai_derived BOOLEAN; DECLARE fact_count BIGINT; DECLARE correction_count BIGINT;
DECLARE audit_count BIGINT; DECLARE scoped_station_count BIGINT; DECLARE all_stations_verified BOOLEAN;
DECLARE any_station_test BOOLEAN;
DECLARE all_facts_allowed BOOLEAN; DECLARE all_facts_verified BOOLEAN;
DECLARE evidence_candidate BOOLEAN; DECLARE cached JSONB;
DECLARE job_value iot.admin_jobs%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('audit.export');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF export_kind_value NOT IN ('AUDIT','CREDIT_EVIDENCE') OR time_from_value>=time_to_value
    OR time_to_value>transaction_timestamp()
    THEN RAISE EXCEPTION 'HUAI_REASON:EXPORT_TIME_RANGE_INVALID'; END IF;
  IF time_to_value-time_from_value>interval '31 days'
    THEN RAISE EXCEPTION 'HUAI_REASON:EXPORT_TIME_RANGE_TOO_LARGE'; END IF;
  IF production_claim_value AND export_kind_value<>'CREDIT_EVIDENCE'
    THEN RAISE EXCEPTION 'HUAI_REASON:PRODUCTION_CLAIM_EXPORT_KIND_INVALID'; END IF;
  SELECT * INTO organization_row FROM iot.organizations WHERE organization_id=organization_value;
  IF organization_row.organization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF station_value IS NOT NULL THEN SELECT * INTO station_row FROM iot.stations
    WHERE station_id=station_value AND organization_id=organization_value;
    IF station_row.station_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  END IF;
  IF NOT iam.capability_allows(organization_value,station_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  SELECT count(*),coalesce(bool_or(event.source_type='TEST_GENERATOR'),false),
    coalesce(bool_or(event.source_type='AI_DERIVED'),false)
  INTO fact_count,test_only,ai_derived FROM iot.observation_events AS event
  JOIN iot.stations AS station ON station.station_id=event.station_id
  WHERE station.organization_id=organization_value
    AND (station_value IS NULL OR event.station_id=station_value)
    AND event.observed_at>=time_from_value AND event.observed_at<time_to_value;
  SELECT count(*),coalesce(bool_and(station.data_truth='FIELD_VERIFIED'
      AND station.field_telemetry_verified),false),
      coalesce(bool_or(station.data_truth='TEST_ONLY' OR station.source_type='TEST_GENERATOR'),false)
    INTO scoped_station_count,all_stations_verified,any_station_test FROM iot.stations AS station
    WHERE station.organization_id=organization_value
      AND (station_value IS NULL OR station.station_id=station_value);
  SELECT coalesce(bool_and(event.source_type IN ('DEVICE','MANUAL','LAB')),false),
    coalesce(bool_and(event.quality='GOOD'
      AND EXISTS (SELECT 1 FROM iot.observation_field_verifications AS verification
        WHERE verification.observation_event_id=event.event_id)
      AND (event.source_type<>'DEVICE' OR EXISTS (
        SELECT 1 FROM iot.ingest_messages AS message
        JOIN iot.sensors AS sensor ON sensor.gateway_id=message.gateway_id
          AND sensor.metric_code=event.metric_code AND sensor.status='ACTIVE'
        JOIN iot.sensor_calibrations AS calibration ON calibration.sensor_id=sensor.sensor_id
          AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
          AND calibration.quality_status='VERIFIED' AND calibration.revoked_at IS NULL
          AND calibration.valid_from<=event.observed_at
          AND (calibration.due_at IS NULL OR event.observed_at<calibration.due_at)
        WHERE message.message_id=event.ingest_message_id))),false)
    INTO all_facts_allowed,all_facts_verified
    FROM iot.observation_events AS event JOIN iot.stations station ON station.station_id=event.station_id
    WHERE station.organization_id=organization_value
      AND (station_value IS NULL OR event.station_id=station_value)
      AND event.observed_at>=time_from_value AND event.observed_at<time_to_value;
  SELECT count(*) INTO correction_count FROM iot.telemetry_corrections correction
    JOIN iot.stations station ON station.station_id=correction.station_id
    WHERE correction.target_object_hash IS NOT NULL AND station.organization_id=organization_value
      AND (station_value IS NULL OR correction.station_id=station_value)
      AND correction.observed_at>=time_from_value AND correction.observed_at<time_to_value;
  SELECT count(*) INTO audit_count FROM iot.audit_logs audit
    WHERE audit.context->>'organization_id'=organization_value::text
      AND (station_value IS NULL OR audit.context->>'station_id'=station_value::text)
      AND audit.occurred_at>=time_from_value AND audit.occurred_at<time_to_value;
  IF fact_count>5000 OR correction_count>10000 OR audit_count>10000
    THEN RAISE EXCEPTION 'HUAI_REASON:EXPORT_SCOPE_TOO_LARGE'; END IF;
  test_only:=test_only OR organization_row.data_truth='TEST_ONLY'
    OR organization_row.source_type='TEST_GENERATOR' OR any_station_test;
  evidence_candidate:=organization_row.data_truth='FIELD_VERIFIED'
    AND organization_row.field_telemetry_verified AND scoped_station_count>0
    AND all_stations_verified AND fact_count>0 AND all_facts_allowed AND all_facts_verified;
  classification_value:=CASE WHEN test_only THEN 'TEST_ONLY'
    WHEN ai_derived THEN 'AI_DERIVED_UNVERIFIED'
    WHEN NOT evidence_candidate THEN 'FIELD_UNVERIFIED'
    ELSE 'PRODUCTION_EVIDENCE_CANDIDATE' END;
  IF production_claim_value THEN
    IF test_only THEN RAISE EXCEPTION 'HUAI_REASON:TEST_DATA_PRODUCTION_ATTESTATION_FORBIDDEN'; END IF;
    IF export_kind_value<>'CREDIT_EVIDENCE' OR NOT evidence_candidate THEN
      RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_PRODUCTION_ATTESTATION_FORBIDDEN'; END IF;
  END IF;
  manifest_value:=jsonb_build_object(
    'manifest_version','huahai-governance-export/v1','export_kind',export_kind_value,
    'scope',jsonb_build_object('organization_id',organization_value,'station_id',station_value,
      'time_from',time_from_value,'time_to',time_to_value),
    'classification',classification_value,'production_attestation_eligible',
      export_kind_value='CREDIT_EVIDENCE' AND evidence_candidate,
    'source_disclosure',CASE classification_value
      WHEN 'TEST_ONLY' THEN 'TEST_GENERATOR or TEST_ONLY scope; test evidence only; not production attestation'
      WHEN 'AI_DERIVED_UNVERIFIED' THEN 'AI_DERIVED facts are unverified and cannot support production attestation'
      WHEN 'PRODUCTION_EVIDENCE_CANDIDATE' THEN 'database-local evidence candidate; external attestation not performed'
      ELSE 'FIELD_UNVERIFIED scope or fact; production attestation is not permitted' END,
    'production_eligibility_checks',jsonb_build_object(
      'organization_field_verified',organization_row.field_telemetry_verified,
      'scoped_station_count',scoped_station_count,
      'all_scoped_stations_field_verified',all_stations_verified,
      'facts_present',fact_count>0,'all_fact_sources_allowed',all_facts_allowed,
      'all_facts_field_verified',all_facts_verified,'external_attestation_performed',false),
    'observation_inventory',coalesce((SELECT jsonb_agg(jsonb_build_object(
      'observation_event_id',event.event_id,'ingest_message_id',event.ingest_message_id,
      'station_id',event.station_id,'batch_id',event.batch_id,'metric_code',event.metric_code,
      'value_text',event.value_text,'observed_at',event.observed_at,'source_type',event.source_type,
      'quality',event.quality,'time_source',event.time_source,
      'metadata_hash',encode(public.digest(event.metadata::text,'sha256'),'hex'),
      'field_verification',(SELECT jsonb_build_object('verification_id',verification.verification_id,
        'verification_method',verification.verification_method,'evidence_hash',verification.evidence_hash,
        'verified_by',verification.verified_by,'verified_at',verification.verified_at)
        FROM iot.observation_field_verifications AS verification
        WHERE verification.observation_event_id=event.event_id),
      'device_calibration_evidence',coalesce((SELECT jsonb_agg(jsonb_build_object(
        'sensor_id',sensor.sensor_id,'calibration_id',calibration.calibration_id,
        'version_no',calibration.version_no,'evidence_hash',calibration.evidence_hash,
        'quality_status',calibration.quality_status,'valid_from',calibration.valid_from,
        'due_at',calibration.due_at,'revoked_at',calibration.revoked_at)
        ORDER BY sensor.sensor_id,calibration.version_no)
        FROM iot.ingest_messages AS message JOIN iot.sensors AS sensor
          ON sensor.gateway_id=message.gateway_id AND sensor.metric_code=event.metric_code
        JOIN iot.sensor_calibrations AS calibration ON calibration.sensor_id=sensor.sensor_id
        WHERE message.message_id=event.ingest_message_id
          AND event.source_type='DEVICE' AND sensor.status='ACTIVE'
          AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
          AND calibration.quality_status='VERIFIED' AND calibration.revoked_at IS NULL
          AND calibration.valid_from<=event.observed_at
          AND (calibration.due_at IS NULL OR event.observed_at<calibration.due_at)),
        '[]'::jsonb))
      ORDER BY event.observed_at,event.event_id)
      FROM iot.observation_events AS event JOIN iot.stations station ON station.station_id=event.station_id
      WHERE station.organization_id=organization_value
        AND (station_value IS NULL OR event.station_id=station_value)
        AND event.observed_at>=time_from_value AND event.observed_at<time_to_value),'[]'::jsonb),
    'telemetry_correction_chain',coalesce((SELECT jsonb_agg(admin_rpc.phase5_correction_json(correction)
      ORDER BY correction.observed_at,correction.correction_id)
      FROM iot.telemetry_corrections correction JOIN iot.stations station ON station.station_id=correction.station_id
      WHERE correction.target_object_hash IS NOT NULL AND station.organization_id=organization_value
        AND (station_value IS NULL OR correction.station_id=station_value)
        AND correction.observed_at>=time_from_value AND correction.observed_at<time_to_value),'[]'::jsonb),
    'audit_events',coalesce((SELECT jsonb_agg(jsonb_build_object('audit_id',audit.audit_id,
      'trace_id',audit.trace_id,'actor_type',audit.actor_type,'actor_id',audit.actor_id,
      'action',audit.action,'object_type',audit.object_type,'object_id',audit.object_id,
      'before_hash',audit.before_hash,'after_hash',audit.after_hash,'context',audit.context,
      'occurred_at',audit.occurred_at) ORDER BY audit.occurred_at,audit.audit_id)
      FROM iot.audit_logs audit WHERE audit.context->>'organization_id'=organization_value::text
        AND (station_value IS NULL OR audit.context->>'station_id'=station_value::text)
        AND audit.occurred_at>=time_from_value AND audit.occurred_at<time_to_value),'[]'::jsonb),
    'external_operations',jsonb_build_object('oss_upload_attempted',false,
      'signature_created',false,'attestation_submitted',false));
  manifest_hash:=encode(public.digest(manifest_value::text,'sha256'),'hex');
  input_hash_value:=encode(public.digest(jsonb_build_object('export_kind',export_kind_value,
    'organization_id',organization_value,'station_id',station_value,'time_from',time_from_value,
    'time_to',time_to_value,'production_claim',production_claim_value)::text,'sha256'),'hex');
  INSERT INTO iot.admin_jobs(job_id,job_type,organization_id,station_id,input_hash,plan_hash,
    status,created_by,created_at,version,updated_at)
  VALUES(job_id_value,'AUDIT_EXPORT',organization_value,station_value,input_hash_value,
    manifest_hash,'PENDING',actor,occurred_at,1,occurred_at) RETURNING * INTO job_value;
  INSERT INTO iot.admin_job_artifacts(job_id,manifest,manifest_sha256,classification,
    production_attestation_eligible,created_at)
  VALUES(job_id_value,manifest_value,manifest_hash,classification_value,
    export_kind_value='CREDIT_EVIDENCE' AND evidence_candidate,occurred_at);
  UPDATE iot.admin_jobs SET status='RUNNING',started_at=occurred_at,attempts=1,
    version=2,updated_at=occurred_at WHERE job_id=job_id_value RETURNING * INTO job_value;
  UPDATE iot.admin_jobs SET status='SUCCEEDED',finished_at=occurred_at,
    result_ref='database-local-manifest:'||job_id_value::text,result_hash=manifest_hash,
    version=3,updated_at=occurred_at WHERE job_id=job_id_value RETURNING * INTO job_value;
  result:=admin_rpc.phase5_job_json(job_value,false);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_job',job_id_value::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

-- Least privilege and contract -------------------------------------------

GRANT SELECT ON TABLE iot.observation_events,iot.ingest_messages,iot.stations,iot.sensors,
  iot.organizations,iot.metric_definitions,iot.metric_definition_versions,
  iot.metric_change_candidates,iot.telemetry_corrections,iot.admin_jobs,
  iot.admin_job_artifacts,iot.observation_field_verifications,iot.audit_logs,
  iam.admin_users,iam.admin_mfa_credentials,
  iam.roles,iam.permissions,iam.role_permissions,iam.user_roles,
  iam.user_organization_scopes,iam.user_station_scopes,iam.change_requests,
  iam.change_request_reviews,iam.change_request_applications
TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iot.metric_change_candidates,iot.admin_job_artifacts,
  iot.observation_field_verifications TO huahai_backup;
GRANT INSERT ON TABLE iot.metric_definition_versions,iot.metric_change_candidates,
  iot.telemetry_corrections,iot.metric_definitions,iot.admin_jobs,iot.admin_job_artifacts,
  iam.change_requests,iam.change_request_reviews,iam.change_request_applications
TO huahai_admin_data_rpc_owner;
GRANT UPDATE ON TABLE iam.change_requests TO huahai_admin_data_rpc_owner;
GRANT UPDATE(status) ON TABLE iot.metric_definition_versions TO huahai_admin_data_rpc_owner;
GRANT UPDATE(name,unit,value_type,recommended_interval_seconds,display_interval_seconds,
  valid_min,valid_max,allowed_station_types,registry_status,protocol_version,metadata,
  current_version_id) ON TABLE iot.metric_definitions TO huahai_admin_data_rpc_owner;
GRANT UPDATE(status,approved_by,reviewed_at,review_request_consumed_at,version)
  ON TABLE iot.telemetry_corrections TO huahai_admin_data_rpc_owner;
GRANT UPDATE(status,started_at,finished_at,attempts,result_ref,result_hash,version,updated_at)
  ON TABLE iot.admin_jobs TO huahai_admin_data_rpc_owner;

ALTER FUNCTION iot.reject_phase5_immutable_mutation() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.enforce_phase5_correction_binding() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.phase5_capability_action_is(TEXT[]) OWNER TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION iam.phase5_capability_action_is(TEXT[])
  TO huahai_admin_data_rpc_owner;
DO $$ DECLARE function_row RECORD;
BEGIN
  FOR function_row IN SELECT namespace.nspname,procedure.proname,
    pg_get_function_identity_arguments(procedure.oid) AS args
    FROM pg_proc procedure JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
    WHERE namespace.nspname='admin_rpc' AND procedure.proname=ANY(ARRAY[
      'phase5_direction_for','phase5_observation_json','phase5_current_correction_leaf',
      'phase5_correction_leaf_hash','phase5_correction_json','phase5_metric_snapshot_json',
      'phase5_metric_version_json','phase5_metric_candidate_json','phase5_metric_request_json',
      'phase5_job_json','get_phase5_observation','page_phase5_corrections','get_phase5_correction',
      'page_phase5_metric_versions','page_phase5_metric_requests','get_phase5_metric_request',
      'page_phase5_jobs','get_phase5_job','phase5_select_checker','create_phase5_correction',
      'review_phase5_correction','create_phase5_metric_request','review_phase5_metric_request',
      'apply_phase5_metric_request','create_phase5_export_job'])
  LOOP EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_data_rpc_owner',
    function_row.nspname,function_row.proname,function_row.args); END LOOP;
END $$;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION iam.phase5_capability_action_is(TEXT[])
  FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

GRANT EXECUTE ON FUNCTION
  admin_rpc.get_phase5_observation(TEXT),
  admin_rpc.page_phase5_corrections(TEXT,INTEGER,TEXT,TEXT),admin_rpc.get_phase5_correction(TEXT),
  admin_rpc.page_phase5_metric_versions(INTEGER,TEXT,INTEGER),
  admin_rpc.page_phase5_metric_requests(TEXT,INTEGER,TEXT),admin_rpc.get_phase5_metric_request(TEXT),
  admin_rpc.page_phase5_jobs(TEXT,INTEGER,TEXT),admin_rpc.get_phase5_job(TEXT),
  admin_rpc.create_phase5_correction(TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,CHAR,TEXT,TEXT,BIGINT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_phase5_correction(TEXT,BIGINT,TEXT,UUID,CHAR,CHAR,CHAR,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.create_phase5_metric_request(TEXT,INTEGER,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER,DOUBLE PRECISION,DOUBLE PRECISION,TEXT[],TEXT,TEXT,JSONB,TEXT,TEXT,BOOLEAN,INTEGER,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_phase5_metric_request(TEXT,BIGINT,TEXT,UUID,CHAR,CHAR,CHAR,INTEGER,TIMESTAMPTZ,JSONB),
  admin_rpc.apply_phase5_metric_request(TEXT,BIGINT,UUID,CHAR,CHAR,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.create_phase5_export_job(TEXT,UUID,UUID,TIMESTAMPTZ,TIMESTAMPTZ,BOOLEAN,UUID,TIMESTAMPTZ,JSONB)
TO huahai_admin_login;

ALTER DEFAULT PRIVILEGES IN SCHEMA admin_rpc REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('008_admin_phase5_rpc',encode(public.digest(
  '008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('phase5',true,'corrections',true,
    'metric_registry_governance',true,'database_local_export_candidate',true,
    'eligible_credit_candidate_supported',true,'external_attestation_completed',false,
    'tdengine_query',false,'tdengine_cleanup_dry_run',false,'tdengine_delete',false,
    'oss_signature',false,'external_attestation',false,'keyset_pagination',true,
    'maximum_page_size',200,'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.phase5_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,admin_rpc AS $$
  SELECT jsonb_build_object(
    'phase5_status',(SELECT status FROM iam.schema_migrations WHERE migration_key='008_admin_phase5_rpc'),
    'phase5_checksum',(SELECT contract_checksum FROM iam.schema_migrations WHERE migration_key='008_admin_phase5_rpc'),
    'phase5',true,'force_rls_table_count',(SELECT count(*) FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid=relation.relnamespace
      WHERE namespace.nspname='iot' AND relation.relname IN ('telemetry_corrections',
        'metric_definition_versions','metric_change_candidates','admin_jobs','admin_job_artifacts',
        'observation_field_verifications')
        AND relation.relrowsecurity AND relation.relforcerowsecurity),
    'login_direct_table_access',EXISTS(SELECT 1 FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid=relation.relnamespace
      WHERE namespace.nspname IN ('iam','iot') AND relation.relkind IN ('r','p','v','m','f')
        AND has_table_privilege('huahai_admin_login',relation.oid,
          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')),
    'public_phase5_execute',EXISTS(SELECT 1 FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname LIKE '%phase5%'
        AND has_function_privilege('public',procedure.oid,'EXECUTE')),
    'capability_helper_public_execute',has_function_privilege(
      'public','iam.phase5_capability_action_is(text[])','EXECUTE'),
    'capability_helper_login_execute',has_function_privilege(
      'huahai_admin_login','iam.phase5_capability_action_is(text[])','EXECUTE'),
    'phase5_action_mapping_complete',(SELECT count(*)=6 FROM unnest(ARRAY[
      'telemetry.read','telemetry.correct','metric.read','metric.change','audit.export','admin_job.read'
    ]) action_value WHERE iam.permission_for_admin_action(action_value) IS NOT NULL),
    'security_definer_search_path_fixed',NOT EXISTS(SELECT 1 FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname IN ('iam','iot','admin_rpc') AND procedure.prosecdef
        AND position('search_path=' IN replace(array_to_string(procedure.proconfig,','),' ',''))=0),
    'keyset_pagination',true,'maximum_page_size',200,
    'unbounded_phase5_list_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname IN (
        'list_phase5_corrections','list_phase5_metric_versions','list_phase5_metric_requests','list_phase5_jobs')),
    'tdengine_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND (procedure.proname LIKE '%tdengine%' OR procedure.proname LIKE '%cleanup%')),
    'oss_or_attestation_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND (procedure.proname LIKE '%oss%' OR procedure.proname LIKE '%attestation%')),
    'ddl_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND procedure.proname LIKE '%ddl%'),
    'dispatch_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND procedure.proname LIKE '%dispatch%'),
    'receipt_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND procedure.proname LIKE '%receipt%'),
    'emergency_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND procedure.proname LIKE '%emergency%'),
    'external_writes_enabled',false,'tdengine_delete_enabled',false,
    'export_candidate_only',true,'eligible_credit_candidate_supported',true,
    'external_attestation_completed',false)
$$;
ALTER FUNCTION admin_rpc.phase5_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.phase5_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.phase5_contract_status() TO huahai_admin_login;

DO $$
BEGIN
  IF has_table_privilege('huahai_admin_login','iot.telemetry_corrections','SELECT')
    OR has_table_privilege('huahai_admin_login','iot.metric_definitions','UPDATE')
    OR has_table_privilege('huahai_admin_login','iot.admin_jobs','INSERT') THEN
    RAISE EXCEPTION 'admin LOGIN received forbidden Phase 5 table access'; END IF;
  IF has_function_privilege('public','iam.phase5_capability_action_is(text[])','EXECUTE')
    OR has_function_privilege('huahai_admin_login','iam.phase5_capability_action_is(text[])','EXECUTE')
    THEN RAISE EXCEPTION 'Phase 5 capability helper must remain internal'; END IF;
  IF (SELECT count(*) FROM unnest(ARRAY['telemetry.read','telemetry.correct','metric.read',
      'metric.change','audit.export','admin_job.read']) action_value
      WHERE iam.permission_for_admin_action(action_value) IS NOT NULL)<>6 THEN
    RAISE EXCEPTION 'Phase 5 action mapping incomplete'; END IF;
  IF (SELECT count(*) FROM pg_class relation JOIN pg_namespace namespace
    ON namespace.oid=relation.relnamespace WHERE namespace.nspname='iot'
    AND relation.relname IN ('telemetry_corrections','metric_definition_versions',
      'metric_change_candidates','admin_jobs','admin_job_artifacts',
      'observation_field_verifications')
    AND relation.relrowsecurity AND relation.relforcerowsecurity)<>6 THEN
    RAISE EXCEPTION 'Phase 5 scope tables must use FORCE RLS'; END IF;
  IF EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
    ON namespace.oid=procedure.pronamespace WHERE namespace.nspname IN ('iam','iot','admin_rpc')
      AND procedure.prosecdef AND position('search_path=' IN replace(
        array_to_string(procedure.proconfig,','),' ',''))=0) THEN
    RAISE EXCEPTION 'SECURITY DEFINER function lacks fixed search_path'; END IF;
  IF EXISTS(SELECT 1 FROM pg_roles owner_role WHERE owner_role.rolname IN (
    'huahai_schema_owner','huahai_admin_rpc_owner','huahai_admin_data_rpc_owner') AND (
      NOT EXISTS(SELECT 1 FROM pg_default_acl defaults WHERE defaults.defaclrole=owner_role.oid
        AND defaults.defaclnamespace=0 AND defaults.defaclobjtype='f')
      OR EXISTS(SELECT 1 FROM pg_default_acl defaults,LATERAL aclexplode(defaults.defaclacl) privilege
        WHERE defaults.defaclrole=owner_role.oid AND defaults.defaclnamespace=0
          AND defaults.defaclobjtype='f' AND privilege.grantee=0
          AND privilege.privilege_type='EXECUTE'))) THEN
    RAISE EXCEPTION 'function owners must globally revoke default PUBLIC EXECUTE'; END IF;
END
$$;

COMMIT;
