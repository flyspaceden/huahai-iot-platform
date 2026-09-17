\set ON_ERROR_STOP on

-- Organization-scoped sensor-template drafts and immutable published versions.
-- This migration is intentionally separate from 001: it adds no device,
-- gateway, MQTT, credential, OCR, or deployment behavior.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_configuration_versions') IS NULL
     OR to_regclass('iam.request_capabilities') IS NULL
     OR to_regprocedure('iam.require_capability(text)') IS NULL
     OR to_regprocedure('iam.capability_allows(uuid,uuid)') IS NULL
     OR to_regprocedure('admin_rpc.write_success_audit(uuid,jsonb,text,text,jsonb,jsonb)') IS NULL THEN
    RAISE EXCEPTION '002_template_catalog requires the reviewed admin RPC and 001 configuration journal';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_data_rpc_owner')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_login') THEN
    RAISE EXCEPTION '002_template_catalog requires the reviewed admin roles';
  END IF;
END $$;

CREATE TABLE iot.sensor_template_drafts (
  draft_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  template_id TEXT NOT NULL CHECK (
    template_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
  ),
  manufacturer TEXT NOT NULL CHECK (btrim(manufacturer) <> '' AND char_length(manufacturer) <= 128),
  model_name TEXT NOT NULL CHECK (btrim(model_name) <> '' AND char_length(model_name) <= 128),
  hardware_revision TEXT CHECK (hardware_revision IS NULL OR char_length(hardware_revision) <= 128),
  protocol_type TEXT NOT NULL CHECK (protocol_type = 'MODBUS_RTU'),
  source_ref TEXT NOT NULL CHECK (btrim(source_ref) <> '' AND char_length(source_ref) <= 512),
  description TEXT NOT NULL DEFAULT '' CHECK (char_length(description) <= 2048),
  candidate JSONB CHECK (
    candidate IS NULL OR (
      jsonb_typeof(candidate) = 'object' AND octet_length(candidate::text) <= 32768
    )
  ),
  unresolved_issues JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (
    jsonb_typeof(unresolved_issues) = 'array' AND jsonb_array_length(unresolved_issues) <= 64
  ),
  sample_frames JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (
    jsonb_typeof(sample_frames) = 'array' AND jsonb_array_length(sample_frames) <= 64
  ),
  status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'PUBLISHED', 'REJECTED')),
  revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  published_version BIGINT,
  published_at TIMESTAMPTZ,
  published_by UUID REFERENCES iam.admin_users(user_id),
  CHECK (
    status <> 'PUBLISHED'
    OR (published_version IS NOT NULL AND published_at IS NOT NULL AND published_by IS NOT NULL)
  ),
  CHECK (
    status = 'PUBLISHED'
    OR (published_version IS NULL AND published_at IS NULL AND published_by IS NULL)
  ),
  UNIQUE (draft_id, organization_id)
);
COMMENT ON TABLE iot.sensor_template_drafts IS
  'Organization-scoped human/import draft; candidate is not executable until server validation and publication.';

CREATE TABLE iot.sensor_template_evidence (
  evidence_id UUID NOT NULL,
  draft_id UUID NOT NULL,
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  kind TEXT NOT NULL CHECK (kind IN ('DATASHEET', 'PDF', 'DOCX', 'IMAGE', 'MANUAL', 'RAW_FRAME', 'OTHER')),
  source_ref TEXT NOT NULL CHECK (btrim(source_ref) <> '' AND char_length(source_ref) <= 512),
  sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  locator TEXT NOT NULL DEFAULT '' CHECK (char_length(locator) <= 256),
  excerpt TEXT NOT NULL DEFAULT '' CHECK (char_length(excerpt) <= 2048),
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (draft_id, evidence_id),
  FOREIGN KEY (draft_id, organization_id)
    REFERENCES iot.sensor_template_drafts(draft_id, organization_id)
);
COMMENT ON TABLE iot.sensor_template_evidence IS
  'Retained source references and hashes; raw document bodies are outside this catalog migration.';

