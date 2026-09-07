\set ON_ERROR_STOP on

-- Phase 3 production administration RPC: batches, inspection evidence and alerts.
-- The shared LOGIN keeps EXECUTE-only access. Scoped table access is mediated by
-- a backend-pid + txid capability created by 005 in the same transaction.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
DECLARE expected_adapter_checksum CONSTANT TEXT := encode(public.digest(
  '005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation', 'sha256'), 'hex');
DECLARE expected_phase3_checksum CONSTANT TEXT := encode(public.digest(
  '006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment', 'sha256'), 'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM iam.schema_migrations
    WHERE migration_key = '005_admin_rpc_rls' AND status = 'APPLIED'
      AND contract_checksum = expected_adapter_checksum
  ) THEN
    RAISE EXCEPTION '006 requires exact APPLIED 005_admin_rpc_rls v3 contract';
  END IF;
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
  WHERE migration_key = '006_admin_phase3_rpc';
  IF installed_checksum IS NOT NULL AND installed_checksum <> expected_phase3_checksum THEN
    RAISE EXCEPTION '006_admin_phase3_rpc checksum mismatch';
  END IF;
END
$$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Phase 3 columns preserve the richer HTTP evidence contract without rewriting
-- legacy rows from 001/004. New RPC-created rows always populate these fields.
ALTER TABLE iot.inspection_records
  ADD COLUMN IF NOT EXISTS result_payload JSONB,
  ADD COLUMN IF NOT EXISTS payload_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS source_type VARCHAR(24),
  ADD COLUMN IF NOT EXISTS revision_no INTEGER NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS original_inspection_id UUID
    REFERENCES iot.inspection_records(inspection_id),
  ADD COLUMN IF NOT EXISTS supersedes_inspection_id UUID
    REFERENCES iot.inspection_records(inspection_id),
  ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS cancelled_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS cancellation_reason TEXT;

ALTER TABLE iot.inspection_assets
  ADD COLUMN IF NOT EXISTS original_filename TEXT,
  ADD COLUMN IF NOT EXISTS storage_status VARCHAR(24) NOT NULL DEFAULT 'CLEARED',
  ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES iam.admin_users(user_id);

ALTER TABLE iot.alerts
  ADD COLUMN IF NOT EXISTS source_type VARCHAR(24) NOT NULL DEFAULT 'DEVICE',
  ADD COLUMN IF NOT EXISTS acknowledged_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS acknowledged_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS resolved_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS suppressed_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS suppressed_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS disposition_conclusion TEXT,
  ADD COLUMN IF NOT EXISTS disposition_evidence_ref TEXT;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.inspection_records'::regclass
      AND conname = 'phase3_inspection_payload_hash_ck') THEN
    ALTER TABLE iot.inspection_records ADD CONSTRAINT phase3_inspection_payload_hash_ck
      CHECK (payload_hash IS NULL OR payload_hash ~ '^[0-9a-f]{64}$');
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.inspection_records'::regclass
      AND conname = 'phase3_inspection_source_type_ck') THEN
    ALTER TABLE iot.inspection_records ADD CONSTRAINT phase3_inspection_source_type_ck
      CHECK (source_type IS NULL OR source_type IN ('LAB', 'MANUAL', 'TEST_GENERATOR', 'DEVICE'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.inspection_records'::regclass
      AND conname = 'phase3_inspection_revision_positive_ck') THEN
    ALTER TABLE iot.inspection_records ADD CONSTRAINT phase3_inspection_revision_positive_ck
      CHECK (revision_no > 0);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.inspection_records'::regclass
      AND conname = 'phase3_inspection_revision_links_ck') THEN
    ALTER TABLE iot.inspection_records ADD CONSTRAINT phase3_inspection_revision_links_ck
      CHECK (
        (original_inspection_id IS NULL AND supersedes_inspection_id IS NULL)
        OR (original_inspection_id IS NOT NULL AND supersedes_inspection_id IS NOT NULL)
      );
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.inspection_records'::regclass
      AND conname = 'phase3_inspection_cancellation_ck') THEN
    ALTER TABLE iot.inspection_records ADD CONSTRAINT phase3_inspection_cancellation_ck
      CHECK (
        (result_status <> 'CANCELLED' AND cancelled_at IS NULL
          AND cancelled_by IS NULL AND cancellation_reason IS NULL)
        OR (result_status = 'CANCELLED' AND cancelled_at IS NOT NULL
          AND cancelled_by IS NOT NULL AND btrim(cancellation_reason) <> '')
      ) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.inspection_assets'::regclass
      AND conname = 'phase3_inspection_asset_status_ck') THEN
    ALTER TABLE iot.inspection_assets ADD CONSTRAINT phase3_inspection_asset_status_ck
      CHECK (storage_status IN ('QUARANTINED', 'CLEARED', 'REJECTED'));
  END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS production_batches_one_active_station_uq
  ON iot.production_batches(station_id) WHERE status = 'ACTIVE';
CREATE UNIQUE INDEX IF NOT EXISTS inspection_records_one_live_child_uq
  ON iot.inspection_records(supersedes_inspection_id)
  WHERE supersedes_inspection_id IS NOT NULL AND result_status <> 'CANCELLED';
CREATE UNIQUE INDEX IF NOT EXISTS inspection_assets_inspection_sha256_uq
  ON iot.inspection_assets(inspection_id, sha256);

-- 004 used the internal colon spelling before the HTTP contract was frozen.
-- Accept both historical and current exact action names while preserving every
-- other 004 finalization/immutability invariant.
CREATE OR REPLACE FUNCTION iot.enforce_inspection_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.result_status <> 'PENDING' THEN
      RAISE EXCEPTION 'inspection initial status must be PENDING';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.result_status <> 'PENDING' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'finalized inspection is immutable; create an inspection revision';
  END IF;
  IF NEW.result_status IS DISTINCT FROM OLD.result_status
     AND NOT (OLD.result_status = 'PENDING'
       AND NEW.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE', 'CANCELLED')) THEN
    RAISE EXCEPTION 'invalid inspection transition % -> %', OLD.result_status, NEW.result_status;
  END IF;
  IF NEW.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE') AND (
    NEW.result IS NULL OR NEW.reported_at IS NULL OR NEW.finalized_by IS NULL
    OR NEW.finalization_change_request_id IS NULL OR NOT EXISTS (
      SELECT 1 FROM iam.change_requests AS request
      WHERE request.request_id = NEW.finalization_change_request_id
        AND request.status = 'APPLIED'
        AND request.action IN ('inspection:finalize', 'inspection.finalize')
        AND request.applied_by = NEW.finalized_by
    )
  ) THEN
    RAISE EXCEPTION 'final inspection requires result, report time, and applied finalization request';
  END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iot.enforce_admin_alert_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF OLD.status IN ('RESOLVED', 'SUPPRESSED') AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal alert is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'OPEN' AND NEW.status IN ('ACKNOWLEDGED', 'RESOLVED', 'SUPPRESSED'))
    OR (OLD.status = 'ACKNOWLEDGED' AND NEW.status IN ('RESOLVED', 'SUPPRESSED'))
  ) THEN
    RAISE EXCEPTION 'invalid alert state transition % -> %', OLD.status, NEW.status;
  END IF;
  IF current_user = 'huahai_admin_data_rpc_owner' THEN
    IF NEW.status = 'ACKNOWLEDGED'
       AND (NEW.acknowledged_by IS NULL OR NEW.acknowledged_at IS NULL) THEN
      RAISE EXCEPTION 'acknowledged alert requires actor and timestamp';
    END IF;
    IF NEW.status = 'RESOLVED' AND (
      NEW.resolved_by IS NULL OR NEW.resolved_at IS NULL
      OR btrim(coalesce(NEW.disposition_conclusion, '')) = ''
      OR btrim(coalesce(NEW.disposition_evidence_ref, '')) = ''
    ) THEN RAISE EXCEPTION 'resolved alert requires disposition evidence'; END IF;
    IF NEW.status = 'SUPPRESSED' AND (
      NEW.suppressed_by IS NULL OR NEW.suppressed_at IS NULL
      OR btrim(coalesce(NEW.disposition_conclusion, '')) = ''
      OR btrim(coalesce(NEW.disposition_evidence_ref, '')) = ''
    ) THEN RAISE EXCEPTION 'suppressed alert requires disposition evidence'; END IF;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS phase3_alerts_state_guard ON iot.alerts;