CREATE TABLE iot.sensor_template_versions (
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  template_id TEXT NOT NULL CHECK (
    template_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
  ),
  version BIGINT NOT NULL CHECK (version > 0),
  manufacturer TEXT NOT NULL CHECK (btrim(manufacturer) <> '' AND char_length(manufacturer) <= 128),
  model_name TEXT NOT NULL CHECK (btrim(model_name) <> '' AND char_length(model_name) <= 128),
  hardware_revision TEXT CHECK (hardware_revision IS NULL OR char_length(hardware_revision) <= 128),
  protocol_type TEXT NOT NULL CHECK (protocol_type = 'MODBUS_RTU'),
  canonical_template JSONB NOT NULL CHECK (
    jsonb_typeof(canonical_template) = 'object' AND octet_length(canonical_template::text) <= 32768
  ),
  template_hash CHAR(64) NOT NULL CHECK (template_hash ~ '^[0-9a-f]{64}$'),
  evidence_snapshot JSONB NOT NULL CHECK (
    jsonb_typeof(evidence_snapshot) = 'array' AND jsonb_array_length(evidence_snapshot) <= 64
  ),
  sample_frames_snapshot JSONB NOT NULL CHECK (
    jsonb_typeof(sample_frames_snapshot) = 'array' AND jsonb_array_length(sample_frames_snapshot) <= 64
  ),
  source_draft_id UUID NOT NULL REFERENCES iot.sensor_template_drafts(draft_id),
  published_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  published_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (organization_id, template_id, version),
  UNIQUE (organization_id, template_id, template_hash)
);
COMMENT ON TABLE iot.sensor_template_versions IS
  'Immutable, organization-scoped published Template content and source evidence snapshot.';

CREATE TABLE iot.sensor_template_writes (
  actor_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  key_hash CHAR(64) NOT NULL CHECK (key_hash ~ '^[0-9a-f]{64}$'),
  request_hash CHAR(64) NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
  result JSONB NOT NULL CHECK (jsonb_typeof(result) = 'object'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (actor_id, key_hash)
);
COMMENT ON TABLE iot.sensor_template_writes IS
  'Immutable per-actor idempotency results for draft creation and publication.';

CREATE INDEX sensor_template_drafts_scope_idx
  ON iot.sensor_template_drafts (organization_id, status, template_id, created_at DESC);
CREATE INDEX sensor_template_versions_scope_idx
  ON iot.sensor_template_versions (organization_id, template_id, version DESC);
CREATE INDEX sensor_template_evidence_draft_idx
  ON iot.sensor_template_evidence (draft_id, evidence_id);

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
  IF OLD.status <> 'DRAFT'
     OR NEW.status <> 'PUBLISHED'
     OR NEW.revision <> OLD.revision + 1
     OR NEW.published_version IS NULL
     OR NEW.published_at IS NULL
     OR NEW.published_by IS NULL THEN
    RAISE EXCEPTION 'sensor template draft has an invalid publication transition';
  END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS sensor_template_draft_publish_guard ON iot.sensor_template_drafts;
CREATE TRIGGER sensor_template_draft_publish_guard
  BEFORE UPDATE ON iot.sensor_template_drafts
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_template_draft_mutation();

CREATE OR REPLACE FUNCTION iot.reject_sensor_template_immutable()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION 'published sensor template evidence/idempotency rows are immutable';
END
$$;
DROP TRIGGER IF EXISTS sensor_template_versions_no_update_delete ON iot.sensor_template_versions;
CREATE TRIGGER sensor_template_versions_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_template_versions
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_template_immutable();
DROP TRIGGER IF EXISTS sensor_template_evidence_no_update_delete ON iot.sensor_template_evidence;
CREATE TRIGGER sensor_template_evidence_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_template_evidence
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_template_immutable();
DROP TRIGGER IF EXISTS sensor_template_writes_no_update_delete ON iot.sensor_template_writes;
CREATE TRIGGER sensor_template_writes_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_template_writes
  FOR EACH ROW EXECUTE FUNCTION iot.reject_sensor_template_immutable();

DO $$
DECLARE relation_name TEXT;
BEGIN
  FOREACH relation_name IN ARRAY ARRAY[
    'sensor_template_drafts', 'sensor_template_evidence',
    'sensor_template_versions', 'sensor_template_writes'
  ] LOOP
    EXECUTE format('ALTER TABLE iot.%I OWNER TO huahai_admin_data_rpc_owner', relation_name);
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY', relation_name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY', relation_name);
    EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC, huahai_admin_login', relation_name);
    EXECUTE format(
      'CREATE POLICY sensor_template_scope ON iot.%I '
      'TO huahai_admin_data_rpc_owner '
      'USING (iam.capability_allows(organization_id, NULL)) '
      'WITH CHECK (iam.capability_allows(organization_id, NULL))', relation_name
    );
  END LOOP;