CREATE TRIGGER phase3_alerts_state_guard BEFORE UPDATE ON iot.alerts
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_admin_alert_state();

-- Fixed permission vocabulary. New Phase 3 actions remain mapped only to the
-- already-frozen system roles; there is still no custom-role administration.
INSERT INTO iam.permissions(permission_code, resource, action, risk_level, maker_checker_required)
VALUES
  ('batch:cancel', 'batch', 'cancel', 'HIGH', true),
  ('alert:read', 'alert', 'read', 'NORMAL', false),
  ('alert:ack', 'alert', 'acknowledge', 'SENSITIVE', false),
  ('alert:dispose', 'alert', 'dispose', 'HIGH', false)
ON CONFLICT (permission_code) DO NOTHING;

INSERT INTO iam.role_permissions(role_id, permission_id)
SELECT role.role_id, permission.permission_id
FROM iam.roles AS role
JOIN iam.permissions AS permission ON (
  permission.permission_code = 'alert:read'
  OR (permission.permission_code = 'inspection:create'
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'INSPECTOR'))
  OR (permission.permission_code = 'inspection:finalize'
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'INSPECTOR', 'REVIEWER'))
  OR (permission.permission_code = 'batch:cancel'
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'REVIEWER'))
  OR (permission.permission_code = 'alert:ack'
      AND role.role_code IN (
        'PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'CONTROL_OPERATOR'
      ))
  OR (permission.permission_code = 'alert:dispose'
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER'))
)
ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION iam.permission_for_admin_action(target_action TEXT)
RETURNS TEXT
LANGUAGE SQL
IMMUTABLE
SET search_path = pg_catalog
AS $$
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
    WHEN 'audit.read' THEN 'audit:read'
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
    ELSE NULL
  END
$$;

-- RLS helpers resolve every child row back to organization + station while
-- running under a non-login owner with a fixed search_path.
CREATE OR REPLACE FUNCTION iam.capability_allows_batch(target_batch_id UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.production_batches AS batch
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE batch.batch_id = target_batch_id), false)
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows_inspection(target_inspection_id UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.inspection_records AS inspection
    JOIN iot.production_batches AS batch ON batch.batch_id = inspection.batch_id
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE inspection.inspection_id = target_inspection_id), false)
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows_inspection_asset(target_asset_id UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.inspection_assets AS asset
    JOIN iot.inspection_records AS inspection ON inspection.inspection_id = asset.inspection_id
    JOIN iot.production_batches AS batch ON batch.batch_id = inspection.batch_id
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE asset.asset_id = target_asset_id), false)
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows_inspection_revision(target_revision_id UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.inspection_revisions AS revision
    JOIN iot.inspection_records AS inspection
      ON inspection.inspection_id = revision.original_inspection_id
    JOIN iot.production_batches AS batch ON batch.batch_id = inspection.batch_id
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE revision.revision_id = target_revision_id), false)
$$;

ALTER TABLE iot.production_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.production_batches FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.inspection_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.inspection_records FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.inspection_assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.inspection_assets FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.inspection_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.inspection_revisions FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.alerts FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_production_batches_access ON iot.production_batches;
DROP POLICY IF EXISTS admin_production_batches_scope ON iot.production_batches;
CREATE POLICY service_production_batches_access ON iot.production_batches
  USING (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_worker', 'huahai_api', 'huahai_ai',
    'huahai_inspection', 'huahai_control', 'huahai_backup', 'huahai_runtime'
  ))
  WITH CHECK (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_worker', 'huahai_api', 'huahai_ai',
    'huahai_inspection', 'huahai_control', 'huahai_backup', 'huahai_runtime'
  ));
CREATE POLICY admin_production_batches_scope ON iot.production_batches
  USING (iam.capability_allows_station(station_id))
  WITH CHECK (iam.capability_allows_station(station_id));

DROP POLICY IF EXISTS service_inspection_records_access ON iot.inspection_records;
DROP POLICY IF EXISTS admin_inspection_records_scope ON iot.inspection_records;
CREATE POLICY service_inspection_records_access ON iot.inspection_records
  USING (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_api', 'huahai_ai',
    'huahai_inspection', 'huahai_backup', 'huahai_runtime'
  ))
  WITH CHECK (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_api', 'huahai_ai',
    'huahai_inspection', 'huahai_backup', 'huahai_runtime'
  ));
CREATE POLICY admin_inspection_records_scope ON iot.inspection_records
  USING (iam.capability_allows_batch(batch_id))
  WITH CHECK (iam.capability_allows_batch(batch_id));

DROP POLICY IF EXISTS service_inspection_assets_access ON iot.inspection_assets;
DROP POLICY IF EXISTS admin_inspection_assets_scope ON iot.inspection_assets;
CREATE POLICY service_inspection_assets_access ON iot.inspection_assets
  USING (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_api', 'huahai_ai',
    'huahai_inspection', 'huahai_backup', 'huahai_runtime'
  ))
  WITH CHECK (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_api', 'huahai_ai',
    'huahai_inspection', 'huahai_backup', 'huahai_runtime'
  ));
CREATE POLICY admin_inspection_assets_scope ON iot.inspection_assets
  USING (iam.capability_allows_inspection(inspection_id))
  WITH CHECK (iam.capability_allows_inspection(inspection_id));

DROP POLICY IF EXISTS service_inspection_revisions_access ON iot.inspection_revisions;
DROP POLICY IF EXISTS admin_inspection_revisions_scope ON iot.inspection_revisions;
CREATE POLICY service_inspection_revisions_access ON iot.inspection_revisions
  USING (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_inspection', 'huahai_backup', 'huahai_runtime'
  ))
  WITH CHECK (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_inspection', 'huahai_backup', 'huahai_runtime'
  ));
CREATE POLICY admin_inspection_revisions_scope ON iot.inspection_revisions
  USING (iam.capability_allows_inspection(original_inspection_id))
  WITH CHECK (iam.capability_allows_inspection(original_inspection_id));

DROP POLICY IF EXISTS service_alerts_access ON iot.alerts;
DROP POLICY IF EXISTS admin_alerts_scope ON iot.alerts;
CREATE POLICY service_alerts_access ON iot.alerts
  USING (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_worker', 'huahai_api', 'huahai_ai',
    'huahai_control', 'huahai_backup', 'huahai_runtime'
  ))
  WITH CHECK (current_user IN (
    'huahai_admin_rpc_owner', 'huahai_worker', 'huahai_api', 'huahai_ai',
    'huahai_control', 'huahai_backup', 'huahai_runtime'
  ));
CREATE POLICY admin_alerts_scope ON iot.alerts
  USING (iam.capability_allows_station(station_id))
  WITH CHECK (iam.capability_allows_station(station_id));

-- JSON projections keep the Phase 3 HTTP model independent from legacy column
-- names. No attachment URL or object bytes are projected.
CREATE OR REPLACE FUNCTION admin_rpc.batch_json(row_value iot.production_batches)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'batch_id', row_value.batch_id, 'station_id', row_value.station_id,
    'batch_code', row_value.batch_code, 'commodity', row_value.species,
    'planned_started_at', row_value.traceability #>> '{admin_phase3,planned_started_at}',
    'status', row_value.status, 'source_type', 'ADMIN_MANAGED', 'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.inspection_json(row_value iot.inspection_records)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'inspection_id', row_value.inspection_id,
    'original_inspection_id', row_value.original_inspection_id,
    'supersedes_revision_id', row_value.supersedes_inspection_id,
    'batch_id', row_value.batch_id, 'revision_no', row_value.revision_no,
    'status', row_value.result_status,
    'result_payload', coalesce(row_value.result_payload, row_value.metadata, '{}'::jsonb),
    'payload_hash', coalesce(row_value.payload_hash,
      encode(public.digest(coalesce(row_value.metadata, '{}'::jsonb)::text, 'sha256'), 'hex')),
    'created_by', coalesce(row_value.created_by::text, 'service-import'),
    'source_type', coalesce(row_value.source_type,
      CASE WHEN row_value.laboratory = 'TEST_GENERATOR' THEN 'TEST_GENERATOR'
           WHEN row_value.laboratory <> '' THEN 'LAB' ELSE 'MANUAL' END),
    'created_at', row_value.created_at, 'finalized_at', row_value.reported_at,
    'finalized_by', row_value.finalized_by, 'cancelled_at', row_value.cancelled_at,
    'cancelled_by', row_value.cancelled_by,
    'cancellation_reason', row_value.cancellation_reason, 'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.inspection_attachment_json(row_value iot.inspection_assets)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'attachment_id', row_value.asset_id, 'inspection_id', row_value.inspection_id,
    'filename', coalesce(row_value.original_filename, row_value.oss_key),
    'content_type', row_value.content_type, 'byte_size', row_value.size_bytes,
    'sha256', row_value.sha256, 'storage_status', row_value.storage_status,
    'created_by', coalesce(row_value.created_by::text, 'service-import'),
    'created_at', row_value.created_at
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.alert_json(row_value iot.alerts)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'alert_id', row_value.alert_id, 'station_id', row_value.station_id,
    'alert_code', row_value.alert_type, 'severity', row_value.severity,
    'message', row_value.message, 'source_type', row_value.source_type,
    'status', row_value.status,
    'acknowledged_by', coalesce(row_value.acknowledged_by::text,
      CASE WHEN row_value.status = 'ACKNOWLEDGED' THEN row_value.handled_by END),
    'acknowledged_at', coalesce(row_value.acknowledged_at,
      CASE WHEN row_value.status = 'ACKNOWLEDGED' THEN row_value.handled_at END),
    'resolved_by', row_value.resolved_by, 'resolved_at', row_value.resolved_at,
    'suppressed_by', row_value.suppressed_by, 'suppressed_at', row_value.suppressed_at,
    'disposition_conclusion', row_value.disposition_conclusion,
    'disposition_evidence_ref', row_value.disposition_evidence_ref,
    'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase3_scope_hash(org_id UUID, target_station_id UUID)
RETURNS CHAR(64) LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT encode(public.digest(jsonb_build_object(
    'organization_id', org_id, 'station_id', target_station_id
  )::text, 'sha256'), 'hex')
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase3_batch_binding(row_value iot.production_batches)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'batch_id', row_value.batch_id, 'station_id', row_value.station_id,
    'batch_code', row_value.batch_code, 'status', row_value.status,
    'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase3_inspection_binding(row_value iot.inspection_records)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'inspection_id', row_value.inspection_id, 'batch_id', row_value.batch_id,
    'status', row_value.result_status, 'payload_hash', row_value.payload_hash,
    'version', row_value.version
  )
$$;