END
$$;
GRANT SELECT, INSERT ON iot.sensor_template_drafts TO huahai_admin_data_rpc_owner;
GRANT UPDATE(status, revision, published_version, published_at, published_by)
  ON iot.sensor_template_drafts TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON iot.sensor_template_evidence TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON iot.sensor_template_versions TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON iot.sensor_template_writes TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_evidence_json(target_draft UUID)
RETURNS JSONB
LANGUAGE SQL
SECURITY DEFINER
SET search_path = pg_catalog, iot
AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'evidence_id', evidence.evidence_id,
    'kind', evidence.kind,
    'source_ref', evidence.source_ref,
    'sha256', evidence.sha256,
    'locator', evidence.locator,
    'excerpt', evidence.excerpt
  ) ORDER BY evidence.evidence_id), '[]'::jsonb)
  FROM iot.sensor_template_evidence AS evidence
  WHERE evidence.draft_id = target_draft
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_json(target_draft UUID)
RETURNS JSONB
LANGUAGE SQL
SECURITY DEFINER
SET search_path = pg_catalog, iot, admin_rpc
AS $$
  SELECT jsonb_build_object(
    'draft_id', draft.draft_id,
    'organization_id', draft.organization_id,
    'template_id', draft.template_id,
    'manufacturer', draft.manufacturer,
    'model_name', draft.model_name,
    'hardware_revision', draft.hardware_revision,
    'protocol', draft.protocol_type,
    'source_ref', draft.source_ref,
    'description', draft.description,
    'candidate', draft.candidate,
    'evidence', admin_rpc.sensor_template_evidence_json(draft.draft_id),
    'unresolved_issues', draft.unresolved_issues,
    'sample_frames', draft.sample_frames,
    'status', draft.status,
    'revision', draft.revision,
    'created_by', draft.created_by,
    'created_at', draft.created_at,
    'published_version', draft.published_version,
    'published_at', draft.published_at,
    'published_by', draft.published_by
  )
  FROM iot.sensor_template_drafts AS draft
  WHERE draft.draft_id = target_draft
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_version_json(
  target_organization UUID, target_template TEXT, target_version BIGINT
)
RETURNS JSONB
LANGUAGE SQL
SECURITY DEFINER
SET search_path = pg_catalog, iot
AS $$
  SELECT jsonb_build_object(
    'organization_id', version_row.organization_id,
    'template_id', version_row.template_id,
    'version', version_row.version,
    'manufacturer', version_row.manufacturer,
    'model_name', version_row.model_name,
    'hardware_revision', version_row.hardware_revision,
    'protocol', version_row.protocol_type,
    'template', version_row.canonical_template,
    'template_hash', version_row.template_hash,
    'evidence', version_row.evidence_snapshot,
    'sample_frames', version_row.sample_frames_snapshot,
    'source_draft_id', version_row.source_draft_id,
    'published_by', version_row.published_by,
    'published_at', version_row.published_at
  )
  FROM iot.sensor_template_versions AS version_row
  WHERE version_row.organization_id = target_organization
    AND version_row.template_id = target_template
    AND version_row.version = target_version
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_list(target_organization UUID DEFAULT NULL)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID;
BEGIN
  actor := iam.require_capability('sensor.read');
  IF target_organization IS NOT NULL
     AND NOT iam.capability_allows(target_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object(
    'published', coalesce((
      SELECT jsonb_agg(admin_rpc.sensor_template_version_json(
        version_row.organization_id, version_row.template_id, version_row.version
      ) ORDER BY version_row.organization_id, version_row.template_id, version_row.version DESC)
      FROM iot.sensor_template_versions AS version_row
      WHERE (target_organization IS NULL OR version_row.organization_id = target_organization)
        AND iam.capability_allows(version_row.organization_id, NULL)
    ), '[]'::jsonb),
    'drafts', coalesce((
      SELECT jsonb_agg(admin_rpc.sensor_template_draft_json(draft.draft_id)
        ORDER BY draft.created_at DESC, draft.draft_id)
      FROM iot.sensor_template_drafts AS draft
      WHERE (target_organization IS NULL OR draft.organization_id = target_organization)
        AND iam.capability_allows(draft.organization_id, NULL)
    ), '[]'::jsonb)
  );
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_get(target_draft UUID)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.read');
  SELECT organization_id INTO organization_value
  FROM iot.sensor_template_drafts WHERE draft_id = target_draft;
  IF organization_value IS NULL OR NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  result := admin_rpc.sensor_template_draft_json(target_draft);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_version_get(
  target_organization UUID, target_template TEXT, target_version BIGINT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; result JSONB;
BEGIN
  actor := iam.require_capability('sensor.read');
  IF target_organization IS NULL OR NOT iam.capability_allows(target_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  result := admin_rpc.sensor_template_version_json(target_organization, target_template, target_version);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_validate(
  target_organization UUID, target_template TEXT, target_version BIGINT,
  candidate JSONB, candidate_digest TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; stored iot.sensor_template_versions%ROWTYPE;
BEGIN
  actor := iam.require_capability('sensor.read');
  IF target_organization IS NULL OR NOT iam.capability_allows(target_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF candidate IS NULL OR jsonb_typeof(candidate) <> 'object'
     OR candidate_digest IS NULL OR candidate_digest !~ '^[0-9a-f]{64}$' THEN
    RETURN false;
  END IF;
  SELECT * INTO stored FROM iot.sensor_template_versions
  WHERE organization_id = target_organization
    AND template_id = target_template
    AND version = target_version;
  IF NOT FOUND THEN RETURN false; END IF;
  RETURN stored.template_hash = candidate_digest
     AND stored.canonical_template = candidate;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_create(
  payload JSONB, key_hash_value TEXT, request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; organization_value UUID; draft_id_value UUID;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB; item JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF trace IS NULL OR payload IS NULL OR jsonb_typeof(payload) <> 'object'
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$'
     OR payload - ARRAY[
       'organization_id', 'template_id', 'manufacturer', 'model_name',
       'hardware_revision', 'protocol', 'source_ref', 'description',
       'candidate', 'evidence', 'unresolved_issues', 'sample_frames'
     ] <> '{}'::jsonb THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_INVALID';
  END IF;
  IF payload->>'organization_id' IS NULL
     OR payload->>'organization_id' !~ '^[0-9A-Fa-f-]{32,36}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:ORGANIZATION_ID_INVALID';
  END IF;
  organization_value := (payload->>'organization_id')::uuid;
  IF NOT iam.capability_allows(organization_value, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF payload->>'template_id' IS NULL
     OR payload->>'template_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR btrim(coalesce(payload->>'manufacturer', '')) = ''
     OR btrim(coalesce(payload->>'model_name', '')) = ''
     OR payload->>'protocol' IS DISTINCT FROM 'MODBUS_RTU'
     OR btrim(coalesce(payload->>'source_ref', '')) = ''
     OR jsonb_typeof(payload->'evidence') IS DISTINCT FROM 'array'
     OR jsonb_typeof(payload->'unresolved_issues') IS DISTINCT FROM 'array'
     OR jsonb_typeof(payload->'sample_frames') IS DISTINCT FROM 'array'
     OR jsonb_array_length(payload->'evidence') > 64
     OR jsonb_array_length(payload->'unresolved_issues') > 64
     OR jsonb_array_length(payload->'sample_frames') > 64
     OR (payload ? 'candidate' AND jsonb_typeof(payload->'candidate') NOT IN ('object', 'null')) THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73240));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_template_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::char(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::char(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  draft_id_value := gen_random_uuid();
  INSERT INTO iot.sensor_template_drafts (
    draft_id, organization_id, template_id, manufacturer, model_name,
    hardware_revision, protocol_type, source_ref, description, candidate,
    unresolved_issues, sample_frames, created_by
  ) VALUES (
    draft_id_value, organization_value, payload->>'template_id', payload->>'manufacturer',
    payload->>'model_name', payload->>'hardware_revision', payload->>'protocol',
    payload->>'source_ref', coalesce(payload->>'description', ''),
    CASE WHEN jsonb_typeof(payload->'candidate') = 'null' THEN NULL ELSE payload->'candidate' END,
    payload->'unresolved_issues', payload->'sample_frames', actor
  );
  FOR item IN SELECT value FROM jsonb_array_elements(payload->'evidence') LOOP
    IF jsonb_typeof(item) <> 'object'
       OR item->>'evidence_id' IS NULL
       OR item->>'evidence_id' !~ '^[0-9A-Fa-f-]{32,36}$'
       OR item->>'kind' NOT IN ('DATASHEET', 'PDF', 'DOCX', 'IMAGE', 'MANUAL', 'RAW_FRAME', 'OTHER')
       OR btrim(coalesce(item->>'source_ref', '')) = ''
       OR item->>'sha256' !~ '^[0-9a-f]{64}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_INVALID';
    END IF;
    INSERT INTO iot.sensor_template_evidence (
      evidence_id, draft_id, organization_id, kind, source_ref, sha256,
      locator, excerpt, created_by
    ) VALUES (
      (item->>'evidence_id')::uuid, draft_id_value, organization_value,
      item->>'kind', item->>'source_ref', item->>'sha256',
      coalesce(item->>'locator', ''), coalesce(item->>'excerpt', ''), actor
    );
  END LOOP;
  result := admin_rpc.sensor_template_draft_json(draft_id_value);
  INSERT INTO iot.sensor_template_writes (
    actor_id, organization_id, key_hash, request_hash, result
  ) VALUES (
    actor, organization_value, key_hash_value::char(64), request_hash_value::char(64), result
  );
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.template.draft.create',
      'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(),
        'organization_id', organization_value, 'reason_code', 'SENSOR_TEMPLATE_DRAFT_CREATED'
      )
    ),
    'sensor_template_draft', draft_id_value::text, NULL, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_update(
  target_draft UUID, expected_revision BIGINT, payload JSONB,
  key_hash_value TEXT, request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; draft iot.sensor_template_drafts%ROWTYPE;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB; before_value JSONB;
DECLARE item JSONB; existing iot.sensor_template_evidence%ROWTYPE;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_draft IS NULL OR expected_revision IS NULL OR expected_revision <= 0
     OR trace IS NULL OR payload IS NULL OR jsonb_typeof(payload) <> 'object'
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$'
     OR payload - ARRAY[
       'organization_id', 'template_id', 'manufacturer', 'model_name',
       'hardware_revision', 'protocol', 'source_ref', 'description',
       'candidate', 'evidence', 'unresolved_issues', 'sample_frames'
     ] <> '{}'::jsonb THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_INVALID';
  END IF;
  IF payload->>'organization_id' IS NULL
     OR payload->>'organization_id' !~ '^[0-9A-Fa-f-]{32,36}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:ORGANIZATION_ID_INVALID';
  END IF;
  IF payload->>'template_id' IS NULL
     OR payload->>'template_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR btrim(coalesce(payload->>'manufacturer', '')) = ''
     OR btrim(coalesce(payload->>'model_name', '')) = ''
     OR payload->>'protocol' IS DISTINCT FROM 'MODBUS_RTU'
     OR btrim(coalesce(payload->>'source_ref', '')) = ''
     OR jsonb_typeof(payload->'evidence') IS DISTINCT FROM 'array'
     OR jsonb_typeof(payload->'unresolved_issues') IS DISTINCT FROM 'array'
     OR jsonb_typeof(payload->'sample_frames') IS DISTINCT FROM 'array'
     OR jsonb_array_length(payload->'evidence') > 64
     OR jsonb_array_length(payload->'unresolved_issues') > 64
     OR jsonb_array_length(payload->'sample_frames') > 64
     OR (payload ? 'candidate' AND jsonb_typeof(payload->'candidate') NOT IN ('object', 'null')) THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73240));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_template_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::char(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::char(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  SELECT * INTO draft FROM iot.sensor_template_drafts WHERE draft_id = target_draft FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(draft.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF draft.status <> 'DRAFT' THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_DRAFT_NOT_EDITABLE'; END IF;
  IF draft.revision <> expected_revision THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF draft.organization_id <> (payload->>'organization_id')::uuid
     OR draft.template_id <> payload->>'template_id' THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_IDENTITY_IMMUTABLE';
  END IF;
  IF EXISTS (
    SELECT 1 FROM iot.sensor_template_evidence evidence
    WHERE evidence.draft_id = draft.draft_id
      AND NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements(payload->'evidence') incoming
        WHERE incoming->>'evidence_id' = evidence.evidence_id::text
      )
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_EVIDENCE_REMOVAL_FORBIDDEN';
  END IF;
  FOR item IN SELECT value FROM jsonb_array_elements(payload->'evidence') LOOP
    IF jsonb_typeof(item) <> 'object'
       OR item->>'evidence_id' IS NULL
       OR item->>'evidence_id' !~ '^[0-9A-Fa-f-]{32,36}$'
       OR item->>'kind' NOT IN ('DATASHEET', 'PDF', 'DOCX', 'IMAGE', 'MANUAL', 'RAW_FRAME', 'OTHER')
       OR btrim(coalesce(item->>'source_ref', '')) = ''
       OR item->>'sha256' !~ '^[0-9a-f]{64}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_INVALID';
    END IF;
    SELECT * INTO existing FROM iot.sensor_template_evidence
    WHERE evidence_id = (item->>'evidence_id')::uuid AND draft_id = target_draft;
    IF FOUND THEN
      IF existing.draft_id <> draft.draft_id
         OR existing.organization_id <> draft.organization_id
         OR existing.kind <> item->>'kind'
         OR existing.source_ref <> item->>'source_ref'
         OR existing.sha256 <> item->>'sha256'
         OR existing.locator <> coalesce(item->>'locator', '')
         OR existing.excerpt <> coalesce(item->>'excerpt', '') THEN
        RAISE EXCEPTION 'HUAI_REASON:DRAFT_EVIDENCE_MUTATED';
      END IF;
    ELSE
      INSERT INTO iot.sensor_template_evidence (
        evidence_id, draft_id, organization_id, kind, source_ref, sha256,
        locator, excerpt, created_by
      ) VALUES (
        (item->>'evidence_id')::uuid, draft.draft_id, draft.organization_id,
        item->>'kind', item->>'source_ref', item->>'sha256',
        coalesce(item->>'locator', ''), coalesce(item->>'excerpt', ''), actor
      );
    END IF;
  END LOOP;
  before_value := admin_rpc.sensor_template_draft_json(draft.draft_id);
  UPDATE iot.sensor_template_drafts SET
    manufacturer = payload->>'manufacturer',
    model_name = payload->>'model_name',
    hardware_revision = payload->>'hardware_revision',
    protocol_type = payload->>'protocol',
    source_ref = payload->>'source_ref',
    description = coalesce(payload->>'description', ''),
    candidate = CASE WHEN jsonb_typeof(payload->'candidate') = 'null' THEN NULL ELSE payload->'candidate' END,
    unresolved_issues = payload->'unresolved_issues',
    sample_frames = payload->'sample_frames',
    revision = draft.revision + 1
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
      'route_key', 'sensor.template.draft.update',
      'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(),
        'organization_id', draft.organization_id, 'reason_code', 'SENSOR_TEMPLATE_DRAFT_UPDATED'
      )
    ),
    'sensor_template_draft', draft.draft_id::text, before_value, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_draft_publish(
  target_draft UUID, expected_revision BIGINT, confirmation BOOLEAN,
  canonical_candidate JSONB, candidate_digest TEXT,
  key_hash_value TEXT, request_hash_value TEXT, trace UUID
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; draft iot.sensor_template_drafts%ROWTYPE;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB; before_value JSONB;
DECLARE version_value BIGINT; evidence_value JSONB; frames_value JSONB;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_draft IS NULL OR expected_revision IS NULL OR expected_revision <= 0
     OR confirmation IS DISTINCT FROM true OR trace IS NULL
     OR canonical_candidate IS NULL OR jsonb_typeof(canonical_candidate) <> 'object'
     OR candidate_digest IS NULL OR candidate_digest !~ '^[0-9a-f]{64}$'
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:PUBLISH_REQUEST_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73240));
  SELECT writes.result, writes.request_hash INTO cached, cached_hash
  FROM iot.sensor_template_writes AS writes
  WHERE writes.actor_id = actor AND writes.key_hash = key_hash_value::char(64)
  FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::char(64) THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT';
    END IF;
    RETURN jsonb_build_object('value', cached, 'replayed', true);
  END IF;
  SELECT * INTO draft FROM iot.sensor_template_drafts WHERE draft_id = target_draft FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(draft.organization_id, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF draft.created_by <> actor THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_PUBLISH_SAME_USER_REQUIRED'; END IF;
  IF draft.status <> 'DRAFT' THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_DRAFT_NOT_PUBLISHABLE'; END IF;
  IF draft.revision <> expected_revision THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF jsonb_array_length(draft.unresolved_issues) <> 0 THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_UNRESOLVED_ISSUES';
  END IF;
  IF draft.candidate IS NULL OR draft.candidate <> canonical_candidate THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_CONTENT_CHANGED';
  END IF;
  IF jsonb_array_length(draft.sample_frames) = 0
     OR jsonb_array_length(draft.unresolved_issues) <> 0
     OR NOT EXISTS (
       SELECT 1 FROM iot.sensor_template_evidence evidence
       WHERE evidence.draft_id = draft.draft_id
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:DRAFT_EVIDENCE_OR_SAMPLE_REQUIRED';
  END IF;
  IF canonical_candidate->>'template_id' IS DISTINCT FROM draft.template_id
     OR canonical_candidate->>'source_ref' IS DISTINCT FROM draft.source_ref
     OR canonical_candidate->>'version' IS NULL
     OR canonical_candidate->>'version' !~ '^[1-9][0-9]*$'
     OR (canonical_candidate->>'version')::numeric > 9223372036854775807
     OR jsonb_typeof(canonical_candidate->'blocks') IS DISTINCT FROM 'array'
     OR jsonb_typeof(canonical_candidate->'outputs') IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_INVALID';
  END IF;
  version_value := (canonical_candidate->>'version')::bigint;
  IF EXISTS (
    SELECT 1 FROM iot.sensor_template_versions version_row
    WHERE version_row.organization_id = draft.organization_id
      AND version_row.template_id = draft.template_id
      AND version_row.version = version_value
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_CONFLICT';
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'evidence_id', evidence.evidence_id, 'kind', evidence.kind,
    'source_ref', evidence.source_ref, 'sha256', evidence.sha256,
    'locator', evidence.locator, 'excerpt', evidence.excerpt
  ) ORDER BY evidence.evidence_id), '[]'::jsonb)
  INTO evidence_value
  FROM iot.sensor_template_evidence evidence WHERE evidence.draft_id = draft.draft_id;
  frames_value := draft.sample_frames;
  before_value := admin_rpc.sensor_template_draft_json(draft.draft_id);
  INSERT INTO iot.sensor_template_versions (
    organization_id, template_id, version, manufacturer, model_name,
    hardware_revision, protocol_type, canonical_template, template_hash,
    evidence_snapshot, sample_frames_snapshot, source_draft_id, published_by
  ) VALUES (
    draft.organization_id, draft.template_id, version_value, draft.manufacturer, draft.model_name,
    draft.hardware_revision, draft.protocol_type, canonical_candidate, candidate_digest,
    evidence_value, frames_value, draft.draft_id, actor
  );
  UPDATE iot.sensor_template_drafts SET
    status = 'PUBLISHED', revision = draft.revision + 1,
    published_version = version_value, published_at = now(), published_by = actor
  WHERE draft_id = draft.draft_id;
  result := admin_rpc.sensor_template_version_json(draft.organization_id, draft.template_id, version_value);
  INSERT INTO iot.sensor_template_writes (
    actor_id, organization_id, key_hash, request_hash, result
  ) VALUES (
    actor, draft.organization_id, key_hash_value::char(64), request_hash_value::char(64), result
  );
  PERFORM admin_rpc.write_success_audit(
    actor,
    jsonb_build_object(
      'route_key', 'sensor.template.draft.publish',
      'idempotency_key_hash', key_hash_value,
      'audit_event', jsonb_build_object(
        'trace_id', trace, 'occurred_at', now(),
        'organization_id', draft.organization_id, 'reason_code', 'SENSOR_TEMPLATE_PUBLISHED'
      )
    ),
    'sensor_template_version', draft.template_id || ':' || version_value::text, before_value, result
  );
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

ALTER FUNCTION admin_rpc.sensor_template_evidence_json(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_draft_json(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_version_json(UUID,TEXT,BIGINT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_evidence_json(UUID),
  admin_rpc.sensor_template_draft_json(UUID),admin_rpc.sensor_template_version_json(UUID,TEXT,BIGINT)
  FROM PUBLIC,huahai_admin_login;
ALTER FUNCTION admin_rpc.sensor_template_list(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_draft_get(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_version_get(UUID,TEXT,BIGINT) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_validate(UUID,TEXT,BIGINT,JSONB,TEXT) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_draft_create(JSONB,TEXT,TEXT,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_draft_update(UUID,BIGINT,JSONB,TEXT,TEXT,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_template_draft_publish(UUID,BIGINT,BOOLEAN,JSONB,TEXT,TEXT,TEXT,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION
  admin_rpc.sensor_template_list(UUID), admin_rpc.sensor_template_draft_get(UUID),
  admin_rpc.sensor_template_version_get(UUID,TEXT,BIGINT),
  admin_rpc.sensor_template_validate(UUID,TEXT,BIGINT,JSONB,TEXT),
  admin_rpc.sensor_template_draft_create(JSONB,TEXT,TEXT,UUID),
  admin_rpc.sensor_template_draft_update(UUID,BIGINT,JSONB,TEXT,TEXT,UUID),
  admin_rpc.sensor_template_draft_publish(UUID,BIGINT,BOOLEAN,JSONB,TEXT,TEXT,TEXT,UUID)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_template_list(UUID), admin_rpc.sensor_template_draft_get(UUID),
  admin_rpc.sensor_template_version_get(UUID,TEXT,BIGINT),
  admin_rpc.sensor_template_validate(UUID,TEXT,BIGINT,JSONB,TEXT),
  admin_rpc.sensor_template_draft_create(JSONB,TEXT,TEXT,UUID),
  admin_rpc.sensor_template_draft_update(UUID,BIGINT,JSONB,TEXT,TEXT,UUID),
  admin_rpc.sensor_template_draft_publish(UUID,BIGINT,BOOLEAN,JSONB,TEXT,TEXT,TEXT,UUID)
  TO huahai_admin_login;

COMMIT;