-- Scoped read RPCs. RLS is still authoritative even when no scope id is passed
-- into authorize_request for a collection query.
CREATE OR REPLACE FUNCTION admin_rpc.list_batches()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('batch.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.batch_json(batch) ORDER BY batch.batch_code)
    FROM iot.production_batches AS batch), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_batch(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE row_value iot.production_batches%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('batch.read');
  SELECT * INTO row_value FROM iot.production_batches
  WHERE batch_id::text = identifier OR batch_code = identifier
  ORDER BY (batch_code = identifier) DESC LIMIT 1;
  RETURN CASE WHEN row_value.batch_id IS NULL THEN NULL ELSE admin_rpc.batch_json(row_value) END;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_inspections()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('inspection.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.inspection_json(inspection)
    ORDER BY inspection.batch_id, inspection.revision_no, inspection.inspection_id)
    FROM iot.inspection_records AS inspection), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_inspection(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE row_value iot.inspection_records%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('inspection.read');
  SELECT * INTO row_value FROM iot.inspection_records WHERE inspection_id = identifier;
  RETURN CASE WHEN row_value.inspection_id IS NULL
    THEN NULL ELSE admin_rpc.inspection_json(row_value) END;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_inspection_attachments(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('inspection.read');
  IF NOT EXISTS (SELECT 1 FROM iot.inspection_records WHERE inspection_id = identifier) THEN
    RETURN '[]'::jsonb;
  END IF;
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.inspection_attachment_json(asset)
    ORDER BY asset.asset_id) FROM iot.inspection_assets AS asset
    WHERE asset.inspection_id = identifier), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_alerts()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('alert.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.alert_json(alert) ORDER BY alert.alert_id)
    FROM iot.alerts AS alert), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_alert(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE row_value iot.alerts%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('alert.read');
  SELECT * INTO row_value FROM iot.alerts WHERE alert_id = identifier;
  RETURN CASE WHEN row_value.alert_id IS NULL THEN NULL ELSE admin_rpc.alert_json(row_value) END;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_phase3_change_request(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam AS $$
DECLARE request_value iam.change_requests%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('inspection.read');
  SELECT * INTO request_value FROM iam.change_requests
  WHERE request_id = identifier AND action IN ('inspection.finalize', 'batch.cancel');
  IF request_value.request_id IS NULL OR NOT iam.capability_allows(
    request_value.organization_id, request_value.station_id
  ) THEN RETURN NULL; END IF;
  RETURN admin_rpc.change_request_json(identifier);
END
$$;

-- Batch writes ---------------------------------------------------------
CREATE OR REPLACE FUNCTION admin_rpc.create_batch(
  station_value UUID, batch_code_value TEXT, commodity_value TEXT,
  planned_started_at_value TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE row_value iot.production_batches%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE occurred_at TIMESTAMPTZ;
BEGIN
  actor := iam.require_capability('batch.create');
  IF btrim(batch_code_value) = '' OR btrim(commodity_value) = ''
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.stations WHERE station_id = station_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  occurred_at := (command_value #>> '{audit_event,occurred_at}')::timestamptz;
  INSERT INTO iot.production_batches(
    station_id, batch_code, species, start_date, traceability, status
  ) VALUES (
    station_value, batch_code_value, commodity_value,
    coalesce(planned_started_at_value::date, occurred_at::date),
    jsonb_build_object('admin_phase3', jsonb_build_object(
      'planned_started_at', to_jsonb(planned_started_at_value)
    )), 'PLANNED'
  ) RETURNING * INTO row_value;
  result := admin_rpc.batch_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'production_batch',
    row_value.batch_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_CODE_CONFLICT';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.update_batch(
  identifier TEXT, expected_version BIGINT, changes JSONB, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE row_value iot.production_batches%ROWTYPE;
DECLARE before_value JSONB; DECLARE result JSONB; DECLARE cached JSONB;
DECLARE phase3_meta JSONB;
BEGIN
  actor := iam.require_capability('batch.update');
  IF changes = '{}'::jsonb OR changes - 'commodity' - 'planned_started_at' <> '{}'::jsonb
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO row_value FROM iot.production_batches
  WHERE batch_id::text = identifier OR batch_code = identifier
  ORDER BY (batch_code = identifier) DESC LIMIT 1 FOR UPDATE;
  IF row_value.batch_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF row_value.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF row_value.status <> 'PLANNED' THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_PATCH_PLANNED_ONLY'; END IF;
  IF changes ? 'commodity' AND btrim(coalesce(changes ->> 'commodity', '')) = ''
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  before_value := admin_rpc.batch_json(row_value);
  phase3_meta := coalesce(row_value.traceability -> 'admin_phase3', '{}'::jsonb);
  IF changes ? 'planned_started_at' THEN
    phase3_meta := phase3_meta || jsonb_build_object(
      'planned_started_at', changes -> 'planned_started_at'
    );
  END IF;
  UPDATE iot.production_batches SET
    species = CASE WHEN changes ? 'commodity' THEN changes ->> 'commodity' ELSE species END,
    start_date = CASE
      WHEN changes ? 'planned_started_at' AND changes ->> 'planned_started_at' IS NOT NULL
        THEN (changes ->> 'planned_started_at')::timestamptz::date
      ELSE start_date END,
    traceability = traceability || jsonb_build_object('admin_phase3', phase3_meta)
  WHERE batch_id = row_value.batch_id RETURNING * INTO row_value;
  result := admin_rpc.batch_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'production_batch',
    row_value.batch_id::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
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
        AND other.batch_id <> row_value.batch_id) THEN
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

-- Inspection and quarantined attachment-metadata writes ----------------
CREATE OR REPLACE FUNCTION admin_rpc.create_inspection(
  batch_value UUID, result_payload_value JSONB, source_type_value TEXT,
  actor_value UUID, occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE batch_row iot.production_batches%ROWTYPE;
DECLARE station_row iot.stations%ROWTYPE; DECLARE row_value iot.inspection_records%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE next_revision INTEGER;
BEGIN
  actor := iam.require_capability('inspection.create');
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  IF source_type_value NOT IN ('LAB', 'MANUAL', 'TEST_GENERATOR')
    OR jsonb_typeof(result_payload_value) <> 'object'
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO batch_row FROM iot.production_batches WHERE batch_id = batch_value FOR UPDATE;
  IF batch_row.batch_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT * INTO station_row FROM iot.stations WHERE station_id = batch_row.station_id;
  IF station_row.source_type = 'TEST_GENERATOR' AND source_type_value IN ('LAB', 'DEVICE')
    THEN RAISE EXCEPTION 'HUAI_REASON:TEST_GENERATOR_SOURCE_FORBIDDEN'; END IF;
  SELECT coalesce(max(revision_no), 0) + 1 INTO next_revision
  FROM iot.inspection_records WHERE batch_id = batch_row.batch_id;
  INSERT INTO iot.inspection_records(
    batch_id, inspection_type, result_status, result, laboratory,
    sampled_at, metadata, result_payload, payload_hash, created_by,
    source_type, revision_no
  ) VALUES (
    batch_row.batch_id, 'OTHER', 'PENDING', NULL,
    CASE source_type_value WHEN 'LAB' THEN 'LAB'
      WHEN 'TEST_GENERATOR' THEN 'TEST_GENERATOR' ELSE 'ADMIN_MANAGED' END,
    occurred_at, '{}'::jsonb, result_payload_value,
    encode(public.digest(result_payload_value::text, 'sha256'), 'hex'),
    actor, source_type_value, next_revision
  ) RETURNING * INTO row_value;
  result := admin_rpc.inspection_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'inspection_record',
    row_value.inspection_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.append_inspection_revision(
  identifier UUID, result_payload_value JSONB, source_type_value TEXT,
  expected_version BIGINT, actor_value UUID, occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE prior iot.inspection_records%ROWTYPE;
DECLARE batch_row iot.production_batches%ROWTYPE; DECLARE station_row iot.stations%ROWTYPE;
DECLARE row_value iot.inspection_records%ROWTYPE; DECLARE root_id UUID;
DECLARE next_revision INTEGER; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('inspection.revise');
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  IF source_type_value NOT IN ('LAB', 'MANUAL', 'TEST_GENERATOR')
    OR jsonb_typeof(result_payload_value) <> 'object'
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO prior FROM iot.inspection_records WHERE inspection_id = identifier FOR UPDATE;
  IF prior.inspection_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF prior.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF prior.result_status NOT IN ('PASS', 'FAIL', 'INCONCLUSIVE') THEN
    RAISE EXCEPTION 'HUAI_REASON:INSPECTION_REVISION_FINALIZED_PARENT_REQUIRED';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.inspection_records AS child
    WHERE child.supersedes_inspection_id = prior.inspection_id
      AND child.result_status <> 'CANCELLED') THEN
    RAISE EXCEPTION 'HUAI_REASON:INSPECTION_REVISION_LEAF_REQUIRED';
  END IF;
  SELECT * INTO batch_row FROM iot.production_batches WHERE batch_id = prior.batch_id;
  SELECT * INTO station_row FROM iot.stations WHERE station_id = batch_row.station_id;
  IF station_row.source_type = 'TEST_GENERATOR' AND source_type_value IN ('LAB', 'DEVICE')
    THEN RAISE EXCEPTION 'HUAI_REASON:TEST_GENERATOR_SOURCE_FORBIDDEN'; END IF;
  root_id := coalesce(prior.original_inspection_id, prior.inspection_id);
  SELECT coalesce(max(revision_no), 0) + 1 INTO next_revision
  FROM iot.inspection_records
  WHERE inspection_id = root_id OR original_inspection_id = root_id;
  INSERT INTO iot.inspection_records(
    batch_id, inspection_type, result_status, result, laboratory,
    sampled_at, metadata, result_payload, payload_hash, created_by,
    source_type, revision_no, original_inspection_id, supersedes_inspection_id
  ) VALUES (
    prior.batch_id, prior.inspection_type, 'PENDING', NULL,
    CASE source_type_value WHEN 'LAB' THEN 'LAB'
      WHEN 'TEST_GENERATOR' THEN 'TEST_GENERATOR' ELSE 'ADMIN_MANAGED' END,
    occurred_at, '{}'::jsonb, result_payload_value,
    encode(public.digest(result_payload_value::text, 'sha256'), 'hex'),
    actor, source_type_value, next_revision, root_id, prior.inspection_id
  ) RETURNING * INTO row_value;
  result := admin_rpc.inspection_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'inspection_record',
    row_value.inspection_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:INSPECTION_REVISION_LEAF_REQUIRED';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.cancel_pending_inspection(
  identifier UUID, expected_version BIGINT, reason_value TEXT,
  actor_value UUID, occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE row_value iot.inspection_records%ROWTYPE;
DECLARE before_value JSONB; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('inspection.cancel');
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  IF btrim(coalesce(reason_value, '')) = ''
    THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_CANCELLATION_REASON_REQUIRED'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO row_value FROM iot.inspection_records WHERE inspection_id = identifier FOR UPDATE;
  IF row_value.inspection_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF row_value.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF row_value.result_status <> 'PENDING'
    THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_CANCEL_PENDING_REQUIRED'; END IF;
  IF EXISTS (SELECT 1 FROM iot.inspection_records AS child
    WHERE child.supersedes_inspection_id = row_value.inspection_id
      AND child.result_status <> 'CANCELLED') THEN
    RAISE EXCEPTION 'HUAI_REASON:INSPECTION_REVISION_LEAF_REQUIRED';
  END IF;
  before_value := admin_rpc.inspection_json(row_value);
  UPDATE iot.inspection_records SET result_status = 'CANCELLED',
    cancelled_at = occurred_at, cancelled_by = actor, cancellation_reason = reason_value
  WHERE inspection_id = identifier RETURNING * INTO row_value;
  result := admin_rpc.inspection_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'inspection_record',
    row_value.inspection_id::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.register_inspection_attachment(
  identifier UUID, filename_value TEXT, content_type_value TEXT, byte_size_value BIGINT,
  sha256_value CHAR(64), actor_value UUID, occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE row_value iot.inspection_assets%ROWTYPE; DECLARE asset_id_value UUID;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('inspection.attachment.register');
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  IF btrim(coalesce(filename_value, '')) = ''
     OR content_type_value NOT IN ('application/pdf', 'image/jpeg', 'image/png')
     OR byte_size_value NOT BETWEEN 1 AND 52428800
     OR sha256_value !~ '^[0-9a-f]{64}$'
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO inspection_value FROM iot.inspection_records
  WHERE inspection_id = identifier FOR UPDATE;
  IF inspection_value.inspection_id IS NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF inspection_value.result_status <> 'PENDING'
    THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_FINALIZED_IMMUTABLE'; END IF;
  IF EXISTS (SELECT 1 FROM iot.inspection_assets
    WHERE inspection_id = identifier AND sha256 = sha256_value) THEN
    RAISE EXCEPTION 'HUAI_REASON:ATTACHMENT_SHA256_DUPLICATE';
  END IF;
  asset_id_value := gen_random_uuid();
  INSERT INTO iot.inspection_assets(
    asset_id, inspection_id, oss_key, sha256, content_type, size_bytes,
    original_filename, storage_status, created_by, created_at
  ) VALUES (
    asset_id_value, identifier, 'quarantine-metadata-only/' || asset_id_value::text,
    sha256_value, content_type_value, byte_size_value, filename_value,
    'QUARANTINED', actor, occurred_at
  ) RETURNING * INTO row_value;
  result := admin_rpc.inspection_attachment_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'inspection_asset',
    row_value.asset_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:ATTACHMENT_SHA256_DUPLICATE';
END
$$;

-- Exact Phase 3 maker-checker lifecycle --------------------------------
CREATE OR REPLACE FUNCTION admin_rpc.create_phase3_change_request(
  action_value TEXT, identifier TEXT, base_version_value BIGINT,
  payload_value JSONB, expires_at_value TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE checker UUID; DECLARE object_type_value TEXT;
DECLARE object_id_value TEXT; DECLARE organization_value UUID; DECLARE station_value UUID;
DECLARE object_hash_value CHAR(64); DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
DECLARE permission_value TEXT; DECLARE original_maker UUID;
BEGIN
  actor := iam.require_capability(action_value);
  IF action_value NOT IN ('inspection.finalize', 'batch.cancel')
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_UNSUPPORTED'; END IF;
  IF expires_at_value <= (command_value #>> '{audit_event,occurred_at}')::timestamptz
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRY_INVALID'; END IF;
  IF action_value = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = identifier FOR UPDATE;
    IF inspection_value.inspection_id IS NULL
      THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF inspection_value.version <> base_version_value
      THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF inspection_value.result_status <> 'PENDING'
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_FINALIZATION_STATE_INVALID'; END IF;
    IF payload_value - 'payload_hash' - 'target_status' <> '{}'::jsonb
       OR payload_value ->> 'payload_hash' <> inspection_value.payload_hash
       OR payload_value ->> 'target_status' NOT IN ('PASS', 'FAIL', 'INCONCLUSIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:INSPECTION_FINALIZATION_PAYLOAD_INVALID';
    END IF;
    SELECT station.organization_id, station.station_id
      INTO organization_value, station_value
    FROM iot.production_batches AS batch
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE batch.batch_id = inspection_value.batch_id;
    object_type_value := 'inspection';
    object_id_value := inspection_value.inspection_id::text;
    original_maker := inspection_value.created_by;
    object_hash_value := encode(public.digest(
      admin_rpc.phase3_inspection_binding(inspection_value)::text, 'sha256'), 'hex');
    permission_value := 'inspection:finalize';
  ELSE
    SELECT * INTO batch_value FROM iot.production_batches
    WHERE batch_id::text = identifier OR batch_code = identifier
    ORDER BY (batch_code = identifier) DESC LIMIT 1 FOR UPDATE;
    IF batch_value.batch_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF batch_value.version <> base_version_value
      THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF batch_value.status <> 'ACTIVE'
      THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_CANCEL_ACTIVE_REQUIRED'; END IF;
    IF payload_value - 'target_status' - 'reason' <> '{}'::jsonb
       OR payload_value ->> 'target_status' <> 'CANCELLED'
       OR btrim(coalesce(payload_value ->> 'reason', '')) = '' THEN
      RAISE EXCEPTION 'HUAI_REASON:BATCH_CANCEL_REASON_REQUIRED';
    END IF;
    SELECT organization_id, station_id INTO organization_value, station_value
    FROM iot.stations WHERE station_id = batch_value.station_id;
    object_type_value := 'batch'; object_id_value := batch_value.batch_code;
    object_hash_value := encode(public.digest(
      admin_rpc.phase3_batch_binding(batch_value)::text, 'sha256'), 'hex');
    permission_value := 'batch:cancel'; original_maker := NULL;
  END IF;
  IF NOT iam.capability_allows(organization_value, station_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;

  SELECT binding.user_id INTO checker
  FROM iam.user_roles AS binding
  JOIN iam.roles AS role ON role.role_id = binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id = role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id = mapping.permission_id
  JOIN iam.admin_users AS users ON users.user_id = binding.user_id
  WHERE binding.user_id <> actor
    AND (original_maker IS NULL OR binding.user_id <> original_maker)
    -- This set exactly matches the HTTP review/apply role gate. Domain makers
    -- such as INSPECTOR/STATION_OPERATOR must never be frozen as the checker.
    AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER')
    AND users.status = 'ACTIVE' AND users.mfa_status = 'ENROLLED'
    AND EXISTS (
      SELECT 1 FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id = binding.user_id
        AND credential.confirmed_at IS NOT NULL AND credential.revoked_at IS NULL
    )
    AND permission.permission_code = permission_value
    AND binding.valid_from <= now()
    AND (binding.valid_until IS NULL OR binding.valid_until > now())
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id = binding.user_id AND scope.organization_id = organization_value
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id = binding.user_id AND any_scope.valid_from <= now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until > now()))
      OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
        WHERE scope.user_id = binding.user_id AND scope.station_id = station_value
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
  ORDER BY binding.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;

  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  payload_hash_value := encode(public.digest(payload_value::text, 'sha256'), 'hex');
  scope_hash_value := admin_rpc.phase3_scope_hash(organization_value, station_value);
  INSERT INTO iam.change_requests(
    action, object_type, object_id, organization_id, station_id, payload,
    payload_hash, base_version, scope_hash, evidence_hash, approval_policy,
    expires_at, created_by, intended_applier_id
  ) VALUES (
    action_value, object_type_value, object_id_value, organization_value, station_value,
    payload_value, payload_hash_value, base_version_value, scope_hash_value,
    object_hash_value, '{"required_approvals":1}'::jsonb, expires_at_value, actor, checker
  ) RETURNING * INTO request_value;
  result := admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    request_value.request_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.assert_phase3_change_binding(
  request_value iam.change_requests
)
RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE expected_hash CHAR(64);
DECLARE expected_scope CHAR(64); DECLARE organization_value UUID; DECLARE station_value UUID;
BEGIN
  IF request_value.action = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = request_value.object_id FOR UPDATE;
    IF inspection_value.inspection_id IS NULL
      THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    SELECT station.organization_id, station.station_id
      INTO organization_value, station_value
    FROM iot.production_batches AS batch
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE batch.batch_id = inspection_value.batch_id;
    expected_hash := encode(public.digest(
      admin_rpc.phase3_inspection_binding(inspection_value)::text, 'sha256'), 'hex');
    IF inspection_value.version <> request_value.base_version
       OR inspection_value.result_status <> 'PENDING'
       OR request_value.payload ->> 'payload_hash' <> inspection_value.payload_hash
       OR request_value.payload ->> 'target_status' NOT IN ('PASS', 'FAIL', 'INCONCLUSIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED';
    END IF;
  ELSIF request_value.action = 'batch.cancel' THEN
    SELECT * INTO batch_value FROM iot.production_batches
    WHERE batch_code = request_value.object_id FOR UPDATE;
    IF batch_value.batch_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    SELECT organization_id, station_id INTO organization_value, station_value
    FROM iot.stations WHERE station_id = batch_value.station_id;
    expected_hash := encode(public.digest(
      admin_rpc.phase3_batch_binding(batch_value)::text, 'sha256'), 'hex');
    IF batch_value.version <> request_value.base_version OR batch_value.status <> 'ACTIVE'
       OR request_value.payload ->> 'target_status' <> 'CANCELLED'
       OR btrim(coalesce(request_value.payload ->> 'reason', '')) = '' THEN
      RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED';
    END IF;
  ELSE RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_UNSUPPORTED'; END IF;
  expected_scope := admin_rpc.phase3_scope_hash(organization_value, station_value);
  IF request_value.organization_id IS DISTINCT FROM organization_value
     OR request_value.station_id IS DISTINCT FROM station_value
     OR request_value.scope_hash <> expected_scope
     OR request_value.evidence_hash <> expected_hash
     OR request_value.payload_hash <> encode(public.digest(request_value.payload::text, 'sha256'), 'hex')
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.submit_phase3_change_request(
  identifier UUID, actor_value UUID, occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF request_value.created_by <> actor
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_MAKER_REQUIRED'; END IF;
  IF request_value.expires_at <= occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.status <> 'DRAFT'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  PERFORM admin_rpc.assert_phase3_change_binding(request_value);
  before_value := admin_rpc.change_request_json(identifier);
  UPDATE iam.change_requests SET status = 'PENDING_REVIEW',
    submitted_by = actor, submitted_at = occurred_at WHERE request_id = identifier;
  result := admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    identifier::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.review_phase3_change_request(
  identifier UUID, reviewer_value UUID, decision_value TEXT,
  supplied_payload_hash CHAR(64), occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF decision_value NOT IN ('APPROVE', 'REJECT')
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF request_value.status <> 'PENDING_REVIEW'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.created_by = actor
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN'; END IF;
  IF request_value.intended_applier_id <> actor
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF request_value.action = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = request_value.object_id;
    IF inspection_value.created_by = actor
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_MAKER_CHECKER_FORBIDDEN'; END IF;
  END IF;
  PERFORM admin_rpc.assert_phase3_change_binding(request_value);
  before_value := admin_rpc.change_request_json(identifier);
  INSERT INTO iam.change_request_reviews(
    request_id, reviewer_id, sequence_no, decision, action, object_type,
    object_id, organization_id, station_id, base_version, payload_hash,
    scope_hash, evidence_hash, plan_hash, intended_applier_id, reviewed_at
  ) VALUES (
    identifier, actor, 1, decision_value, request_value.action,
    request_value.object_type, request_value.object_id,
    request_value.organization_id, request_value.station_id, request_value.base_version,
    request_value.payload_hash, request_value.scope_hash, request_value.evidence_hash,
    request_value.plan_hash, request_value.intended_applier_id, occurred_at
  );
  UPDATE iam.change_requests SET status = CASE decision_value
    WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END WHERE request_id = identifier;
  result := admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    identifier::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.apply_phase3_change_request(
  identifier UUID, actor_value UUID, supplied_payload_hash CHAR(64),
  expected_action_value TEXT, expected_object_id_value TEXT,
  occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE before_value JSONB;
DECLARE result_hash CHAR(64); DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF request_value.status = 'APPLIED'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status <> 'APPROVED'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.intended_applier_id <> actor OR request_value.created_by = actor
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF request_value.action <> expected_action_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  IF request_value.object_id <> expected_object_id_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_MISMATCH'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.change_request_reviews AS review
    WHERE review.request_id = identifier AND review.reviewer_id = actor
      AND review.decision = 'APPROVE' AND review.action = request_value.action
      AND review.object_type = request_value.object_type
      AND review.object_id = request_value.object_id
      AND review.payload_hash = request_value.payload_hash
      AND review.scope_hash = request_value.scope_hash
      AND review.evidence_hash = request_value.evidence_hash
      AND review.intended_applier_id = actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED';
  END IF;
  PERFORM admin_rpc.assert_phase3_change_binding(request_value);

  IF request_value.action = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = request_value.object_id FOR UPDATE;
    IF inspection_value.created_by = actor
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_MAKER_CHECKER_FORBIDDEN'; END IF;
    IF inspection_value.result_payload IS NULL OR inspection_value.result_payload = '{}'::jsonb
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_RESULT_REQUIRED'; END IF;
    IF EXISTS (SELECT 1 FROM iot.inspection_assets
      WHERE inspection_id = inspection_value.inspection_id
        AND storage_status <> 'CLEARED') THEN
      RAISE EXCEPTION 'HUAI_REASON:INSPECTION_ATTACHMENT_QUARANTINED';
    END IF;
    before_value := admin_rpc.inspection_json(inspection_value);
    result_hash := encode(public.digest(jsonb_build_object(
      'request_id', identifier, 'inspection_id', inspection_value.inspection_id,
      'target_status', request_value.payload ->> 'target_status', 'applied_by', actor
    )::text, 'sha256'), 'hex');
    UPDATE iam.change_requests SET status = 'APPLIED', applied_by = actor,
      applied_at = occurred_at, application_result_hash = result_hash,
      apply_result_ref = inspection_value.inspection_id::text
    WHERE request_id = identifier;
    UPDATE iot.inspection_records SET
      result_status = request_value.payload ->> 'target_status',
      result = result_payload::text, reported_at = occurred_at,
      finalized_by = actor, finalization_change_request_id = identifier
    WHERE inspection_id = inspection_value.inspection_id RETURNING * INTO inspection_value;
    PERFORM iam.consume_applied_change_request(
      identifier, request_value.action, request_value.object_type, request_value.object_id,
      request_value.organization_id, request_value.station_id, request_value.base_version,
      request_value.payload_hash, request_value.scope_hash, request_value.evidence_hash,
      actor, result_hash
    );
    result := jsonb_build_object(
      'change_request', admin_rpc.change_request_json(identifier),
      'inspection', admin_rpc.inspection_json(inspection_value)
    );
    PERFORM admin_rpc.write_success_audit(actor, command_value, 'inspection_record',
      inspection_value.inspection_id::text, before_value,
      admin_rpc.inspection_json(inspection_value));
  ELSE
    SELECT * INTO batch_value FROM iot.production_batches
    WHERE batch_code = request_value.object_id FOR UPDATE;
    before_value := admin_rpc.batch_json(batch_value);
    result_hash := encode(public.digest(jsonb_build_object(
      'request_id', identifier, 'batch_id', batch_value.batch_id,
      'target_status', 'CANCELLED', 'reason', request_value.payload ->> 'reason',
      'applied_by', actor
    )::text, 'sha256'), 'hex');
    UPDATE iam.change_requests SET status = 'APPLIED', applied_by = actor,
      applied_at = occurred_at, application_result_hash = result_hash,
      apply_result_ref = batch_value.batch_id::text WHERE request_id = identifier;
    UPDATE iot.production_batches SET status = 'CANCELLED'
    WHERE batch_id = batch_value.batch_id RETURNING * INTO batch_value;
    PERFORM iam.consume_applied_change_request(
      identifier, request_value.action, request_value.object_type, request_value.object_id,
      request_value.organization_id, request_value.station_id, request_value.base_version,
      request_value.payload_hash, request_value.scope_hash, request_value.evidence_hash,
      actor, result_hash
    );
    result := jsonb_build_object(
      'change_request', admin_rpc.change_request_json(identifier),
      'batch', admin_rpc.batch_json(batch_value)
    );
    PERFORM admin_rpc.write_success_audit(actor, command_value, 'production_batch',
      batch_value.batch_id::text, before_value, admin_rpc.batch_json(batch_value));
  END IF;
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- Alert disposition ----------------------------------------------------
CREATE OR REPLACE FUNCTION admin_rpc.transition_alert(
  identifier UUID, expected_version BIGINT, action_value TEXT, actor_value UUID,
  occurred_at TIMESTAMPTZ, conclusion_value TEXT, evidence_ref_value TEXT,
  command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE row_value iot.alerts%ROWTYPE; DECLARE target_status TEXT;
DECLARE before_value JSONB; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('alert.' || action_value);
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  target_status := CASE action_value WHEN 'ack' THEN 'ACKNOWLEDGED'
    WHEN 'resolve' THEN 'RESOLVED' WHEN 'suppress' THEN 'SUPPRESSED' ELSE NULL END;
  IF target_status IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF target_status IN ('RESOLVED', 'SUPPRESSED') AND (
    btrim(coalesce(conclusion_value, '')) = '' OR btrim(coalesce(evidence_ref_value, '')) = ''
  ) THEN RAISE EXCEPTION 'HUAI_REASON:ALERT_DISPOSITION_EVIDENCE_REQUIRED'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO row_value FROM iot.alerts WHERE alert_id = identifier FOR UPDATE;
  IF row_value.alert_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF row_value.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF NOT ((row_value.status = 'OPEN'
      AND target_status IN ('ACKNOWLEDGED', 'RESOLVED', 'SUPPRESSED'))
    OR (row_value.status = 'ACKNOWLEDGED'
      AND target_status IN ('RESOLVED', 'SUPPRESSED'))) THEN
    RAISE EXCEPTION 'HUAI_REASON:ALERT_STATE_TRANSITION_INVALID';
  END IF;
  before_value := admin_rpc.alert_json(row_value);
  UPDATE iot.alerts SET status = target_status, handled_at = occurred_at,
    handled_by = actor::text,
    acknowledged_by = CASE WHEN target_status = 'ACKNOWLEDGED' THEN actor ELSE acknowledged_by END,
    acknowledged_at = CASE WHEN target_status = 'ACKNOWLEDGED' THEN occurred_at ELSE acknowledged_at END,
    resolved_by = CASE WHEN target_status = 'RESOLVED' THEN actor ELSE resolved_by END,
    resolved_at = CASE WHEN target_status = 'RESOLVED' THEN occurred_at ELSE resolved_at END,
    suppressed_by = CASE WHEN target_status = 'SUPPRESSED' THEN actor ELSE suppressed_by END,
    suppressed_at = CASE WHEN target_status = 'SUPPRESSED' THEN occurred_at ELSE suppressed_at END,
    disposition_conclusion = CASE WHEN target_status IN ('RESOLVED', 'SUPPRESSED')
      THEN conclusion_value ELSE disposition_conclusion END,
    disposition_evidence_ref = CASE WHEN target_status IN ('RESOLVED', 'SUPPRESSED')
      THEN evidence_ref_value ELSE disposition_evidence_ref END
  WHERE alert_id = identifier RETURNING * INTO row_value;
  result := admin_rpc.alert_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'alert',
    row_value.alert_id::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- Ownership, explicit allow-list and contract -------------------------
GRANT SELECT, INSERT, UPDATE ON TABLE iot.production_batches,
  iot.inspection_records, iot.alerts TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON TABLE iot.inspection_assets TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iot.inspection_revisions TO huahai_admin_data_rpc_owner;

ALTER FUNCTION iam.capability_allows_batch(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_inspection(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_inspection_asset(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_inspection_revision(UUID) OWNER TO huahai_admin_rpc_owner;

DO $$
DECLARE function_row RECORD;
BEGIN
  FOR function_row IN
    SELECT namespace.nspname, procedure.proname,
      pg_get_function_identity_arguments(procedure.oid) AS args
    FROM pg_proc AS procedure
    JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'admin_rpc' AND procedure.proname = ANY (ARRAY[
      'batch_json', 'inspection_json', 'inspection_attachment_json', 'alert_json',
      'phase3_scope_hash', 'phase3_batch_binding', 'phase3_inspection_binding',
      'list_batches', 'get_batch', 'list_inspections', 'get_inspection',
      'list_inspection_attachments', 'list_alerts', 'get_alert',
      'get_phase3_change_request', 'create_batch', 'update_batch', 'transition_batch',
      'create_inspection', 'append_inspection_revision', 'cancel_pending_inspection',
      'register_inspection_attachment', 'create_phase3_change_request',
      'assert_phase3_change_binding', 'submit_phase3_change_request',
      'review_phase3_change_request', 'apply_phase3_change_request', 'transition_alert'
    ])
  LOOP
    EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_data_rpc_owner',
      function_row.nspname, function_row.proname, function_row.args);
  END LOOP;
END
$$;

GRANT EXECUTE ON FUNCTION iam.capability_allows_batch(UUID),
  iam.capability_allows_inspection(UUID), iam.capability_allows_inspection_asset(UUID),
  iam.capability_allows_inspection_revision(UUID)
TO huahai_admin_data_rpc_owner, huahai_ingest, huahai_worker, huahai_api,
  huahai_ai, huahai_inspection, huahai_control, huahai_backup;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_runtime') THEN
    GRANT EXECUTE ON FUNCTION iam.capability_allows_batch(UUID),
      iam.capability_allows_inspection(UUID), iam.capability_allows_inspection_asset(UUID),
      iam.capability_allows_inspection_revision(UUID) TO huahai_runtime;
  END IF;
END
$$;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION iam.capability_allows_batch(UUID),
  iam.capability_allows_inspection(UUID), iam.capability_allows_inspection_asset(UUID),
  iam.capability_allows_inspection_revision(UUID) FROM PUBLIC, huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

GRANT EXECUTE ON FUNCTION
  admin_rpc.list_batches(), admin_rpc.get_batch(TEXT),
  admin_rpc.list_inspections(), admin_rpc.get_inspection(UUID),
  admin_rpc.list_inspection_attachments(UUID), admin_rpc.list_alerts(),
  admin_rpc.get_alert(UUID), admin_rpc.get_phase3_change_request(UUID),
  admin_rpc.create_batch(UUID, TEXT, TEXT, TIMESTAMPTZ, JSONB),
  admin_rpc.update_batch(TEXT, BIGINT, JSONB, JSONB),
  admin_rpc.transition_batch(TEXT, BIGINT, TEXT, JSONB),
  admin_rpc.create_inspection(UUID, JSONB, TEXT, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.append_inspection_revision(UUID, JSONB, TEXT, BIGINT, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.cancel_pending_inspection(UUID, BIGINT, TEXT, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.register_inspection_attachment(UUID, TEXT, TEXT, BIGINT, CHAR, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.create_phase3_change_request(TEXT, TEXT, BIGINT, JSONB, TIMESTAMPTZ, JSONB),
  admin_rpc.submit_phase3_change_request(UUID, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.review_phase3_change_request(UUID, UUID, TEXT, CHAR, TIMESTAMPTZ, JSONB),
  admin_rpc.apply_phase3_change_request(UUID, UUID, CHAR, TEXT, TEXT, TIMESTAMPTZ, JSONB),
  admin_rpc.transition_alert(UUID, BIGINT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT, JSONB)
TO huahai_admin_login;

ALTER DEFAULT PRIVILEGES IN SCHEMA admin_rpc REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

INSERT INTO iam.schema_migrations(
  migration_key, contract_checksum, status, applied_at, last_verified_at, details
) VALUES (
  '006_admin_phase3_rpc',
  encode(public.digest(
    '006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment', 'sha256'
  ), 'hex'),
  'APPLIED', now(), now(), jsonb_build_object(
    'phase3', true, 'batch_rpc', true, 'inspection_rpc', true,
    'alert_rpc', true, 'attachment_metadata_only', true,
    'object_upload_scan_enabled', false, 'force_rls', true,
    'evidence_preserving_rollback', true
  )
)
ON CONFLICT (migration_key) DO UPDATE SET status = 'APPLIED',
  last_verified_at = excluded.last_verified_at, details = excluded.details
WHERE iam.schema_migrations.contract_checksum = excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.phase3_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, admin_rpc AS $$
  SELECT jsonb_build_object(
    'phase3_status', (SELECT status FROM iam.schema_migrations
      WHERE migration_key = '006_admin_phase3_rpc'),
    'phase3_checksum', (SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key = '006_admin_phase3_rpc'),
    'phase3', true,
    'force_rls_table_count', (SELECT count(*) FROM pg_catalog.pg_class AS relation
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
      WHERE namespace.nspname = 'iot' AND relation.relname IN (
        'production_batches', 'inspection_records', 'inspection_assets',
        'inspection_revisions', 'alerts'
      ) AND relation.relrowsecurity AND relation.relforcerowsecurity),
    'login_direct_table_access', EXISTS (SELECT 1 FROM pg_catalog.pg_class AS relation
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
      WHERE namespace.nspname IN ('iam', 'iot') AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
        AND has_table_privilege('huahai_admin_login', relation.oid,
          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')),
    'public_phase3_execute', EXISTS (SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
      WHERE namespace.nspname = 'admin_rpc' AND procedure.proname IN (
        'list_batches', 'get_batch', 'list_inspections', 'get_inspection',
        'create_batch', 'create_inspection', 'transition_alert'
      ) AND has_function_privilege('public', procedure.oid, 'EXECUTE')),
    'security_definer_search_path_fixed', NOT EXISTS (
      SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
      WHERE namespace.nspname IN ('iam', 'admin_rpc') AND procedure.prosecdef
        AND position('search_path=' IN replace(
          array_to_string(procedure.proconfig, ','), ' ', ''
        )) = 0
    ),
    'attachment_metadata_only', true, 'object_upload_scan_enabled', false
  )
$$;
ALTER FUNCTION admin_rpc.phase3_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.phase3_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.phase3_contract_status() TO huahai_admin_login;

DO $$
BEGIN
  IF has_table_privilege('huahai_admin_login', 'iot.production_batches', 'SELECT')
     OR has_table_privilege('huahai_admin_login', 'iot.inspection_records', 'SELECT')
     OR has_table_privilege('huahai_admin_login', 'iot.alerts', 'UPDATE') THEN
    RAISE EXCEPTION 'admin LOGIN received forbidden Phase 3 table access';
  END IF;
  IF (SELECT count(*) FROM pg_class AS relation JOIN pg_namespace AS namespace
      ON namespace.oid = relation.relnamespace
      WHERE namespace.nspname = 'iot' AND relation.relname IN (
        'production_batches', 'inspection_records', 'inspection_assets',
        'inspection_revisions', 'alerts'
      ) AND relation.relrowsecurity AND relation.relforcerowsecurity) <> 5 THEN
    RAISE EXCEPTION 'Phase 3 scope tables must use FORCE RLS';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_proc AS procedure JOIN pg_namespace AS namespace
    ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname IN ('iam', 'admin_rpc') AND procedure.prosecdef
      AND position('search_path=' IN replace(array_to_string(procedure.proconfig, ','), ' ', '')) = 0
  ) THEN RAISE EXCEPTION 'SECURITY DEFINER function lacks fixed search_path'; END IF;
  IF EXISTS (SELECT 1 FROM pg_roles AS owner_role
    WHERE owner_role.rolname IN (
      'huahai_schema_owner', 'huahai_admin_rpc_owner', 'huahai_admin_data_rpc_owner'
    ) AND (NOT EXISTS (SELECT 1 FROM pg_default_acl AS defaults
      WHERE defaults.defaclrole = owner_role.oid AND defaults.defaclnamespace = 0
        AND defaults.defaclobjtype = 'f') OR EXISTS (
      SELECT 1 FROM pg_default_acl AS defaults,
        LATERAL aclexplode(defaults.defaclacl) AS privilege
      WHERE defaults.defaclrole = owner_role.oid AND defaults.defaclnamespace = 0
        AND defaults.defaclobjtype = 'f' AND privilege.grantee = 0
        AND privilege.privilege_type = 'EXECUTE'
    ))) THEN RAISE EXCEPTION 'function owners must globally revoke default PUBLIC EXECUTE'; END IF;
END
$$;

COMMIT;
