\set ON_ERROR_STOP on

-- Phase 4 production administration RPC: evidence-backed advice review and
-- controlled feeding plan/command-draft preparation.  This migration does not
-- add dispatch, receipt, execution or emergency-stop capabilities.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
DECLARE expected_phase3_checksum CONSTANT TEXT := encode(public.digest(
  '006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment', 'sha256'), 'hex');
DECLARE expected_phase4_checksum CONSTANT TEXT := encode(public.digest(
  '007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination', 'sha256'), 'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM iam.schema_migrations
    WHERE migration_key = '006_admin_phase3_rpc' AND status = 'APPLIED'
      AND contract_checksum = expected_phase3_checksum) THEN
    RAISE EXCEPTION '007 requires exact APPLIED 006_admin_phase3_rpc v2 contract';
  END IF;
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
  WHERE migration_key = '007_admin_phase4_rpc';
  IF installed_checksum IS NOT NULL AND installed_checksum <> expected_phase4_checksum THEN
    RAISE EXCEPTION '007_admin_phase4_rpc checksum mismatch';
  END IF;
END
$$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Purpose and lifecycle status are database-derived, never caller claims.
-- Time eligibility remains a checked-at predicate because an unrevoked
-- credential may be not-yet-valid or expired.
ALTER TABLE iot.gateway_credentials
  ADD COLUMN IF NOT EXISTS credential_purpose TEXT
    GENERATED ALWAYS AS ('GATEWAY_AUTHENTICATION'::text) STORED,
  ADD COLUMN IF NOT EXISTS credential_status TEXT
    GENERATED ALWAYS AS (CASE WHEN revoked_at IS NULL THEN 'ACTIVE' ELSE 'REVOKED' END) STORED;

-- Versioned policy rows are inserted only by an approved release migration principal. No runtime
-- RPC can invent or approve a feeding rate.
CREATE TABLE IF NOT EXISTS iot.feeding_policy_registry (
  policy_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  species TEXT NOT NULL CHECK (btrim(species) <> ''),
  growth_stage TEXT NOT NULL CHECK (btrim(growth_stage) <> ''),
  policy_version VARCHAR(128) NOT NULL CHECK (btrim(policy_version) <> ''),
  base_feed_rate NUMERIC(12, 9) NOT NULL CHECK (base_feed_rate > 0 AND base_feed_rate <= 1),
  approved_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  source_ref TEXT NOT NULL CHECK (btrim(source_ref) <> ''),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  valid_from TIMESTAMPTZ NOT NULL,
  valid_until TIMESTAMPTZ,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'RETIRED')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (valid_until IS NULL OR valid_until > valid_from),
  UNIQUE (species, growth_stage, policy_version)
);

ALTER TABLE iot.feeding_plans
  ADD COLUMN IF NOT EXISTS gateway_id UUID REFERENCES iot.gateways(gateway_id),
  ADD COLUMN IF NOT EXISTS gateway_code VARCHAR(64),
  ADD COLUMN IF NOT EXISTS node_id VARCHAR(128),
  ADD COLUMN IF NOT EXISTS policy_species TEXT,
  ADD COLUMN IF NOT EXISTS policy_growth_stage TEXT,
  ADD COLUMN IF NOT EXISTS policy_version VARCHAR(128),
  ADD COLUMN IF NOT EXISTS policy_approved_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS base_feed_rate NUMERIC(12, 9),
  ADD COLUMN IF NOT EXISTS surviving_count NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS average_weight_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS average_age_days NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS biomass_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS base_daily_feed_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS target_daily_feed_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS already_committed_today_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS remaining_daily_feed_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS remaining_windows INTEGER,
  ADD COLUMN IF NOT EXISTS machine_and_batch_limit_kg NUMERIC(20, 6),
  ADD COLUMN IF NOT EXISTS phase4_evidence_set_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS created_by_user_id UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS submitted_by_user_id UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS submitted_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS reviewed_by_user_id UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS review_comment TEXT,
  ADD COLUMN IF NOT EXISTS phase4_review_request_id UUID REFERENCES iam.change_requests(request_id),
  ADD COLUMN IF NOT EXISTS phase4_review_request_consumed_at TIMESTAMPTZ;

ALTER TABLE iot.feeding_commands
  ADD COLUMN IF NOT EXISTS target_kg NUMERIC(14, 3),
  ADD COLUMN IF NOT EXISTS calibration_id UUID REFERENCES iot.sensor_calibrations(calibration_id),
  ADD COLUMN IF NOT EXISTS calibration_version VARCHAR(64),
  ADD COLUMN IF NOT EXISTS evidence_set_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS reservation_id UUID REFERENCES iot.feeding_reservations(reservation_id),
  ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;

ALTER TABLE iot.feeder_safety_states
  ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS phase4_release_request_id UUID REFERENCES iam.change_requests(request_id),
  ADD COLUMN IF NOT EXISTS release_request_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS release_requested_by UUID REFERENCES iam.admin_users(user_id),
  ADD COLUMN IF NOT EXISTS release_requested_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS release_request_consumed_at TIMESTAMPTZ;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'phase4_plan_fields_ck'
    AND conrelid = 'iot.feeding_plans'::regclass) THEN
    ALTER TABLE iot.feeding_plans ADD CONSTRAINT phase4_plan_fields_ck CHECK (
      phase4_evidence_set_hash IS NULL OR (
        phase4_evidence_set_hash ~ '^[0-9a-f]{64}$' AND gateway_id IS NOT NULL
        AND btrim(gateway_code) <> '' AND btrim(node_id) <> ''
        AND btrim(policy_species) <> '' AND btrim(policy_growth_stage) <> ''
        AND btrim(policy_version) <> '' AND policy_approved_by IS NOT NULL
        AND base_feed_rate > 0 AND base_feed_rate <= 1
        AND surviving_count > 0 AND average_weight_kg > 0 AND average_age_days > 0
        AND biomass_kg > 0 AND base_daily_feed_kg > 0 AND target_daily_feed_kg > 0
        AND already_committed_today_kg >= 0 AND remaining_daily_feed_kg > 0
        AND remaining_windows > 0 AND machine_and_batch_limit_kg > 0
        AND created_by_user_id IS NOT NULL
      )
    ) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'phase4_plan_admin_status_ck'
    AND conrelid = 'iot.feeding_plans'::regclass) THEN
    ALTER TABLE iot.feeding_plans ADD CONSTRAINT phase4_plan_admin_status_ck CHECK (
      phase4_evidence_set_hash IS NULL OR status IN (
        'DRAFT', 'PENDING_REVIEW', 'APPROVED', 'REJECTED', 'CANCELLED', 'EXPIRED'
      )
    ) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'phase4_command_draft_only_ck'
    AND conrelid = 'iot.feeding_commands'::regclass) THEN
    ALTER TABLE iot.feeding_commands ADD CONSTRAINT phase4_command_draft_only_ck CHECK (
      evidence_set_hash IS NULL OR (
        status = 'PENDING' AND dispatched_at IS NULL AND target_kg > 0
        AND calibration_id IS NOT NULL AND btrim(calibration_version) <> ''
        AND evidence_set_hash ~ '^[0-9a-f]{64}$' AND reservation_id IS NOT NULL
        AND version > 0
      )
    ) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'phase4_safety_request_ck'
    AND conrelid = 'iot.feeder_safety_states'::regclass) THEN
    ALTER TABLE iot.feeder_safety_states ADD CONSTRAINT phase4_safety_request_ck CHECK (
      (phase4_release_request_id IS NULL AND release_request_hash IS NULL
        AND release_requested_by IS NULL AND release_requested_at IS NULL)
      OR (phase4_release_request_id IS NOT NULL
        AND release_request_hash ~ '^[0-9a-f]{64}$'
        AND release_requested_by IS NOT NULL AND release_requested_at IS NOT NULL)
    ) NOT VALID;
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION iot.reject_phase4_policy_mutation()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'feeding policy registry is append-versioned and immutable';
END
$$;
DROP TRIGGER IF EXISTS feeding_policy_registry_immutable ON iot.feeding_policy_registry;
CREATE TRIGGER feeding_policy_registry_immutable BEFORE UPDATE OR DELETE
  ON iot.feeding_policy_registry FOR EACH ROW EXECUTE FUNCTION iot.reject_phase4_policy_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_phase4_feeding_plan_fields()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF NEW.phase4_evidence_set_hash IS NOT NULL AND TG_OP = 'UPDATE' AND (
    NEW.gateway_id IS DISTINCT FROM OLD.gateway_id OR NEW.gateway_code IS DISTINCT FROM OLD.gateway_code
    OR NEW.node_id IS DISTINCT FROM OLD.node_id OR NEW.policy_species IS DISTINCT FROM OLD.policy_species
    OR NEW.policy_growth_stage IS DISTINCT FROM OLD.policy_growth_stage
    OR NEW.policy_version IS DISTINCT FROM OLD.policy_version
    OR NEW.policy_approved_by IS DISTINCT FROM OLD.policy_approved_by
    OR NEW.base_feed_rate IS DISTINCT FROM OLD.base_feed_rate
    OR NEW.surviving_count IS DISTINCT FROM OLD.surviving_count
    OR NEW.average_weight_kg IS DISTINCT FROM OLD.average_weight_kg
    OR NEW.average_age_days IS DISTINCT FROM OLD.average_age_days
    OR NEW.biomass_kg IS DISTINCT FROM OLD.biomass_kg
    OR NEW.base_daily_feed_kg IS DISTINCT FROM OLD.base_daily_feed_kg
    OR NEW.target_daily_feed_kg IS DISTINCT FROM OLD.target_daily_feed_kg
    OR NEW.already_committed_today_kg IS DISTINCT FROM OLD.already_committed_today_kg
    OR NEW.remaining_daily_feed_kg IS DISTINCT FROM OLD.remaining_daily_feed_kg
    OR NEW.remaining_windows IS DISTINCT FROM OLD.remaining_windows
    OR NEW.machine_and_batch_limit_kg IS DISTINCT FROM OLD.machine_and_batch_limit_kg
    OR NEW.phase4_evidence_set_hash IS DISTINCT FROM OLD.phase4_evidence_set_hash
    OR NEW.created_by_user_id IS DISTINCT FROM OLD.created_by_user_id
  ) THEN RAISE EXCEPTION 'Phase 4 feeding calculation, policy, target, and evidence are immutable'; END IF;
  IF NEW.phase4_evidence_set_hash IS NOT NULL AND NEW.status IN (
    'DISPATCHED', 'EXECUTING', 'SUCCEEDED', 'FAILED'
  ) THEN RAISE EXCEPTION 'Phase 4 has no dispatch or execution state'; END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS phase4_feeding_plan_fields_guard ON iot.feeding_plans;
CREATE TRIGGER phase4_feeding_plan_fields_guard BEFORE INSERT OR UPDATE ON iot.feeding_plans
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_phase4_feeding_plan_fields();

CREATE OR REPLACE FUNCTION iot.reject_phase4_command_or_receipt_mutation()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'Phase 4 command drafts cannot be dispatched, receipted, or mutated';
END
$$;
DROP TRIGGER IF EXISTS phase4_command_draft_immutable ON iot.feeding_commands;
CREATE TRIGGER phase4_command_draft_immutable BEFORE UPDATE OR DELETE ON iot.feeding_commands
  FOR EACH ROW EXECUTE FUNCTION iot.reject_phase4_command_or_receipt_mutation();
DROP TRIGGER IF EXISTS phase4_execution_disabled ON iot.feeding_executions;
CREATE TRIGGER phase4_execution_disabled BEFORE INSERT OR UPDATE OR DELETE ON iot.feeding_executions
  FOR EACH ROW EXECUTE FUNCTION iot.reject_phase4_command_or_receipt_mutation();

CREATE OR REPLACE FUNCTION iam.permission_for_admin_action(target_action TEXT)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path = pg_catalog AS $$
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
    ELSE NULL
  END
$$;

-- Phase 4 scope helpers.  They never trust a caller-supplied organization.
CREATE OR REPLACE FUNCTION iam.capability_allows_advice(target_advice_id TEXT)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, advice.station_id)
    FROM iot.decision_advice AS advice JOIN iot.stations AS station
      ON station.station_id = advice.station_id WHERE advice.advice_id = target_advice_id), false)
$$;
CREATE OR REPLACE FUNCTION iam.capability_allows_feeding_plan(target_plan_id TEXT)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, batch.station_id)
    FROM iot.feeding_plans AS plan JOIN iot.production_batches AS batch ON batch.batch_id=plan.batch_id
    JOIN iot.stations AS station ON station.station_id=batch.station_id
    WHERE plan.plan_id=target_plan_id), false)
$$;
CREATE OR REPLACE FUNCTION iam.capability_allows_feeding_ledger(target_ledger_id UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, ledger.station_id)
    FROM iot.feeding_daily_ledgers AS ledger JOIN iot.stations AS station
      ON station.station_id=ledger.station_id WHERE ledger.ledger_id=target_ledger_id), false)
$$;
CREATE OR REPLACE FUNCTION iam.capability_allows_safety_state(target_safety_id UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
  SELECT coalesce((SELECT iam.capability_allows(station.organization_id, safety.station_id)
    FROM iot.feeder_safety_states AS safety JOIN iot.stations AS station
      ON station.station_id=safety.station_id WHERE safety.safety_state_id=target_safety_id), false)
$$;

ALTER TABLE iot.decision_advice ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.decision_advice FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.decision_evidence_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.decision_evidence_items FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.advice_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.advice_reviews FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_plans FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_evidence_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_evidence_snapshots FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_daily_ledgers ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_daily_ledgers FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_reservations ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_reservations FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.feeder_safety_states ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.feeder_safety_states FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_commands ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.feeding_commands FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS phase4_service_advice ON iot.decision_advice;
DROP POLICY IF EXISTS phase4_admin_advice ON iot.decision_advice;
CREATE POLICY phase4_service_advice ON iot.decision_advice USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_api','huahai_ai','huahai_control','huahai_backup','huahai_runtime'))
  WITH CHECK (current_user IN ('huahai_admin_rpc_owner','huahai_api','huahai_ai','huahai_control','huahai_backup','huahai_runtime'));
CREATE POLICY phase4_admin_advice ON iot.decision_advice USING (iam.capability_allows_advice(advice_id))
  WITH CHECK (iam.capability_allows_station(station_id));

DROP POLICY IF EXISTS phase4_service_advice_evidence ON iot.decision_evidence_items;
DROP POLICY IF EXISTS phase4_admin_advice_evidence ON iot.decision_evidence_items;
CREATE POLICY phase4_service_advice_evidence ON iot.decision_evidence_items USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_ai','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_ai','huahai_backup'));
CREATE POLICY phase4_admin_advice_evidence ON iot.decision_evidence_items
  USING (iam.capability_allows_advice(advice_id)) WITH CHECK (iam.capability_allows_advice(advice_id));

DROP POLICY IF EXISTS phase4_service_advice_reviews ON iot.advice_reviews;
DROP POLICY IF EXISTS phase4_admin_advice_reviews ON iot.advice_reviews;
CREATE POLICY phase4_service_advice_reviews ON iot.advice_reviews USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_api','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_api','huahai_backup'));
CREATE POLICY phase4_admin_advice_reviews ON iot.advice_reviews
  USING (iam.capability_allows_advice(advice_id)) WITH CHECK (iam.capability_allows_advice(advice_id));

DROP POLICY IF EXISTS phase4_service_plans ON iot.feeding_plans;
DROP POLICY IF EXISTS phase4_admin_plans ON iot.feeding_plans;
CREATE POLICY phase4_service_plans ON iot.feeding_plans USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_api','huahai_ai','huahai_control','huahai_backup','huahai_runtime'))
  WITH CHECK (current_user IN ('huahai_admin_rpc_owner','huahai_api','huahai_ai','huahai_control','huahai_backup','huahai_runtime'));
CREATE POLICY phase4_admin_plans ON iot.feeding_plans USING (iam.capability_allows_batch(batch_id))
  WITH CHECK (iam.capability_allows_batch(batch_id));

DROP POLICY IF EXISTS phase4_service_snapshots ON iot.feeding_evidence_snapshots;
DROP POLICY IF EXISTS phase4_admin_snapshots ON iot.feeding_evidence_snapshots;
CREATE POLICY phase4_service_snapshots ON iot.feeding_evidence_snapshots USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup'));
CREATE POLICY phase4_admin_snapshots ON iot.feeding_evidence_snapshots
  USING (iam.capability_allows_feeding_plan(plan_id)) WITH CHECK (iam.capability_allows_feeding_plan(plan_id));

DROP POLICY IF EXISTS phase4_service_ledgers ON iot.feeding_daily_ledgers;
DROP POLICY IF EXISTS phase4_admin_ledgers ON iot.feeding_daily_ledgers;
CREATE POLICY phase4_service_ledgers ON iot.feeding_daily_ledgers USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup'));
CREATE POLICY phase4_admin_ledgers ON iot.feeding_daily_ledgers USING (
  iam.capability_allows_station(station_id)) WITH CHECK (iam.capability_allows_station(station_id));

DROP POLICY IF EXISTS phase4_service_reservations ON iot.feeding_reservations;
DROP POLICY IF EXISTS phase4_admin_reservations ON iot.feeding_reservations;
CREATE POLICY phase4_service_reservations ON iot.feeding_reservations USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup'));
CREATE POLICY phase4_admin_reservations ON iot.feeding_reservations USING (
  iam.capability_allows_feeding_plan(plan_id)) WITH CHECK (iam.capability_allows_feeding_plan(plan_id));

DROP POLICY IF EXISTS phase4_service_safety ON iot.feeder_safety_states;
DROP POLICY IF EXISTS phase4_admin_safety ON iot.feeder_safety_states;
CREATE POLICY phase4_service_safety ON iot.feeder_safety_states USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_control','huahai_backup'));
CREATE POLICY phase4_admin_safety ON iot.feeder_safety_states USING (
  iam.capability_allows_station(station_id)) WITH CHECK (iam.capability_allows_station(station_id));

DROP POLICY IF EXISTS phase4_service_commands ON iot.feeding_commands;
DROP POLICY IF EXISTS phase4_admin_commands ON iot.feeding_commands;
CREATE POLICY phase4_service_commands ON iot.feeding_commands USING (current_user IN (
  'huahai_admin_rpc_owner','huahai_api','huahai_control','huahai_backup')) WITH CHECK (current_user IN (
  'huahai_admin_rpc_owner','huahai_api','huahai_control','huahai_backup'));
CREATE POLICY phase4_admin_commands ON iot.feeding_commands USING (
  iam.capability_allows_feeding_plan(plan_id)) WITH CHECK (iam.capability_allows_feeding_plan(plan_id));

-- Align the 004 evidence trigger with the HTTP contract: a scoped REVIEWER or
-- a global PLATFORM_SUPER_ADMIN may be the independent checker.  Every other
-- exact request/evidence/version binding remains mandatory.
CREATE OR REPLACE FUNCTION iot.enforce_advice_review_insert()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, iam AS $$
DECLARE actual_organization_id UUID; DECLARE actual_station_id UUID;
DECLARE actual_base_version BIGINT; DECLARE actual_generated_by_user_id UUID;
DECLARE actual_evidence_set_hash CHAR(64); DECLARE expected_payload_hash CHAR(64);
DECLARE expected_scope_hash CHAR(64); DECLARE expected_result_hash CHAR(64);
DECLARE request_row iam.change_requests%ROWTYPE;
BEGIN
  IF NEW.reviewer_user_id IS NULL OR NEW.change_request_id IS NULL THEN
    RAISE EXCEPTION 'AI review requires IAM reviewer and exact change request'; END IF;
  SELECT station.organization_id,advice.station_id,advice.version,advice.generated_by_user_id
  INTO actual_organization_id,actual_station_id,actual_base_version,actual_generated_by_user_id
  FROM iot.decision_advice AS advice JOIN iot.stations AS station
    ON station.station_id=advice.station_id
  WHERE advice.advice_id=NEW.advice_id AND advice.review_status='PENDING_REVIEW'
  FOR UPDATE OF advice;
  IF actual_station_id IS NULL THEN
    RAISE EXCEPTION 'AI review requires pending advice in a real station scope'; END IF;
  IF actual_generated_by_user_id=NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'AI advice generator cannot review own advice'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users AS reviewer
    WHERE reviewer.user_id=NEW.reviewer_user_id AND reviewer.status='ACTIVE'
      AND reviewer.mfa_status='ENROLLED' AND EXISTS (
        SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=reviewer.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND EXISTS (SELECT 1 FROM iam.user_roles AS binding JOIN iam.roles AS role
        ON role.role_id=binding.role_id WHERE binding.user_id=reviewer.user_id
          AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
          AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())
          AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
            EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
              WHERE scope.user_id=reviewer.user_id AND scope.organization_id=actual_organization_id
                AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))
            AND (NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
              WHERE any_scope.user_id=reviewer.user_id AND any_scope.valid_from<=now()
                AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
              OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
                WHERE scope.user_id=reviewer.user_id AND scope.station_id=actual_station_id
                  AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))
          )))
  ) THEN RAISE EXCEPTION 'AI reviewer lacks active MFA, review role, or exact scope'; END IF;
  actual_evidence_set_hash:=iot.compute_decision_evidence_set_hash(NEW.advice_id);
  expected_payload_hash:=iot.compute_advice_review_payload_hash(
    NEW.advice_id,NEW.decision,NEW.comment,NEW.reviewer_user_id);
  expected_scope_hash:=iot.compute_advice_review_scope_hash(
    actual_organization_id,actual_station_id);
  expected_result_hash:=iot.compute_advice_review_result_hash(
    NEW.advice_id,NEW.decision,actual_evidence_set_hash,NEW.reviewer_user_id);
  SELECT * INTO request_row FROM iam.change_requests
    WHERE request_id=NEW.change_request_id FOR UPDATE;
  IF request_row.status<>'APPROVED' OR request_row.action<>'advice:review'
    OR request_row.object_type<>'decision_advice' OR request_row.object_id<>NEW.advice_id
    OR request_row.organization_id IS DISTINCT FROM actual_organization_id
    OR request_row.station_id IS DISTINCT FROM actual_station_id
    OR request_row.base_version IS DISTINCT FROM actual_base_version
    OR request_row.payload_hash<>expected_payload_hash OR request_row.scope_hash<>expected_scope_hash
    OR request_row.evidence_hash<>actual_evidence_set_hash OR request_row.plan_hash IS NOT NULL
    OR request_row.intended_applier_id<>NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'AI review request does not exactly bind review, scope, version, evidence, and actor';
  END IF;
  NEW.reviewer:=NEW.reviewer_user_id::text; NEW.organization_id:=actual_organization_id;
  NEW.station_id:=actual_station_id; NEW.base_version:=actual_base_version;
  NEW.evidence_set_hash:=actual_evidence_set_hash; NEW.payload_hash:=expected_payload_hash;
  NEW.scope_hash:=expected_scope_hash; NEW.application_result_hash:=expected_result_hash;
  RETURN NEW;
END
$$;

-- Evidence projections always re-read the referenced PostgreSQL fact.
CREATE OR REPLACE FUNCTION admin_rpc.phase4_observation_evidence_json(
  source_event_id UUID, evidence_identifier TEXT, evidence_class_value TEXT
) RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, iot AS $$
  SELECT jsonb_build_object(
    'evidence_id', evidence_identifier, 'evidence_class', evidence_class_value,
    'source_id', event.event_id, 'station_id', event.station_id, 'batch_id', event.batch_id,
    'source_type', event.source_type, 'quality', event.quality,
    'observed_at', event.observed_at, 'metric_code', event.metric_code,
    'value', CASE WHEN event.value_text ~ '^[-+]?[0-9]+([.][0-9]+)?$'
      THEN to_jsonb(event.value_text::double precision) ELSE to_jsonb(event.value_text) END,
    'unit', definition.unit,
    'fresh_until', event.observed_at + CASE
      WHEN event.metric_code=41206 THEN interval '450 seconds'
      WHEN event.metric_code IN (41202,41207,41208) THEN interval '1350 seconds'
      WHEN event.metric_code IN (42402,42403,42404) THEN interval '24 hours'
      WHEN event.metric_code BETWEEN 41100 AND 41199 THEN interval '30 minutes'
      ELSE interval '1 hour' END,
    'calibration_id', calibration.calibration_id,
    'calibration_valid_from', calibration.valid_from,
    'calibration_valid_until', calibration.due_at,
    'calibration_revoked_at', calibration.revoked_at,
    'calibration_quality', calibration.quality_status,
    'calibration_purpose', calibration.calibration_purpose,
    'rate_kg_per_sec', NULL,
    'inspection_type', NULL, 'inspection_result_status', NULL,
    'effective_correction_quality', NULL,
    'effective_correction_invalidates', iot.observation_has_blocking_correction(event.event_id)
  )
  FROM iot.observation_events AS event
  JOIN iot.metric_definitions AS definition ON definition.code=event.metric_code
  LEFT JOIN LATERAL (
    SELECT calibration.* FROM iot.ingest_messages AS message
    JOIN iot.sensors AS sensor ON sensor.gateway_id=message.gateway_id
      AND sensor.metric_code=event.metric_code
    JOIN iot.sensor_calibrations AS calibration ON calibration.sensor_id=sensor.sensor_id
    WHERE message.message_id=event.ingest_message_id
      AND calibration.source_type<>'LEGACY_IMPORT'
      AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
      AND calibration.quality_status='VERIFIED'
      AND calibration.valid_from<=event.observed_at
      AND (calibration.due_at IS NULL OR calibration.due_at>event.observed_at)
      AND (calibration.revoked_at IS NULL OR calibration.revoked_at>event.observed_at)
    ORDER BY calibration.version_no DESC LIMIT 1
  ) AS calibration ON true
  WHERE event.event_id=source_event_id
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_calibration_evidence_json(
  source_calibration_id UUID, evidence_identifier TEXT, evidence_class_value TEXT
) RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, iot AS $$
  SELECT jsonb_build_object(
    'evidence_id', evidence_identifier, 'evidence_class', evidence_class_value,
    'source_id', calibration.calibration_id, 'station_id', gateway.station_id,
    'batch_id', NULL, 'source_type', CASE calibration.source_type
      WHEN 'LAB' THEN 'LAB' ELSE 'MANUAL' END,
    'quality', CASE calibration.quality_status WHEN 'VERIFIED' THEN 'GOOD' ELSE 'BAD' END,
    'observed_at', NULL, 'metric_code', NULL,
    'value', calibration.parameters -> 'kg_per_second', 'unit', 'kg/s', 'fresh_until', NULL,
    'calibration_id', calibration.calibration_id,
    'calibration_valid_from', calibration.valid_from,
    'calibration_valid_until', calibration.due_at,
    'calibration_revoked_at', calibration.revoked_at,
    'calibration_quality', calibration.quality_status,
    'calibration_purpose', calibration.calibration_purpose,
    'rate_kg_per_sec', calibration.parameters -> 'kg_per_second',
    'inspection_type', NULL, 'inspection_result_status', NULL,
    'effective_correction_quality', NULL, 'effective_correction_invalidates', false
  ) FROM iot.sensor_calibrations AS calibration
  JOIN iot.sensors AS sensor ON sensor.sensor_id=calibration.sensor_id
  JOIN iot.gateways AS gateway ON gateway.gateway_id=sensor.gateway_id
  WHERE calibration.calibration_id=source_calibration_id
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_advice_evidence_json(item iot.decision_evidence_items)
RETURNS JSONB LANGUAGE plpgsql STABLE SET search_path = pg_catalog, admin_rpc, iot AS $$
DECLARE result JSONB;
BEGIN
  IF item.evidence_type='OBSERVATION' THEN
    RETURN admin_rpc.phase4_observation_evidence_json(
      item.observation_event_id, item.evidence_item_id::text, 'OBSERVATION');
  ELSIF item.evidence_type='CALIBRATION' THEN
    RETURN admin_rpc.phase4_calibration_evidence_json(
      item.calibration_id, item.evidence_item_id::text, 'CALIBRATION');
  ELSIF item.evidence_type='INSPECTION' THEN
    SELECT jsonb_build_object(
      'evidence_id',item.evidence_item_id,'evidence_class','INSPECTION',
      'source_id',inspection.inspection_id,'station_id',batch.station_id,
      'batch_id',inspection.batch_id,'source_type',item.source_type,'quality',item.quality,
      'observed_at',coalesce(inspection.reported_at,inspection.sampled_at),'metric_code',NULL,
      'value',coalesce(inspection.result_payload,inspection.metadata),'unit',NULL,
      'fresh_until',coalesce(inspection.reported_at,inspection.sampled_at)+interval '7 days',
      'calibration_id',NULL,'calibration_valid_from',NULL,'calibration_valid_until',NULL,
      'calibration_revoked_at',NULL,'calibration_quality',NULL,'calibration_purpose',NULL,
      'rate_kg_per_sec',NULL,'inspection_type',inspection.inspection_type,
      'inspection_result_status',inspection.result_status,
      'effective_correction_quality',NULL,'effective_correction_invalidates',false
    ) INTO result FROM iot.inspection_records AS inspection
    JOIN iot.production_batches AS batch ON batch.batch_id=inspection.batch_id
    WHERE inspection.inspection_id=item.inspection_id;
    RETURN result;
  ELSE
    SELECT jsonb_build_object(
      'evidence_id',item.evidence_item_id,'evidence_class','BATCH','source_id',batch.batch_id,
      'station_id',batch.station_id,'batch_id',batch.batch_id,'source_type','MANUAL','quality','GOOD',
      'observed_at',NULL,'metric_code',NULL,'value',batch.status,'unit',NULL,'fresh_until',NULL,
      'calibration_id',NULL,'calibration_valid_from',NULL,'calibration_valid_until',NULL,
      'calibration_revoked_at',NULL,'calibration_quality',NULL,'calibration_purpose',NULL,
      'rate_kg_per_sec',NULL,'inspection_type',NULL,'inspection_result_status',NULL,
      'effective_correction_quality',NULL,'effective_correction_invalidates',false
    ) INTO result FROM iot.production_batches AS batch WHERE batch.batch_id=item.batch_id;
    RETURN result;
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_advice_json(row_value iot.decision_advice)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, admin_rpc, iot AS $$
  SELECT jsonb_build_object(
    'advice_id',row_value.advice_id,'station_id',row_value.station_id,'batch_id',row_value.batch_id,
    'advice_type',row_value.advice_type,'severity',row_value.severity,'title',row_value.title,
    'content',row_value.content,'confidence',row_value.confidence,
    'rule_version',coalesce(row_value.rule_version,'unversioned'),
    'generated_by',coalesce(row_value.generated_by_user_id::text,row_value.generated_by),
    'generated_at',row_value.generated_at,'valid_from',row_value.valid_from,
    'valid_until',row_value.valid_until,'review_status',row_value.review_status,
    'reviewed_by',(SELECT review.reviewer_user_id::text FROM iot.advice_reviews AS review
      WHERE review.advice_id=row_value.advice_id),
    'reviewed_at',(SELECT review.reviewed_at FROM iot.advice_reviews AS review
      WHERE review.advice_id=row_value.advice_id),
    'review_comment',(SELECT review.comment FROM iot.advice_reviews AS review
      WHERE review.advice_id=row_value.advice_id),
    'evidence_set_hash',coalesce(row_value.evidence_set_hash,
      iot.compute_decision_evidence_set_hash(row_value.advice_id)),
    'evidence',coalesce((SELECT jsonb_agg(admin_rpc.phase4_advice_evidence_json(item)
      ORDER BY item.evidence_item_id) FROM iot.decision_evidence_items AS item
      WHERE item.advice_id=row_value.advice_id),'[]'::jsonb),
    'version',row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_snapshot_evidence_json(
  item iot.feeding_evidence_snapshots
) RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, admin_rpc AS $$
  SELECT CASE WHEN item.calibration_id IS NOT NULL THEN
    admin_rpc.phase4_calibration_evidence_json(
      item.calibration_id,item.calibration_id::text,'FEEDER_CALIBRATION'
    ) || jsonb_build_object(
      'batch_id',(SELECT plan.batch_id FROM iot.feeding_plans AS plan WHERE plan.plan_id=item.plan_id)
    )
  ELSE admin_rpc.phase4_observation_evidence_json(item.observation_event_id,item.observation_event_id::text,
    CASE item.evidence_type WHEN 'FISH_QUANTITY' THEN 'FISH_COUNT'
      WHEN 'FISH_WEIGHT' THEN 'FISH_WEIGHT' WHEN 'AGE' THEN 'FISH_AGE'
      ELSE item.evidence_type END) END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_feeding_plan_json(row_value iot.feeding_plans)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, admin_rpc, iot AS $$
  SELECT jsonb_build_object(
    'plan_id',row_value.plan_id,'station_id',batch.station_id,'batch_id',row_value.batch_id,
    'gateway_code',row_value.gateway_code,'node_id',row_value.node_id,
    'species',row_value.policy_species,'growth_stage',row_value.policy_growth_stage,
    'policy_version',row_value.policy_version,'policy_approved_by',row_value.policy_approved_by,
    'base_feed_rate',row_value.base_feed_rate,'surviving_count',row_value.surviving_count,
    'average_weight_kg',row_value.average_weight_kg,'average_age_days',row_value.average_age_days,
    'biomass_kg',row_value.biomass_kg,'base_daily_feed_kg',row_value.base_daily_feed_kg,
    'target_daily_feed_kg',row_value.target_daily_feed_kg,
    'already_committed_today_kg',row_value.already_committed_today_kg,
    'remaining_daily_feed_kg',row_value.remaining_daily_feed_kg,
    'remaining_windows',row_value.remaining_windows,
    'machine_and_batch_limit_kg',row_value.machine_and_batch_limit_kg,
    'target_kg',row_value.target_kg,'factors',row_value.factors,
    'evidence',coalesce((SELECT jsonb_agg(admin_rpc.phase4_snapshot_evidence_json(snapshot)
      ORDER BY snapshot.evidence_type,snapshot.snapshot_id)
      FROM iot.feeding_evidence_snapshots AS snapshot WHERE snapshot.plan_id=row_value.plan_id),'[]'::jsonb),
    'evidence_set_hash',row_value.phase4_evidence_set_hash,
    'created_by',row_value.created_by_user_id,'created_at',row_value.created_at,
    'valid_until',row_value.expires_at,'status',row_value.status,
    'submitted_by',row_value.submitted_by_user_id,'submitted_at',row_value.submitted_at,
    'reviewed_by',row_value.reviewed_by_user_id,'reviewed_at',row_value.reviewed_at,
    'review_comment',row_value.review_comment,'review_request_id',row_value.phase4_review_request_id,
    'review_request_consumed_at',row_value.phase4_review_request_consumed_at,
    'version',row_value.version
  ) FROM iot.production_batches AS batch WHERE batch.batch_id=row_value.batch_id
$$;

CREATE OR REPLACE FUNCTION admin_rpc.feeding_ledger_json(row_value iot.feeding_daily_ledgers)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object('ledger_id',row_value.ledger_id,'station_id',row_value.station_id,
    'batch_id',row_value.batch_id,'ledger_date',row_value.ledger_date,
    'daily_limit_kg',row_value.daily_limit_kg,'executed_kg',row_value.executed_kg,
    'reserved_kg',row_value.reserved_kg,'version',row_value.version)
$$;
CREATE OR REPLACE FUNCTION admin_rpc.feeding_reservation_json(row_value iot.feeding_reservations)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object('reservation_id',row_value.reservation_id,'plan_id',row_value.plan_id,
    'ledger_id',row_value.ledger_id,'reserved_kg',row_value.reserved_kg,'created_at',row_value.created_at)
$$;
CREATE OR REPLACE FUNCTION admin_rpc.feeding_command_draft_json(row_value iot.feeding_commands)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object('command_id',row_value.command_id,'plan_id',row_value.plan_id,
    'node_id',row_value.node_id,'duration_sec',row_value.duration_sec,'target_kg',row_value.target_kg,
    'calibration_id',row_value.calibration_id,'calibration_version',row_value.calibration_version,
    'evidence_set_hash',row_value.evidence_set_hash,'reservation_id',row_value.reservation_id,
    'created_at',row_value.created_at,'expires_at',row_value.expires_at,
    'database_status',row_value.status,'version',row_value.version)
$$;
CREATE OR REPLACE FUNCTION admin_rpc.feeding_safety_lock_json(row_value iot.feeder_safety_states)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object('lock_id',row_value.safety_state_id,'station_id',row_value.station_id,
    'batch_id',row_value.batch_id,'reason',row_value.reason,'created_by',row_value.locked_by,
    'created_at',row_value.locked_at,'status',CASE row_value.state WHEN 'LOCKED' THEN 'ACTIVE' ELSE 'RELEASED' END,
    'release_request_id',row_value.phase4_release_request_id,
    'release_request_hash',row_value.release_request_hash,
    'release_requested_by',row_value.release_requested_by,
    'release_requested_at',row_value.release_requested_at,
    'release_request_consumed_at',row_value.release_request_consumed_at,
    'released_by',row_value.released_by,'released_at',row_value.released_at,'version',row_value.version)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_select_checker(
  maker UUID, organization_value UUID, station_value UUID, permission_value TEXT
) RETURNS UUID LANGUAGE plpgsql STABLE SET search_path = pg_catalog, iam AS $$
DECLARE checker UUID;
BEGIN
  SELECT users.user_id INTO checker
  FROM iam.admin_users AS users
  JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
  JOIN iam.roles AS role ON role.role_id=binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
  WHERE users.user_id<>maker AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
    AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
        AND credential.revoked_at IS NULL)
    AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())
    AND role.status='ACTIVE' AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN','CONTROL_OPERATOR')
    AND permission.permission_code=permission_value
    AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
      EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
          AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))
      AND (NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
        OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
          WHERE scope.user_id=users.user_id AND scope.station_id=station_value
            AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))
    ))
  ORDER BY CASE role.role_code WHEN 'REVIEWER' THEN 0 WHEN 'CONTROL_OPERATOR' THEN 1 ELSE 2 END,
    users.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  RETURN checker;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_open_review_request(
  action_value TEXT, object_type_value TEXT, object_id_value TEXT,
  organization_value UUID, station_value UUID, base_version_value BIGINT,
  payload_value JSONB, evidence_hash_value CHAR(64), maker UUID, checker UUID,
  expires_value TIMESTAMPTZ
) RETURNS UUID LANGUAGE plpgsql SET search_path = pg_catalog, iam AS $$
DECLARE identifier UUID := gen_random_uuid();
DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64);
BEGIN
  payload_hash_value := encode(public.digest(payload_value::text,'sha256'),'hex');
  scope_hash_value := encode(public.digest(jsonb_build_object(
    'organization_id',organization_value,'station_id',station_value
  )::text,'sha256'),'hex');
  INSERT INTO iam.change_requests(
    request_id,action,object_type,object_id,organization_id,station_id,payload,payload_hash,
    base_version,scope_hash,evidence_hash,approval_policy,status,expires_at,created_by,
    intended_applier_id,created_at
  ) VALUES (identifier,action_value,object_type_value,object_id_value,organization_value,
    station_value,payload_value,payload_hash_value,base_version_value,scope_hash_value,
    evidence_hash_value,jsonb_build_object('required_approvals',1),'DRAFT',expires_value,
    maker,checker,now());
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=maker,submitted_at=now()
    WHERE request_id=identifier;
  RETURN identifier;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_approve_review_request(
  identifier UUID, checker UUID, occurred_at TIMESTAMPTZ, comment_value TEXT DEFAULT NULL
) RETURNS iam.change_requests LANGUAGE plpgsql SET search_path = pg_catalog, iam AS $$
DECLARE request_value iam.change_requests%ROWTYPE;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.status='APPLIED' OR EXISTS (SELECT 1 FROM iam.change_request_applications
    WHERE request_id=identifier) THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED';
  END IF;
  IF request_value.status<>'PENDING_REVIEW' THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT';
  END IF;
  IF request_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.created_by=checker THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN';
  END IF;
  IF request_value.intended_applier_id<>checker THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED';
  END IF;
  INSERT INTO iam.change_request_reviews(
    request_id,reviewer_id,sequence_no,decision,action,object_type,object_id,
    organization_id,station_id,base_version,payload_hash,scope_hash,evidence_hash,
    plan_hash,intended_applier_id,comment,reviewed_at
  ) VALUES (identifier,checker,1,'APPROVE',request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,request_value.plan_hash,request_value.intended_applier_id,
    comment_value,occurred_at);
  UPDATE iam.change_requests SET status='APPROVED' WHERE request_id=identifier
    RETURNING * INTO request_value;
  RETURN request_value;
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_mark_review_applied(
  identifier UUID, checker UUID, occurred_at TIMESTAMPTZ, result_hash_value CHAR(64),
  result_ref_value TEXT
) RETURNS iam.change_requests LANGUAGE plpgsql SET search_path = pg_catalog, iam AS $$
DECLARE request_value iam.change_requests%ROWTYPE;
BEGIN
  UPDATE iam.change_requests SET status='APPLIED',applied_by=checker,applied_at=occurred_at,
    application_result_hash=result_hash_value,apply_result_ref=result_ref_value
  WHERE request_id=identifier AND status='APPROVED' AND intended_applier_id=checker
  RETURNING * INTO request_value;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  RETURN request_value;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.require_current_gateway_authentication(
  target_gateway_id UUID, target_organization_id UUID, target_station_id UUID,
  target_node_id TEXT
) RETURNS UUID LANGUAGE plpgsql
SET search_path = pg_catalog, iot AS $$
DECLARE current_credential_id UUID;
BEGIN
  IF btrim(coalesce(target_node_id,''))='' THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_CURRENT_GATEWAY_CREDENTIAL_REQUIRED'; END IF;
  SELECT credential.credential_id INTO current_credential_id
  FROM iot.gateways AS gateway
  JOIN iot.stations AS station ON station.station_id=gateway.station_id
  JOIN iot.gateway_credentials AS credential ON credential.gateway_id=gateway.gateway_id
  WHERE gateway.gateway_id=target_gateway_id
    AND gateway.station_id=target_station_id
    AND station.organization_id=target_organization_id
    AND gateway.node_id=target_node_id
    AND gateway.auth_status='ACTIVE'
    AND credential.credential_purpose='GATEWAY_AUTHENTICATION'
    AND credential.credential_status='ACTIVE'
    AND credential.revoked_at IS NULL
    AND credential.valid_from<=transaction_timestamp()
    AND (credential.valid_until IS NULL OR transaction_timestamp()<credential.valid_until)
  ORDER BY credential.version_no DESC
  LIMIT 1
  FOR UPDATE OF gateway,credential;
  IF current_credential_id IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_CURRENT_GATEWAY_CREDENTIAL_REQUIRED'; END IF;
  RETURN current_credential_id;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.assert_phase4_plan_evidence(
  target_plan_id TEXT, checked_at TIMESTAMPTZ
) RETURNS VOID LANGUAGE plpgsql STABLE SET search_path = pg_catalog, iot AS $$
DECLARE class_count INTEGER; DECLARE water_count INTEGER; DECLARE feeder_count INTEGER;
BEGIN
  SELECT count(DISTINCT evidence_type),count(*) FILTER (WHERE evidence_type='WATER_QUALITY'),
    count(*) FILTER (WHERE evidence_type='CALIBRATION')
  INTO class_count,water_count,feeder_count FROM iot.feeding_evidence_snapshots
  WHERE plan_id=target_plan_id;
  IF class_count<>6 THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_SIX_EVIDENCE_CLASSES_REQUIRED'; END IF;
  IF feeder_count<>1 THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_CALIBRATION_SINGLE_REQUIRED'; END IF;
  IF (SELECT count(*) FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='FISH_QUANTITY'
      AND event.metric_code=42403)<>1
    OR (SELECT count(*) FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='FISH_WEIGHT'
      AND event.metric_code=42404)<>1
    OR (SELECT count(*) FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='AGE'
      AND event.metric_code=42402)<>1 THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_TYPED_EVIDENCE_INVALID';
  END IF;
  IF water_count<>4 OR (SELECT count(DISTINCT event.metric_code)
    FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='WATER_QUALITY'
      AND event.metric_code IN (41202,41206,41207,41208))<>4 THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_WATER_EVIDENCE_INCOMPLETE';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id
      AND event.source_type IN ('TEST_GENERATOR','AI_DERIVED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_PRODUCTION_SOURCE_REQUIRED';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND event.quality<>'GOOD') THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_QUALITY_NOT_GOOD';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type IN (
      'FISH_QUANTITY','FISH_WEIGHT','WATER_QUALITY') AND event.source_type<>'DEVICE') THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_DEVICE_BIOLOGY_REQUIRED';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='CLIMATE'
      AND event.metric_code NOT BETWEEN 41100 AND 41199) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_CLIMATE_EVIDENCE_INVALID';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND event.observed_at>checked_at+interval '60 seconds') THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_FUTURE';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND event.observed_at + CASE
      WHEN event.metric_code=41206 THEN interval '450 seconds'
      WHEN event.metric_code IN (41202,41207,41208) THEN interval '1350 seconds'
      WHEN event.metric_code IN (42402,42403,42404) THEN interval '24 hours'
      WHEN event.metric_code BETWEEN 41100 AND 41199 THEN interval '30 minutes'
      ELSE interval '1 hour' END <= checked_at) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_STALE';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND iot.observation_has_blocking_correction(event.event_id)) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_EFFECTIVE_BAD_CORRECTION';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    JOIN iot.ingest_messages AS message ON message.message_id=event.ingest_message_id
    WHERE snapshot.plan_id=target_plan_id AND event.source_type='DEVICE' AND NOT EXISTS (
      SELECT 1 FROM iot.sensors AS sensor
      JOIN iot.sensor_calibrations AS calibration ON calibration.sensor_id=sensor.sensor_id
      WHERE sensor.gateway_id=message.gateway_id AND sensor.metric_code=event.metric_code
        AND sensor.status='ACTIVE' AND calibration.source_type<>'LEGACY_IMPORT'
        AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
        AND calibration.quality_status='VERIFIED' AND calibration.revoked_at IS NULL
        AND calibration.valid_from<=event.observed_at AND calibration.due_at>checked_at)) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.sensor_calibrations AS calibration ON calibration.calibration_id=snapshot.calibration_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='CALIBRATION'
      AND calibration.source_type<>'LEGACY_IMPORT'
      AND calibration.calibration_purpose='FEEDER_DURATION_TO_KG'
      AND calibration.quality_status='VERIFIED' AND calibration.revoked_at IS NULL
      AND calibration.valid_from<=checked_at AND calibration.due_at>checked_at
      AND (calibration.parameters->>'kg_per_second')::double precision>0) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event ON event.event_id=snapshot.observation_event_id
    WHERE snapshot.plan_id=target_plan_id AND snapshot.evidence_type='WATER_QUALITY' AND (
      (event.metric_code=41206 AND event.value_text::double precision<5.0)
      OR (event.metric_code=41202 AND event.value_text::double precision NOT BETWEEN 6.5 AND 8.5)
      OR (event.metric_code=41207 AND event.value_text::double precision>0.5)
      OR (event.metric_code=41208 AND event.value_text::double precision>0.1))) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_DOMAIN_GATE_BLOCKED';
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.assert_phase4_advice_evidence(
  target_advice_id TEXT, checked_at TIMESTAMPTZ
) RETURNS VOID LANGUAGE plpgsql STABLE SET search_path = pg_catalog, iot AS $$
DECLARE advice_value iot.decision_advice%ROWTYPE;
BEGIN
  SELECT * INTO advice_value FROM iot.decision_advice WHERE advice_id=target_advice_id;
  IF advice_value.valid_until IS NULL OR advice_value.valid_until<=checked_at THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_VALID_UNTIL_REQUIRED';
  END IF;
  IF NOT iot.advice_has_required_evidence(target_advice_id,advice_value.advice_type) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_REQUIRED_EVIDENCE_MISSING';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    WHERE item.advice_id=target_advice_id AND (item.source_type NOT IN ('DEVICE','MANUAL','LAB')
      OR item.quality<>'GOOD')) THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_QUALITY_NOT_GOOD'; END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    JOIN iot.observation_events AS event ON event.event_id=item.observation_event_id
    WHERE item.advice_id=target_advice_id AND event.observed_at>checked_at+interval '60 seconds') THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_FUTURE';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    JOIN iot.observation_events AS event ON event.event_id=item.observation_event_id
    WHERE item.advice_id=target_advice_id AND event.observed_at + CASE
      WHEN event.metric_code=41206 THEN interval '450 seconds'
      WHEN event.metric_code IN (41202,41207,41208) THEN interval '1350 seconds'
      ELSE interval '1 hour' END <= checked_at) THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_STALE'; END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    JOIN iot.observation_events AS event ON event.event_id=item.observation_event_id
    WHERE item.advice_id=target_advice_id AND iot.observation_has_blocking_correction(event.event_id)) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_EFFECTIVE_BAD_CORRECTION';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    JOIN iot.observation_events AS event ON event.event_id=item.observation_event_id
    JOIN iot.ingest_messages AS message ON message.message_id=event.ingest_message_id
    WHERE item.advice_id=target_advice_id AND event.source_type='DEVICE' AND NOT EXISTS (
      SELECT 1 FROM iot.sensors AS sensor
      JOIN iot.sensor_calibrations AS calibration ON calibration.sensor_id=sensor.sensor_id
      WHERE sensor.gateway_id=message.gateway_id AND sensor.metric_code=event.metric_code
        AND calibration.source_type<>'LEGACY_IMPORT'
        AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
        AND calibration.quality_status='VERIFIED' AND calibration.revoked_at IS NULL
        AND calibration.valid_from<=event.observed_at AND calibration.due_at>checked_at)) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    JOIN iot.inspection_records AS inspection ON inspection.inspection_id=item.inspection_id
    WHERE item.advice_id=target_advice_id AND (inspection.result_status NOT IN ('PASS','FAIL','INCONCLUSIVE')
      OR coalesce(inspection.reported_at,inspection.sampled_at)>checked_at+interval '60 seconds'
      OR coalesce(inspection.reported_at,inspection.sampled_at)+interval '7 days'<=checked_at)) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_STALE';
  END IF;
  IF EXISTS (SELECT 1 FROM iot.decision_evidence_items AS item
    JOIN iot.sensor_calibrations AS calibration ON calibration.calibration_id=item.calibration_id
    WHERE item.advice_id=target_advice_id AND (calibration.source_type='LEGACY_IMPORT'
      OR calibration.quality_status<>'VERIFIED' OR calibration.revoked_at IS NOT NULL
      OR calibration.valid_from>checked_at OR calibration.due_at IS NULL
      OR calibration.due_at<=checked_at)) THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID';
  END IF;
END
$$;

-- Scoped keyset pages rely on FORCE RLS for filtering.  Every SQL query is
-- capped at min(requested, 200) + 1; the extra row is only a has-more signal.
CREATE OR REPLACE FUNCTION admin_rpc.page_phase4_advices(
  after_key TEXT, requested_limit INTEGER, review_status_value TEXT
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE bounded_limit INTEGER:=least(greatest(coalesce(requested_limit,50),1),200)+1;
BEGIN
  PERFORM iam.require_capability('advice.read');
  RETURN coalesce((SELECT jsonb_agg(page.payload ORDER BY page.sort_key) FROM (
    SELECT advice.advice_id AS sort_key,admin_rpc.phase4_advice_json(advice) AS payload
    FROM iot.decision_advice AS advice WHERE advice.advice_id>coalesce(after_key,'')
      AND (review_status_value IS NULL OR advice.review_status=review_status_value)
      AND EXISTS (SELECT 1 FROM iot.decision_evidence_items
        WHERE advice_id=advice.advice_id)
    ORDER BY advice.advice_id LIMIT bounded_limit
  ) AS page),'[]'::jsonb);
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.get_phase4_advice(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.decision_advice%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('advice.read');
  SELECT * INTO item FROM iot.decision_advice WHERE advice_id=identifier
    AND EXISTS (SELECT 1 FROM iot.decision_evidence_items WHERE advice_id=identifier);
  RETURN CASE WHEN item.advice_id IS NULL THEN NULL ELSE admin_rpc.phase4_advice_json(item) END;
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.page_feeding_plans(
  after_key TEXT, requested_limit INTEGER, status_value TEXT
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE bounded_limit INTEGER:=least(greatest(coalesce(requested_limit,50),1),200)+1;
BEGIN
  PERFORM iam.require_capability('feeding.read');
  RETURN coalesce((SELECT jsonb_agg(page.payload ORDER BY page.sort_key) FROM (
    SELECT plan.plan_id AS sort_key,admin_rpc.phase4_feeding_plan_json(plan) AS payload
    FROM iot.feeding_plans AS plan WHERE plan.plan_id>coalesce(after_key,'')
      AND plan.phase4_evidence_set_hash IS NOT NULL
      AND (status_value IS NULL OR plan.status=status_value)
    ORDER BY plan.plan_id LIMIT bounded_limit
  ) AS page),'[]'::jsonb);
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.get_feeding_plan(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.feeding_plans%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('feeding.read');
  SELECT * INTO item FROM iot.feeding_plans WHERE plan_id=identifier
    AND phase4_evidence_set_hash IS NOT NULL;
  RETURN CASE WHEN item.plan_id IS NULL THEN NULL ELSE admin_rpc.phase4_feeding_plan_json(item) END;
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.page_feeding_ledgers(
  after_key TEXT, requested_limit INTEGER
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE bounded_limit INTEGER:=least(greatest(coalesce(requested_limit,50),1),200)+1;
BEGIN
  PERFORM iam.require_capability('feeding.read');
  RETURN coalesce((SELECT jsonb_agg(page.payload ORDER BY page.sort_key) FROM (
    SELECT ledger.ledger_date::text||':'||ledger.ledger_id::text AS sort_key,
      admin_rpc.feeding_ledger_json(ledger) AS payload
    FROM iot.feeding_daily_ledgers AS ledger
    WHERE ledger.ledger_date::text||':'||ledger.ledger_id::text>coalesce(after_key,'')
    ORDER BY ledger.ledger_date,ledger.ledger_id LIMIT bounded_limit
  ) AS page),'[]'::jsonb);
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.page_feeding_commands(
  after_key TEXT, requested_limit INTEGER
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE bounded_limit INTEGER:=least(greatest(coalesce(requested_limit,50),1),200)+1;
BEGIN
  PERFORM iam.require_capability('feeding.read');
  RETURN coalesce((SELECT jsonb_agg(page.payload ORDER BY page.sort_key) FROM (
    SELECT command.command_id AS sort_key,
      admin_rpc.feeding_command_draft_json(command) AS payload
    FROM iot.feeding_commands AS command WHERE command.command_id>coalesce(after_key,'')
      AND command.evidence_set_hash IS NOT NULL AND command.status='PENDING'
    ORDER BY command.command_id LIMIT bounded_limit
  ) AS page),'[]'::jsonb);
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.page_feeding_safety_locks(
  after_key TEXT, requested_limit INTEGER
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE bounded_limit INTEGER:=least(greatest(coalesce(requested_limit,50),1),200)+1;
BEGIN
  PERFORM iam.require_capability('feeding.read');
  RETURN coalesce((SELECT jsonb_agg(page.payload ORDER BY page.sort_key) FROM (
    SELECT safety.safety_state_id::text AS sort_key,
      admin_rpc.feeding_safety_lock_json(safety) AS payload
    FROM iot.feeder_safety_states AS safety
    WHERE safety.safety_state_id::text>coalesce(after_key,'')
    ORDER BY safety.safety_state_id::text LIMIT bounded_limit
  ) AS page),'[]'::jsonb);
END
$$;
CREATE OR REPLACE FUNCTION admin_rpc.get_feeding_safety_lock(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.feeder_safety_states%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('feeding.read');
  IF identifier !~ '^[0-9a-fA-F-]{36}$' THEN RETURN NULL; END IF;
  SELECT * INTO item FROM iot.feeder_safety_states WHERE safety_state_id=identifier::uuid;
  RETURN CASE WHEN item.safety_state_id IS NULL THEN NULL ELSE admin_rpc.feeding_safety_lock_json(item) END;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.review_phase4_advice(
  identifier TEXT, expected_version BIGINT, decision_value TEXT, reviewer_value UUID,
  supplied_evidence_hash CHAR(64), comment_value TEXT, occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE advice_value iot.decision_advice%ROWTYPE;
DECLARE station_value iot.stations%ROWTYPE; DECLARE generated_request_id UUID;
DECLARE actual_hash CHAR(64); DECLARE payload_value JSONB; DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE result_hash_value CHAR(64);
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('advice.review');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),
    (command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO advice_value FROM iot.decision_advice WHERE advice_id=identifier FOR UPDATE;
  IF advice_value.advice_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF advice_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF advice_value.review_status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:ADVICE_STATE_CONFLICT'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN RAISE EXCEPTION 'HUAI_REASON:ADVICE_DECISION_INVALID'; END IF;
  IF advice_value.generated_by_user_id IS NULL OR advice_value.generated_by_user_id=actor THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_SELF_REVIEW_FORBIDDEN';
  END IF;
  IF occurred_at<advice_value.generated_at THEN RAISE EXCEPTION 'HUAI_REASON:ADVICE_REVIEW_TIME_INVALID'; END IF;
  IF advice_value.valid_until IS NOT NULL AND advice_value.valid_until<=occurred_at THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_EXPIRED';
  END IF;
  actual_hash:=iot.compute_decision_evidence_set_hash(identifier);
  IF supplied_evidence_hash<>actual_hash THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SET_HASH_MISMATCH'; END IF;
  IF decision_value='APPROVED' THEN PERFORM admin_rpc.assert_phase4_advice_evidence(identifier,occurred_at); END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id=advice_value.station_id;
  before_value:=admin_rpc.phase4_advice_json(advice_value);
  payload_value:=jsonb_build_object('advice_id',identifier,'decision',decision_value,
    'comment',comment_value,'reviewer_user_id',actor);
  payload_hash_value:=iot.compute_advice_review_payload_hash(identifier,decision_value,comment_value,actor);
  scope_hash_value:=iot.compute_advice_review_scope_hash(station_value.organization_id,advice_value.station_id);
  result_hash_value:=iot.compute_advice_review_result_hash(identifier,decision_value,actual_hash,actor);
  generated_request_id:=gen_random_uuid();
  INSERT INTO iam.change_requests(request_id,action,object_type,object_id,organization_id,station_id,
    payload,payload_hash,base_version,scope_hash,evidence_hash,approval_policy,status,expires_at,
    created_by,intended_applier_id,created_at)
  VALUES(generated_request_id,'advice:review','decision_advice',identifier,station_value.organization_id,
    advice_value.station_id,payload_value,payload_hash_value,expected_version,scope_hash_value,
    actual_hash,jsonb_build_object('required_approvals',1),'DRAFT',
    least(advice_value.valid_until,occurred_at+interval '1 hour'),advice_value.generated_by_user_id,
    actor,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=advice_value.generated_by_user_id,
    submitted_at=occurred_at WHERE iam.change_requests.request_id=generated_request_id;
  PERFORM admin_rpc.phase4_approve_review_request(generated_request_id,actor,occurred_at,comment_value);
  INSERT INTO iot.advice_reviews(advice_id,reviewer,decision,comment,reviewed_at,
    reviewer_user_id,change_request_id)
  VALUES(identifier,actor::text,decision_value,comment_value,occurred_at,actor,generated_request_id);
  PERFORM admin_rpc.phase4_mark_review_applied(generated_request_id,actor,occurred_at,result_hash_value,identifier);
  UPDATE iot.decision_advice SET review_status=decision_value,evidence_set_hash=actual_hash
    WHERE advice_id=identifier RETURNING * INTO advice_value;
  result:=admin_rpc.phase4_advice_json(advice_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'decision_advice',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.expire_phase4_advice(
  identifier TEXT, expected_version BIGINT, actor_value UUID, occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE advice_value iot.decision_advice%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('advice.review');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO advice_value FROM iot.decision_advice WHERE advice_id=identifier FOR UPDATE;
  IF advice_value.advice_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF advice_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF advice_value.review_status NOT IN ('PENDING_REVIEW','APPROVED') THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_STATE_CONFLICT'; END IF;
  IF advice_value.valid_until IS NULL OR advice_value.valid_until>occurred_at THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_NOT_EXPIRED'; END IF;
  before_value:=admin_rpc.phase4_advice_json(advice_value);
  UPDATE iot.decision_advice SET review_status='EXPIRED' WHERE advice_id=identifier
    RETURNING * INTO advice_value;
  result:=admin_rpc.phase4_advice_json(advice_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'decision_advice',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_feeding_plan(
  station_identifier TEXT, batch_identifier TEXT, gateway_identifier TEXT,
  species_value TEXT, growth_stage_value TEXT, policy_version_value TEXT,
  remaining_windows_value INTEGER, machine_limit_value DOUBLE PRECISION,
  evidence_identifiers TEXT[], valid_until_value TIMESTAMPTZ, actor_value UUID,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE station_value iot.stations%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE gateway_value iot.gateways%ROWTYPE;
DECLARE policy_value iot.feeding_policy_registry%ROWTYPE; DECLARE event_value iot.observation_events%ROWTYPE;
DECLARE calibration_value iot.sensor_calibrations%ROWTYPE; DECLARE evidence_identifier TEXT;
DECLARE evidence_type_value TEXT; DECLARE plan_value iot.feeding_plans%ROWTYPE;
DECLARE plan_identifier TEXT:='feed-plan-'||replace(gen_random_uuid()::text,'-','');
DECLARE evidence_hash_value CHAR(64); DECLARE count_value NUMERIC; DECLARE weight_value NUMERIC;
DECLARE age_value NUMERIC; DECLARE committed_value NUMERIC:=0; DECLARE biomass_value NUMERIC;
DECLARE base_daily_value NUMERIC; DECLARE remaining_daily_value NUMERIC; DECLARE target_value NUMERIC;
DECLARE feeder_rate NUMERIC; DECLARE feeder_version TEXT;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('feeding.plan.create');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF evidence_identifiers IS NULL OR cardinality(evidence_identifiers)<6
    OR EXISTS (SELECT 1 FROM unnest(evidence_identifiers) AS supplied(value)
      GROUP BY value HAVING count(*)>1) THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_ID_SET_INVALID'; END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id::text=station_identifier
    OR station_code=station_identifier ORDER BY (station_id::text=station_identifier) DESC LIMIT 1;
  SELECT * INTO batch_value FROM iot.production_batches WHERE batch_id::text=batch_identifier
    OR batch_code=batch_identifier ORDER BY (batch_id::text=batch_identifier) DESC LIMIT 1;
  SELECT * INTO gateway_value FROM iot.gateways WHERE gateway_code=gateway_identifier
    OR gateway_id::text=gateway_identifier ORDER BY (gateway_code=gateway_identifier) DESC
    LIMIT 1 FOR UPDATE;
  IF station_value.station_id IS NULL OR batch_value.batch_id IS NULL
    OR batch_value.station_id<>station_value.station_id THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF station_value.status<>'ACTIVE' OR batch_value.status<>'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_ACTIVE_SCOPE_REQUIRED'; END IF;
  IF station_value.source_type IN ('TEST_GENERATOR','AI_DERIVED') THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_TEST_SOURCE_FORBIDDEN'; END IF;
  IF gateway_value.gateway_id IS NULL OR gateway_value.station_id<>station_value.station_id
    OR gateway_value.auth_status<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_ACTIVE_GATEWAY_REQUIRED'; END IF;
  PERFORM admin_rpc.require_current_gateway_authentication(
    gateway_value.gateway_id,station_value.organization_id,station_value.station_id,
    gateway_value.node_id);
  SELECT * INTO policy_value FROM iot.feeding_policy_registry WHERE species=species_value
    AND growth_stage=growth_stage_value AND policy_version=policy_version_value
    AND status='ACTIVE' AND valid_from<=now()
    AND (valid_until IS NULL OR valid_until>valid_until_value) LIMIT 1;
  IF policy_value.policy_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_POLICY_NOT_FOUND'; END IF;
  IF remaining_windows_value<=0 OR machine_limit_value<=0 OR valid_until_value<=now() THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_DOMAIN_GATE_BLOCKED'; END IF;
  PERFORM iot.lock_feeding_scope(station_value.station_id,batch_value.batch_id);
  evidence_hash_value:=encode(public.digest(array_to_string(ARRAY(
    SELECT value FROM unnest(evidence_identifiers) AS supplied(value) ORDER BY value),'|'),'sha256'),'hex');
  -- First pass resolves only immutable PostgreSQL source rows and calculation inputs.
  FOREACH evidence_identifier IN ARRAY evidence_identifiers LOOP
    event_value:=NULL; calibration_value:=NULL;
    IF evidence_identifier ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
      SELECT * INTO event_value FROM iot.observation_events WHERE event_id=evidence_identifier::uuid;
      IF event_value.event_id IS NULL THEN
        SELECT * INTO calibration_value FROM iot.sensor_calibrations
          WHERE calibration_id=evidence_identifier::uuid;
      END IF;
    END IF;
    IF event_value.event_id IS NOT NULL THEN
      IF event_value.station_id<>station_value.station_id OR event_value.batch_id IS DISTINCT FROM batch_value.batch_id
        OR event_value.value_text !~ '^[-+]?[0-9]+([.][0-9]+)?$' THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SCOPE_MISMATCH'; END IF;
      IF event_value.source_type IN ('TEST_GENERATOR','AI_DERIVED') THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_PRODUCTION_SOURCE_REQUIRED'; END IF;
      IF event_value.quality<>'GOOD' THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_QUALITY_NOT_GOOD'; END IF;
      IF event_value.observed_at>now()+interval '60 seconds' THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_FUTURE'; END IF;
      IF (event_value.observed_at+CASE
        WHEN event_value.metric_code=41206 THEN interval '450 seconds'
        WHEN event_value.metric_code IN (41202,41207,41208) THEN interval '1350 seconds'
        WHEN event_value.metric_code IN (42402,42403,42404) THEN interval '24 hours'
        WHEN event_value.metric_code BETWEEN 41100 AND 41199 THEN interval '30 minutes'
        ELSE interval '1 hour' END)<=now() THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_STALE'; END IF;
      IF iot.observation_has_blocking_correction(event_value.event_id) THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_EFFECTIVE_BAD_CORRECTION'; END IF;
      IF event_value.source_type='DEVICE' AND NOT EXISTS (
        SELECT 1 FROM iot.ingest_messages AS message JOIN iot.sensors AS sensor
          ON sensor.gateway_id=message.gateway_id AND sensor.metric_code=event_value.metric_code
        JOIN iot.sensor_calibrations AS calibration ON calibration.sensor_id=sensor.sensor_id
        WHERE message.message_id=event_value.ingest_message_id AND sensor.status='ACTIVE'
          AND calibration.source_type<>'LEGACY_IMPORT'
          AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
          AND calibration.quality_status='VERIFIED' AND calibration.revoked_at IS NULL
          AND calibration.valid_from<=event_value.observed_at AND calibration.due_at>now()) THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID'; END IF;
      evidence_type_value:=CASE event_value.metric_code
        WHEN 42403 THEN 'FISH_QUANTITY' WHEN 42404 THEN 'FISH_WEIGHT' WHEN 42402 THEN 'AGE'
        WHEN 41202 THEN 'WATER_QUALITY' WHEN 41206 THEN 'WATER_QUALITY'
        WHEN 41207 THEN 'WATER_QUALITY' WHEN 41208 THEN 'WATER_QUALITY'
        ELSE CASE WHEN event_value.metric_code BETWEEN 41100 AND 41199 THEN 'CLIMATE' END END;
      IF evidence_type_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_EVIDENCE_CLASS_INVALID'; END IF;
      IF event_value.metric_code=42403 THEN count_value:=event_value.value_text::numeric;
      ELSIF event_value.metric_code=42404 THEN weight_value:=event_value.value_text::numeric;
      ELSIF event_value.metric_code=42402 THEN age_value:=event_value.value_text::numeric; END IF;
    ELSIF calibration_value.calibration_id IS NOT NULL THEN
      IF calibration_value.calibration_purpose<>'FEEDER_DURATION_TO_KG'
        OR calibration_value.parameters->>'kg_per_second' IS NULL
        OR calibration_value.parameters->>'kg_per_second' !~ '^[-+]?[0-9]+([.][0-9]+)?$' THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID'; END IF;
      IF calibration_value.source_type='LEGACY_IMPORT'
        OR calibration_value.quality_status<>'VERIFIED' OR calibration_value.revoked_at IS NOT NULL
        OR calibration_value.valid_from>now() OR calibration_value.due_at IS NULL
        OR calibration_value.due_at<=now() THEN
        RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_CALIBRATION_INVALID'; END IF;
      feeder_rate:=(calibration_value.parameters->>'kg_per_second')::numeric;
      feeder_version:=calibration_value.version_label;
    ELSE RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_REFERENCE_NOT_FOUND'; END IF;
  END LOOP;
  IF count_value<=0 OR weight_value<=0 OR age_value<=0 THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_EVIDENCE_VALUE_INVALID'; END IF;
  SELECT coalesce(executed_kg+reserved_kg,0) INTO committed_value FROM iot.feeding_daily_ledgers
    WHERE station_id=station_value.station_id AND batch_id=batch_value.batch_id
      AND ledger_date=(now() AT TIME ZONE 'UTC')::date FOR UPDATE;
  committed_value:=coalesce(committed_value,0); biomass_value:=count_value*weight_value;
  base_daily_value:=biomass_value*policy_value.base_feed_rate;
  remaining_daily_value:=base_daily_value-committed_value;
  IF remaining_daily_value<=0 THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_DOMAIN_GATE_BLOCKED'; END IF;
  target_value:=least(remaining_daily_value/remaining_windows_value,machine_limit_value);
  IF target_value<=0 OR feeder_rate IS NULL OR feeder_rate<=0 OR target_value>3600*feeder_rate THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_DOMAIN_GATE_BLOCKED'; END IF;
  INSERT INTO iot.feeding_plans(plan_id,batch_id,submitted_by,target_kg,planned_windows,factors,
    calibration_version,status,expires_at,gateway_id,gateway_code,node_id,policy_species,policy_growth_stage,
    policy_version,policy_approved_by,base_feed_rate,surviving_count,average_weight_kg,
    average_age_days,biomass_kg,base_daily_feed_kg,target_daily_feed_kg,
    already_committed_today_kg,remaining_daily_feed_kg,remaining_windows,
    machine_and_batch_limit_kg,phase4_evidence_set_hash,created_by_user_id,created_at,updated_at)
  VALUES(plan_identifier,batch_value.batch_id,actor::text,target_value,jsonb_build_object(
    'remaining_windows',remaining_windows_value),jsonb_build_object(
    'water_temperature',1,'dissolved_oxygen',1,'water_quality',1,'climate',1,'feeding_activity',1),
    feeder_version,'DRAFT',valid_until_value,gateway_value.gateway_id,gateway_value.gateway_code,gateway_value.node_id,
    species_value,growth_stage_value,policy_version_value,policy_value.approved_by,
    policy_value.base_feed_rate,count_value,weight_value,age_value,biomass_value,base_daily_value,
    base_daily_value,committed_value,remaining_daily_value,remaining_windows_value,machine_limit_value,
    evidence_hash_value,actor,now(),now()) RETURNING * INTO plan_value;
  -- Second pass persists DB-generated immutable snapshots; no client snapshot is accepted.
  FOREACH evidence_identifier IN ARRAY evidence_identifiers LOOP
    event_value:=NULL; calibration_value:=NULL;
    IF evidence_identifier ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
      SELECT * INTO event_value FROM iot.observation_events WHERE event_id=evidence_identifier::uuid;
      IF event_value.event_id IS NULL THEN SELECT * INTO calibration_value
        FROM iot.sensor_calibrations WHERE calibration_id=evidence_identifier::uuid; END IF;
    END IF;
    IF event_value.event_id IS NOT NULL THEN
      evidence_type_value:=CASE event_value.metric_code
        WHEN 42403 THEN 'FISH_QUANTITY' WHEN 42404 THEN 'FISH_WEIGHT' WHEN 42402 THEN 'AGE'
        WHEN 41202 THEN 'WATER_QUALITY' WHEN 41206 THEN 'WATER_QUALITY'
        WHEN 41207 THEN 'WATER_QUALITY' WHEN 41208 THEN 'WATER_QUALITY'
        ELSE 'CLIMATE' END;
      INSERT INTO iot.feeding_evidence_snapshots(plan_id,evidence_type,observation_event_id,
        value_numeric,unit,source_type,quality,observed_at,snapshot_hash)
      SELECT plan_identifier,evidence_type_value,event_value.event_id,event_value.value_text::numeric,
        definition.unit,event_value.source_type,event_value.quality,event_value.observed_at,repeat('0',64)
      FROM iot.metric_definitions AS definition WHERE definition.code=event_value.metric_code;
    ELSE
      INSERT INTO iot.feeding_evidence_snapshots(plan_id,evidence_type,calibration_id,value_numeric,
        unit,source_type,quality,observed_at,snapshot_hash)
      VALUES(plan_identifier,'CALIBRATION',calibration_value.calibration_id,
        (calibration_value.parameters->>'kg_per_second')::numeric,'kg/s',
        CASE calibration_value.source_type WHEN 'LAB' THEN 'LAB' ELSE 'MANUAL' END,'GOOD',
        calibration_value.calibrated_at,repeat('0',64));
    END IF;
  END LOOP;
  PERFORM admin_rpc.assert_phase4_plan_evidence(plan_identifier,now());
  result:=admin_rpc.phase4_feeding_plan_json(plan_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeding_plan',plan_identifier,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.submit_feeding_plan(
  identifier TEXT, expected_version BIGINT, actor_value UUID,
  supplied_evidence_hash CHAR(64), occurred_at TIMESTAMPTZ, command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE plan_value iot.feeding_plans%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE station_value iot.stations%ROWTYPE;
DECLARE checker UUID; DECLARE generated_request_id UUID; DECLARE payload_value JSONB;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('feeding.plan.submit');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO plan_value FROM iot.feeding_plans WHERE plan_id=identifier FOR UPDATE;
  IF plan_value.plan_id IS NULL OR plan_value.phase4_evidence_set_hash IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF plan_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF plan_value.created_by_user_id<>actor THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_MAKER_REQUIRED'; END IF;
  IF plan_value.status<>'DRAFT' THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_STATE_CONFLICT'; END IF;
  IF plan_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_EXPIRED'; END IF;
  IF plan_value.phase4_evidence_set_hash<>supplied_evidence_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SET_HASH_MISMATCH'; END IF;
  PERFORM admin_rpc.assert_phase4_plan_evidence(identifier,occurred_at);
  SELECT * INTO batch_value FROM iot.production_batches WHERE batch_id=plan_value.batch_id;
  SELECT * INTO station_value FROM iot.stations WHERE station_id=batch_value.station_id;
  checker:=admin_rpc.phase4_select_checker(actor,station_value.organization_id,
    station_value.station_id,'feeding:review');
  payload_value:=jsonb_build_object('plan_id',identifier,'target_status','APPROVED',
    'evidence_set_hash',plan_value.phase4_evidence_set_hash,'base_version',plan_value.version);
  generated_request_id:=admin_rpc.phase4_open_review_request('feeding:review','feeding_plan',identifier,
    station_value.organization_id,station_value.station_id,plan_value.version,payload_value,
    plan_value.phase4_evidence_set_hash,actor,checker,least(plan_value.expires_at,occurred_at+interval '1 hour'));
  before_value:=admin_rpc.phase4_feeding_plan_json(plan_value);
  UPDATE iot.feeding_plans SET status='PENDING_REVIEW',submitted_by_user_id=actor,
    submitted_at=occurred_at,phase4_review_request_id=generated_request_id WHERE plan_id=identifier
    RETURNING * INTO plan_value;
  result:=admin_rpc.phase4_feeding_plan_json(plan_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeding_plan',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.review_feeding_plan(
  identifier TEXT, expected_version BIGINT, review_identifier TEXT, decision_value TEXT,
  reviewer_value UUID, supplied_evidence_hash CHAR(64), comment_value TEXT,
  occurred_at TIMESTAMPTZ, command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE plan_value iot.feeding_plans%ROWTYPE;
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE calibration_value iot.sensor_calibrations%ROWTYPE;
DECLARE target_request_id UUID; DECLARE legacy_hash CHAR(64); DECLARE result_hash_value CHAR(64);
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('feeding.plan.review');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO plan_value FROM iot.feeding_plans WHERE plan_id=identifier FOR UPDATE;
  IF plan_value.plan_id IS NULL OR plan_value.phase4_evidence_set_hash IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF plan_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF review_identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    OR plan_value.phase4_review_request_id::text<>review_identifier THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_SCOPE_MISMATCH'; END IF;
  target_request_id:=review_identifier::uuid;
  IF EXISTS (SELECT 1 FROM iam.change_request_applications AS application
      WHERE application.request_id=target_request_id)
    OR plan_value.phase4_review_request_consumed_at IS NOT NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_ALREADY_CONSUMED'; END IF;
  IF plan_value.status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_STATE_CONFLICT'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_DECISION_INVALID'; END IF;
  IF actor=plan_value.created_by_user_id OR actor=plan_value.submitted_by_user_id THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SELF_REVIEW_FORBIDDEN'; END IF;
  IF plan_value.phase4_evidence_set_hash<>supplied_evidence_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SET_HASH_MISMATCH'; END IF;
  SELECT * INTO request_value FROM admin_rpc.phase4_approve_review_request(
    target_request_id,actor,occurred_at,comment_value);
  IF request_value.action<>'feeding:review' OR request_value.object_type<>'feeding_plan'
    OR request_value.object_id<>identifier OR request_value.base_version<>expected_version-1
    OR request_value.evidence_hash<>supplied_evidence_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_SCOPE_MISMATCH'; END IF;
  IF decision_value='APPROVED' THEN
    IF plan_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_EXPIRED'; END IF;
    PERFORM admin_rpc.assert_phase4_plan_evidence(identifier,occurred_at);
    IF NOT EXISTS (SELECT 1 FROM iot.production_batches AS batch JOIN iot.stations AS station
      ON station.station_id=batch.station_id WHERE batch.batch_id=plan_value.batch_id
      AND batch.status='ACTIVE' AND station.status='ACTIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:FEEDING_ACTIVE_SCOPE_REQUIRED'; END IF;
  END IF;
  SELECT calibration.* INTO calibration_value FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.sensor_calibrations AS calibration ON calibration.calibration_id=snapshot.calibration_id
    WHERE snapshot.plan_id=identifier AND snapshot.evidence_type='CALIBRATION';
  legacy_hash:=iot.compute_feeding_evidence_set_hash(identifier);
  result_hash_value:=encode(public.digest(jsonb_build_object('request_id',target_request_id,
    'plan_id',identifier,'review_status',decision_value,'evidence_set_hash',supplied_evidence_hash,
    'reviewer_user_id',actor)::text,'sha256'),'hex');
  PERFORM admin_rpc.phase4_mark_review_applied(target_request_id,actor,occurred_at,result_hash_value,identifier);
  before_value:=admin_rpc.phase4_feeding_plan_json(plan_value);
  UPDATE iot.feeding_plans SET status=decision_value,approved_by=actor::text,
    approved_at=occurred_at,
    review_change_request_id=target_request_id,evidence_set_hash=legacy_hash,
    reviewed_by_user_id=actor,reviewed_at=occurred_at,review_comment=comment_value,
    phase4_review_request_consumed_at=occurred_at
  WHERE plan_id=identifier RETURNING * INTO plan_value;
  PERFORM iam.consume_applied_change_request(target_request_id,request_value.action,
    request_value.object_type,request_value.object_id,request_value.organization_id,
    request_value.station_id,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  result:=admin_rpc.phase4_feeding_plan_json(plan_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeding_plan',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.prepare_feeding_command(
  identifier TEXT, expected_version BIGINT, actor_value UUID,
  supplied_evidence_hash CHAR(64), occurred_at TIMESTAMPTZ, command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE plan_value iot.feeding_plans%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE station_value iot.stations%ROWTYPE;
DECLARE gateway_value iot.gateways%ROWTYPE; DECLARE calibration_value iot.sensor_calibrations%ROWTYPE;
DECLARE ledger_value iot.feeding_daily_ledgers%ROWTYPE; DECLARE reservation_value iot.feeding_reservations%ROWTYPE;
DECLARE draft_value iot.feeding_commands%ROWTYPE; DECLARE duration_value DOUBLE PRECISION;
DECLARE command_identifier TEXT:='feed-cmd-'||replace(gen_random_uuid()::text,'-','');
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('feeding.command.prepare');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO plan_value FROM iot.feeding_plans WHERE plan_id=identifier FOR UPDATE;
  IF plan_value.plan_id IS NULL OR plan_value.phase4_evidence_set_hash IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF plan_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF plan_value.status<>'APPROVED' THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_NOT_APPROVED'; END IF;
  IF plan_value.phase4_review_request_consumed_at IS NULL OR NOT EXISTS (
    SELECT 1 FROM iam.change_request_applications WHERE request_id=plan_value.phase4_review_request_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_NOT_CONSUMED'; END IF;
  IF plan_value.phase4_evidence_set_hash<>supplied_evidence_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SET_HASH_MISMATCH'; END IF;
  IF plan_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_EXPIRED'; END IF;
  IF EXISTS (SELECT 1 FROM iot.feeding_commands WHERE plan_id=identifier) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_COMMAND_ALREADY_PREPARED'; END IF;
  SELECT * INTO batch_value FROM iot.production_batches WHERE batch_id=plan_value.batch_id FOR UPDATE;
  SELECT * INTO station_value FROM iot.stations WHERE station_id=batch_value.station_id FOR UPDATE;
  SELECT * INTO gateway_value FROM iot.gateways WHERE gateway_id=plan_value.gateway_id FOR UPDATE;
  IF station_value.status<>'ACTIVE' OR batch_value.status<>'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_ACTIVE_SCOPE_REQUIRED'; END IF;
  IF gateway_value.gateway_id IS NULL OR gateway_value.station_id<>station_value.station_id
    OR gateway_value.auth_status<>'ACTIVE' OR gateway_value.node_id<>plan_value.node_id
    OR gateway_value.gateway_code<>plan_value.gateway_code THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_ACTIVE_GATEWAY_REQUIRED'; END IF;
  PERFORM admin_rpc.require_current_gateway_authentication(
    gateway_value.gateway_id,station_value.organization_id,station_value.station_id,
    plan_value.node_id);
  PERFORM iot.lock_feeding_scope(station_value.station_id,batch_value.batch_id);
  PERFORM 1 FROM iot.feeder_safety_states WHERE station_id=station_value.station_id
    AND state='LOCKED' AND (batch_id IS NULL OR batch_id=batch_value.batch_id) FOR UPDATE;
  IF FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_LOCAL_SAFETY_LOCK_ACTIVE'; END IF;
  PERFORM admin_rpc.assert_phase4_plan_evidence(identifier,occurred_at);
  SELECT calibration.* INTO calibration_value FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.sensor_calibrations AS calibration ON calibration.calibration_id=snapshot.calibration_id
    WHERE snapshot.plan_id=identifier AND snapshot.evidence_type='CALIBRATION';
  duration_value:=round((plan_value.target_kg::double precision/
    (calibration_value.parameters->>'kg_per_second')::double precision)::numeric,6);
  IF duration_value<=0 OR duration_value>3600 THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_DOMAIN_GATE_BLOCKED'; END IF;
  INSERT INTO iot.feeding_daily_ledgers(station_id,batch_id,ledger_date,daily_limit_kg,evidence_hash)
  VALUES(station_value.station_id,batch_value.batch_id,(occurred_at AT TIME ZONE 'UTC')::date,
    plan_value.target_daily_feed_kg,plan_value.phase4_evidence_set_hash)
  ON CONFLICT(station_id,batch_id,ledger_date) DO NOTHING;
  SELECT * INTO ledger_value FROM iot.feeding_daily_ledgers WHERE station_id=station_value.station_id
    AND batch_id=batch_value.batch_id AND ledger_date=(occurred_at AT TIME ZONE 'UTC')::date FOR UPDATE;
  IF ledger_value.reserved_kg+ledger_value.executed_kg+plan_value.target_kg>ledger_value.daily_limit_kg THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_DAILY_LIMIT_EXCEEDED'; END IF;
  INSERT INTO iot.feeding_reservations(plan_id,ledger_id,reserved_kg,status,expires_at,created_by,created_at)
  VALUES(identifier,ledger_value.ledger_id,plan_value.target_kg,'ACTIVE',plan_value.expires_at,actor,occurred_at)
  RETURNING * INTO reservation_value;
  SELECT * INTO ledger_value FROM iot.feeding_daily_ledgers
    WHERE ledger_id=ledger_value.ledger_id;
  INSERT INTO iot.feeding_commands(command_id,plan_id,code,node_id,duration_sec,payload,status,
    idempotency_key,expires_at,created_at,target_kg,calibration_id,calibration_version,
    evidence_set_hash,reservation_id)
  VALUES(command_identifier,identifier,30212,plan_value.node_id,duration_value,
    jsonb_build_object('code',30212,'type','json','data',jsonb_build_object(
      'node_id',plan_value.node_id,'duration_sec',duration_value)),'PENDING',command_identifier,
    plan_value.expires_at,occurred_at,plan_value.target_kg,calibration_value.calibration_id,
    calibration_value.version_label,plan_value.phase4_evidence_set_hash,reservation_value.reservation_id)
  RETURNING * INTO draft_value;
  result:=jsonb_build_object('command',admin_rpc.feeding_command_draft_json(draft_value),
    'ledger',admin_rpc.feeding_ledger_json(ledger_value),
    'reservation',admin_rpc.feeding_reservation_json(reservation_value));
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeding_command_draft',
    command_identifier,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_COMMAND_ALREADY_PREPARED';
END
$$;

-- 004 allowed only the final LOCKED -> RELEASED update.  Phase 4 additionally
-- records the immutable request before the independent checker applies it.
CREATE OR REPLACE FUNCTION iot.enforce_feeder_safety_state()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
DECLARE target_organization_id UUID; DECLARE expected_payload_hash CHAR(64);
DECLARE expected_scope_hash CHAR(64); DECLARE expected_result_hash CHAR(64);
BEGIN
  PERFORM iot.lock_feeding_scope(NEW.station_id,NEW.batch_id);
  IF TG_OP='INSERT' THEN
    IF NEW.state<>'LOCKED' OR NEW.released_at IS NOT NULL THEN
      RAISE EXCEPTION 'feeder safety state must start LOCKED'; END IF;
    RETURN NEW;
  END IF;
  IF NEW.station_id IS DISTINCT FROM OLD.station_id OR NEW.batch_id IS DISTINCT FROM OLD.batch_id
    OR NEW.reason IS DISTINCT FROM OLD.reason OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
    OR NEW.locked_by IS DISTINCT FROM OLD.locked_by OR NEW.locked_at IS DISTINCT FROM OLD.locked_at
    OR NEW.phase4_release_request_id IS DISTINCT FROM OLD.phase4_release_request_id
      AND OLD.phase4_release_request_id IS NOT NULL
    OR NEW.release_request_hash IS DISTINCT FROM OLD.release_request_hash
      AND OLD.release_request_hash IS NOT NULL
    OR NEW.release_requested_by IS DISTINCT FROM OLD.release_requested_by
      AND OLD.release_requested_by IS NOT NULL
    OR NEW.release_requested_at IS DISTINCT FROM OLD.release_requested_at
      AND OLD.release_requested_at IS NOT NULL THEN
    RAISE EXCEPTION 'safety lock identity, evidence, and release request are immutable';
  END IF;
  IF NEW.state IS NOT DISTINCT FROM OLD.state THEN RETURN NEW; END IF;
  IF OLD.state<>'LOCKED' OR NEW.state<>'RELEASED' OR NEW.released_by IS NULL
    OR NEW.released_by=OLD.locked_by OR NEW.release_change_request_id IS NULL THEN
    RAISE EXCEPTION 'safety lock release requires an independently applied change request'; END IF;
  SELECT organization_id INTO target_organization_id FROM iot.stations WHERE station_id=OLD.station_id;
  expected_payload_hash:=encode(public.digest(jsonb_build_object('safety_state_id',OLD.safety_state_id,
    'from_state',OLD.state,'to_state',NEW.state,'released_by',NEW.released_by)::text,'sha256'),'hex');
  expected_scope_hash:=encode(public.digest(jsonb_build_object('organization_id',target_organization_id,
    'station_id',OLD.station_id,'batch_id',OLD.batch_id)::text,'sha256'),'hex');
  expected_result_hash:=encode(public.digest(jsonb_build_object('safety_state_id',OLD.safety_state_id,
    'state',NEW.state,'released_by',NEW.released_by,'released_at',NEW.released_at)::text,'sha256'),'hex');
  PERFORM iam.consume_applied_change_request(NEW.release_change_request_id,'feeding:safety_release',
    'feeder_safety_state',OLD.safety_state_id::text,target_organization_id,OLD.station_id,NULL,
    expected_payload_hash,expected_scope_hash,OLD.evidence_hash,NEW.released_by,expected_result_hash);
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iot.bump_phase4_safety_version()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF NEW.version IS DISTINCT FROM OLD.version THEN RAISE EXCEPTION 'version is database managed'; END IF;
  NEW.version:=OLD.version+1; RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS phase4_safety_version_guard ON iot.feeder_safety_states;
CREATE TRIGGER phase4_safety_version_guard BEFORE UPDATE ON iot.feeder_safety_states
  FOR EACH ROW EXECUTE FUNCTION iot.bump_phase4_safety_version();

CREATE OR REPLACE FUNCTION admin_rpc.create_feeding_safety_lock(
  station_identifier TEXT, batch_identifier TEXT, reason_value TEXT, actor_value UUID,
  occurred_at TIMESTAMPTZ, command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE station_value iot.stations%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE safety_value iot.feeder_safety_states%ROWTYPE;
DECLARE evidence_hash_value CHAR(64); DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('feeding.safety_lock.create');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id::text=station_identifier
    OR station_code=station_identifier ORDER BY (station_id::text=station_identifier) DESC LIMIT 1;
  IF station_value.station_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF batch_identifier IS NOT NULL THEN
    SELECT * INTO batch_value FROM iot.production_batches WHERE batch_id::text=batch_identifier
      OR batch_code=batch_identifier ORDER BY (batch_id::text=batch_identifier) DESC LIMIT 1;
    IF batch_value.batch_id IS NULL OR batch_value.station_id<>station_value.station_id THEN
      RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  END IF;
  IF btrim(coalesce(reason_value,''))='' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  PERFORM iot.lock_feeding_scope(station_value.station_id,batch_value.batch_id);
  IF EXISTS (SELECT 1 FROM iot.feeder_safety_states WHERE station_id=station_value.station_id
    AND batch_id IS NOT DISTINCT FROM batch_value.batch_id AND state='LOCKED') THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_LOCK_ALREADY_ACTIVE'; END IF;
  evidence_hash_value:=encode(public.digest(jsonb_build_object('station_id',station_value.station_id,
    'batch_id',batch_value.batch_id,'reason',reason_value,'locked_by',actor,
    'locked_at',occurred_at)::text,'sha256'),'hex');
  INSERT INTO iot.feeder_safety_states(station_id,batch_id,state,reason,evidence_hash,
    locked_by,locked_at) VALUES(station_value.station_id,batch_value.batch_id,'LOCKED',reason_value,
    evidence_hash_value,actor,occurred_at) RETURNING * INTO safety_value;
  result:=admin_rpc.feeding_safety_lock_json(safety_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeder_safety_state',
    safety_value.safety_state_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_LOCK_ALREADY_ACTIVE';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.request_feeding_safety_lock_release(
  identifier TEXT, expected_version BIGINT, actor_value UUID, occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE safety_value iot.feeder_safety_states%ROWTYPE;
DECLARE station_value iot.stations%ROWTYPE; DECLARE checker UUID; DECLARE generated_request_id UUID;
DECLARE request_hash_value CHAR(64); DECLARE payload_value JSONB; DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('feeding.safety_lock.release_request');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT * INTO safety_value FROM iot.feeder_safety_states
    WHERE safety_state_id=identifier::uuid FOR UPDATE;
  IF safety_value.safety_state_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF safety_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF safety_value.state<>'LOCKED' OR safety_value.phase4_release_request_id IS NOT NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_STATE_CONFLICT'; END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id=safety_value.station_id;
  checker:=admin_rpc.phase4_select_checker(actor,station_value.organization_id,
    station_value.station_id,'feeding:safety_release');
  request_hash_value:=encode(public.digest(jsonb_build_object('action','feeding.safety_lock.release',
    'lock_id',safety_value.safety_state_id,'version',safety_value.version)::text,'sha256'),'hex');
  payload_value:=jsonb_build_object('safety_state_id',safety_value.safety_state_id,
    'from_state','LOCKED','to_state','RELEASED','released_by',checker);
  payload_hash_value:=encode(public.digest(payload_value::text,'sha256'),'hex');
  scope_hash_value:=encode(public.digest(jsonb_build_object('organization_id',station_value.organization_id,
    'station_id',safety_value.station_id,'batch_id',safety_value.batch_id)::text,'sha256'),'hex');
  generated_request_id:=gen_random_uuid();
  INSERT INTO iam.change_requests(request_id,action,object_type,object_id,organization_id,station_id,
    payload,payload_hash,base_version,scope_hash,evidence_hash,approval_policy,status,expires_at,
    created_by,intended_applier_id,created_at)
  VALUES(generated_request_id,'feeding:safety_release','feeder_safety_state',identifier,
    station_value.organization_id,safety_value.station_id,payload_value,payload_hash_value,NULL,
    scope_hash_value,safety_value.evidence_hash,jsonb_build_object('required_approvals',1),'DRAFT',
    occurred_at+interval '1 hour',actor,checker,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=actor,submitted_at=occurred_at
    WHERE iam.change_requests.request_id=generated_request_id;
  before_value:=admin_rpc.feeding_safety_lock_json(safety_value);
  UPDATE iot.feeder_safety_states SET phase4_release_request_id=generated_request_id,
    release_request_hash=request_hash_value,release_requested_by=actor,release_requested_at=occurred_at
  WHERE safety_state_id=safety_value.safety_state_id RETURNING * INTO safety_value;
  result:=admin_rpc.feeding_safety_lock_json(safety_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeder_safety_state',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.release_feeding_safety_lock(
  identifier TEXT, expected_version BIGINT, request_identifier TEXT,
  supplied_request_hash CHAR(64), reviewer_value UUID, occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE safety_value iot.feeder_safety_states%ROWTYPE;
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE target_request_id UUID;
DECLARE result_hash_value CHAR(64); DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('feeding.safety_lock.release');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    OR request_identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH'; END IF;
  target_request_id:=request_identifier::uuid;
  SELECT * INTO safety_value FROM iot.feeder_safety_states
    WHERE safety_state_id=identifier::uuid FOR UPDATE;
  IF safety_value.safety_state_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF safety_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF safety_value.phase4_release_request_id<>target_request_id THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH'; END IF;
  IF safety_value.release_request_consumed_at IS NOT NULL OR EXISTS (
    SELECT 1 FROM iam.change_request_applications AS application
      WHERE application.request_id=target_request_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_ALREADY_CONSUMED'; END IF;
  IF actor=safety_value.release_requested_by THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SELF_REVIEW_FORBIDDEN'; END IF;
  IF supplied_request_hash<>safety_value.release_request_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_HASH_MISMATCH'; END IF;
  SELECT * INTO request_value FROM admin_rpc.phase4_approve_review_request(
    target_request_id,actor,occurred_at,'release local preparation lock');
  IF request_value.action<>'feeding:safety_release' OR request_value.object_type<>'feeder_safety_state'
    OR request_value.object_id<>identifier THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH'; END IF;
  result_hash_value:=encode(public.digest(jsonb_build_object('safety_state_id',safety_value.safety_state_id,
    'state','RELEASED','released_by',actor,'released_at',occurred_at)::text,'sha256'),'hex');
  PERFORM admin_rpc.phase4_mark_review_applied(target_request_id,actor,occurred_at,result_hash_value,identifier);
  before_value:=admin_rpc.feeding_safety_lock_json(safety_value);
  UPDATE iot.feeder_safety_states SET state='RELEASED',released_by=actor,released_at=occurred_at,
    release_change_request_id=target_request_id,release_request_consumed_at=occurred_at
  WHERE safety_state_id=safety_value.safety_state_id RETURNING * INTO safety_value;
  result:=admin_rpc.feeding_safety_lock_json(safety_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeder_safety_state',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

-- The data-RPC owner receives only the columns/tables required by the above
-- allow-list.  The LOGIN remains EXECUTE-only.
GRANT SELECT ON TABLE iot.stations,iot.gateways,iot.sensors,iot.metric_definitions,
  iot.production_batches,iot.ingest_messages,iot.observation_events,
  iot.sensor_calibrations,iot.telemetry_corrections,iot.inspection_records,
  iot.feeding_policy_registry,iot.decision_advice,iot.decision_evidence_items,
  iot.advice_reviews,iot.feeding_plans,iot.feeding_evidence_snapshots,
  iot.feeding_daily_ledgers,iot.feeding_reservations,iot.feeder_safety_states,
  iot.feeding_commands,iam.admin_users,iam.admin_mfa_credentials,iam.roles,
  iam.permissions,iam.role_permissions,iam.user_roles,iam.user_organization_scopes,
  iam.user_station_scopes,iam.change_requests,iam.change_request_reviews,
  iam.change_request_applications TO huahai_admin_data_rpc_owner;
GRANT INSERT ON TABLE iot.advice_reviews,iot.feeding_plans,iot.feeding_evidence_snapshots,
  iot.feeding_daily_ledgers,iot.feeding_reservations,iot.feeder_safety_states,
  iot.feeding_commands,iam.change_requests,iam.change_request_reviews,
  iam.change_request_applications TO huahai_admin_data_rpc_owner;
GRANT UPDATE ON TABLE iam.change_requests TO huahai_admin_data_rpc_owner;
GRANT UPDATE (review_status,evidence_set_hash) ON TABLE iot.decision_advice
  TO huahai_admin_data_rpc_owner;
GRANT UPDATE (status,approved_by,approved_at,calibration_version,review_change_request_id,
  evidence_set_hash,submitted_by_user_id,submitted_at,reviewed_by_user_id,reviewed_at,
  review_comment,phase4_review_request_id,phase4_review_request_consumed_at)
  ON TABLE iot.feeding_plans TO huahai_admin_data_rpc_owner;
GRANT UPDATE (reserved_kg) ON TABLE iot.feeding_daily_ledgers TO huahai_admin_data_rpc_owner;
GRANT UPDATE (state,released_by,released_at,release_change_request_id,
  phase4_release_request_id,release_request_hash,release_requested_by,
  release_requested_at,release_request_consumed_at)
  ON TABLE iot.feeder_safety_states TO huahai_admin_data_rpc_owner;
-- UPDATE privilege is required by PostgreSQL for SELECT ... FOR UPDATE.  The
-- LOGIN has no table access and no RPC exposes credential mutation.
GRANT UPDATE (revoked_at,revoke_reason) ON TABLE iot.gateway_credentials
  TO huahai_admin_data_rpc_owner;

ALTER FUNCTION iam.capability_allows_advice(TEXT) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_feeding_plan(TEXT) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_feeding_ledger(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_safety_state(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.reject_phase4_policy_mutation() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.enforce_phase4_feeding_plan_fields() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.reject_phase4_command_or_receipt_mutation() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.enforce_feeder_safety_state() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.bump_phase4_safety_version() OWNER TO huahai_admin_rpc_owner;

DO $$
DECLARE function_row RECORD;
BEGIN
  FOR function_row IN SELECT namespace.nspname,procedure.proname,
    pg_get_function_identity_arguments(procedure.oid) AS args
    FROM pg_proc AS procedure JOIN pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
    WHERE namespace.nspname='admin_rpc' AND procedure.proname=ANY(ARRAY[
      'phase4_observation_evidence_json','phase4_calibration_evidence_json',
      'phase4_advice_evidence_json','phase4_advice_json','phase4_snapshot_evidence_json',
      'phase4_feeding_plan_json','feeding_ledger_json','feeding_reservation_json',
      'feeding_command_draft_json','feeding_safety_lock_json','phase4_select_checker',
      'phase4_open_review_request','phase4_approve_review_request','phase4_mark_review_applied',
      'require_current_gateway_authentication',
      'assert_phase4_plan_evidence','assert_phase4_advice_evidence',
      'page_phase4_advices','get_phase4_advice','page_feeding_plans','get_feeding_plan',
      'page_feeding_ledgers','page_feeding_commands','page_feeding_safety_locks',
      'get_feeding_safety_lock','review_phase4_advice','expire_phase4_advice',
      'create_feeding_plan','submit_feeding_plan','review_feeding_plan',
      'prepare_feeding_command','create_feeding_safety_lock',
      'request_feeding_safety_lock_release','release_feeding_safety_lock'
    ])
  LOOP EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_data_rpc_owner',
    function_row.nspname,function_row.proname,function_row.args); END LOOP;
END
$$;

GRANT EXECUTE ON FUNCTION iam.capability_allows_advice(TEXT),
  iam.capability_allows_feeding_plan(TEXT),iam.capability_allows_feeding_ledger(UUID),
  iam.capability_allows_safety_state(UUID)
TO huahai_admin_data_rpc_owner,huahai_api,huahai_ai,huahai_control,huahai_backup;
GRANT EXECUTE ON FUNCTION iot.observation_has_blocking_correction(UUID),
  iot.advice_has_required_evidence(VARCHAR,VARCHAR),
  iot.compute_decision_evidence_set_hash(VARCHAR),
  iot.compute_advice_review_payload_hash(VARCHAR,VARCHAR,TEXT,UUID),
  iot.compute_advice_review_scope_hash(UUID,UUID),
  iot.compute_advice_review_result_hash(VARCHAR,VARCHAR,CHAR,UUID),
  iot.compute_feeding_evidence_set_hash(VARCHAR),
  iot.feeding_scope_lock_key(UUID,UUID),
  iot.lock_feeding_scope(UUID,UUID)
TO huahai_admin_data_rpc_owner;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION admin_rpc.require_current_gateway_authentication(UUID,UUID,UUID,TEXT)
  FROM PUBLIC,huahai_admin_login;
REVOKE EXECUTE ON FUNCTION iam.capability_allows_advice(TEXT),
  iam.capability_allows_feeding_plan(TEXT),iam.capability_allows_feeding_ledger(UUID),
  iam.capability_allows_safety_state(UUID) FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

GRANT EXECUTE ON FUNCTION
  admin_rpc.page_phase4_advices(TEXT,INTEGER,TEXT),admin_rpc.get_phase4_advice(TEXT),
  admin_rpc.page_feeding_plans(TEXT,INTEGER,TEXT),admin_rpc.get_feeding_plan(TEXT),
  admin_rpc.page_feeding_ledgers(TEXT,INTEGER),admin_rpc.page_feeding_commands(TEXT,INTEGER),
  admin_rpc.page_feeding_safety_locks(TEXT,INTEGER),admin_rpc.get_feeding_safety_lock(TEXT),
  admin_rpc.review_phase4_advice(TEXT,BIGINT,TEXT,UUID,CHAR,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.expire_phase4_advice(TEXT,BIGINT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.create_feeding_plan(TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,DOUBLE PRECISION,TEXT[],TIMESTAMPTZ,UUID,JSONB),
  admin_rpc.submit_feeding_plan(TEXT,BIGINT,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.review_feeding_plan(TEXT,BIGINT,TEXT,TEXT,UUID,CHAR,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.prepare_feeding_command(TEXT,BIGINT,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.create_feeding_safety_lock(TEXT,TEXT,TEXT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.request_feeding_safety_lock_release(TEXT,BIGINT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.release_feeding_safety_lock(TEXT,BIGINT,TEXT,CHAR,UUID,TIMESTAMPTZ,JSONB)
TO huahai_admin_login;

ALTER DEFAULT PRIVILEGES IN SCHEMA admin_rpc REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

INSERT INTO iam.schema_migrations(
  migration_key,contract_checksum,status,applied_at,last_verified_at,details
) VALUES('007_admin_phase4_rpc',encode(public.digest(
  '007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('phase4',true,'advice_review',true,
    'feeding_plan',true,'command_draft_only',true,'database_command_status','PENDING',
    'api_command_status','PENDING_NOT_DISPATCHED','dispatch',false,'receipt',false,
    'emergency_stop',false,'force_rls',true,'gateway_credential_revalidation',true,
    'credential_valid_from_inclusive',true,'credential_valid_until_exclusive',true,
    'keyset_pagination',true,'maximum_page_size',200,
    'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details
WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.phase4_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path = pg_catalog, iam, admin_rpc AS $$
  SELECT jsonb_build_object(
    'phase4_status',(SELECT status FROM iam.schema_migrations WHERE migration_key='007_admin_phase4_rpc'),
    'phase4_checksum',(SELECT contract_checksum FROM iam.schema_migrations WHERE migration_key='007_admin_phase4_rpc'),
    'phase4',true,
    'force_rls_table_count',(SELECT count(*) FROM pg_catalog.pg_class AS relation
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=relation.relnamespace
      WHERE namespace.nspname='iot' AND relation.relname IN ('decision_advice','decision_evidence_items',
        'advice_reviews','feeding_plans','feeding_evidence_snapshots','feeding_daily_ledgers',
        'feeding_reservations','feeder_safety_states','feeding_commands')
        AND relation.relrowsecurity AND relation.relforcerowsecurity),
    'login_direct_table_access',EXISTS(SELECT 1 FROM pg_catalog.pg_class AS relation
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=relation.relnamespace
      WHERE namespace.nspname IN ('iam','iot') AND relation.relkind IN ('r','p','v','m','f')
        AND has_table_privilege('huahai_admin_login',relation.oid,
          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')),
    'public_phase4_execute',EXISTS(SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname IN (
        'page_phase4_advices','review_phase4_advice','create_feeding_plan',
        'review_feeding_plan','prepare_feeding_command')
        AND has_function_privilege('public',procedure.oid,'EXECUTE')),
    'credential_helper_public_execute',has_function_privilege(
      'public','admin_rpc.require_current_gateway_authentication(uuid,uuid,uuid,text)','EXECUTE'),
    'credential_helper_login_execute',has_function_privilege(
      'huahai_admin_login',
      'admin_rpc.require_current_gateway_authentication(uuid,uuid,uuid,text)','EXECUTE'),
    'credential_generated_fields',(SELECT count(*)=2 FROM pg_catalog.pg_attribute AS attribute
      WHERE attribute.attrelid='iot.gateway_credentials'::regclass
        AND attribute.attname IN ('credential_purpose','credential_status')
        AND attribute.attgenerated='s'),
    'security_definer_search_path_fixed',NOT EXISTS(SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname IN ('iam','iot','admin_rpc') AND procedure.prosecdef
        AND position('search_path=' IN replace(array_to_string(procedure.proconfig,','),' ',''))=0),
    'dispatch_rpc_present',EXISTS(SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname LIKE '%dispatch%'),
    'receipt_rpc_present',EXISTS(SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname LIKE '%receipt%'),
    'emergency_rpc_present',EXISTS(SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname LIKE '%emergency%'),
    'command_draft_only',true,'database_command_status','PENDING',
    'api_command_status','PENDING_NOT_DISPATCHED','phase5',false,
    'gateway_credential_revalidation',true,
    'credential_valid_from_inclusive',true,'credential_valid_until_exclusive',true,
    'keyset_pagination',true,'maximum_page_size',200,
    'unbounded_phase4_list_rpc_present',EXISTS(SELECT 1 FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname IN (
        'list_phase4_advices','list_feeding_plans','list_feeding_ledgers',
        'list_feeding_commands','list_feeding_safety_locks')))
$$;
ALTER FUNCTION admin_rpc.phase4_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.phase4_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.phase4_contract_status() TO huahai_admin_login;

DO $$
BEGIN
  IF has_table_privilege('huahai_admin_login','iot.decision_advice','SELECT')
    OR has_table_privilege('huahai_admin_login','iot.feeding_plans','INSERT')
    OR has_table_privilege('huahai_admin_login','iot.feeding_commands','UPDATE') THEN
    RAISE EXCEPTION 'admin LOGIN received forbidden Phase 4 table access'; END IF;
  IF has_function_privilege('public',
      'admin_rpc.require_current_gateway_authentication(uuid,uuid,uuid,text)','EXECUTE')
    OR has_function_privilege('huahai_admin_login',
      'admin_rpc.require_current_gateway_authentication(uuid,uuid,uuid,text)','EXECUTE') THEN
    RAISE EXCEPTION 'credential lock helper must remain internal to data RPC owner'; END IF;
  IF (SELECT count(*) FROM pg_class AS relation JOIN pg_namespace AS namespace
    ON namespace.oid=relation.relnamespace WHERE namespace.nspname='iot'
    AND relation.relname IN ('decision_advice','decision_evidence_items','advice_reviews',
      'feeding_plans','feeding_evidence_snapshots','feeding_daily_ledgers','feeding_reservations',
      'feeder_safety_states','feeding_commands') AND relation.relrowsecurity
      AND relation.relforcerowsecurity)<>9 THEN RAISE EXCEPTION 'Phase 4 scope tables must use FORCE RLS'; END IF;
  IF EXISTS(SELECT 1 FROM pg_proc AS procedure JOIN pg_namespace AS namespace
    ON namespace.oid=procedure.pronamespace WHERE namespace.nspname IN ('iam','iot','admin_rpc')
      AND procedure.prosecdef AND position('search_path=' IN replace(
        array_to_string(procedure.proconfig,','),' ',''))=0) THEN
    RAISE EXCEPTION 'SECURITY DEFINER function lacks fixed search_path'; END IF;
  IF EXISTS(SELECT 1 FROM pg_roles AS owner_role WHERE owner_role.rolname IN (
    'huahai_schema_owner','huahai_admin_rpc_owner','huahai_admin_data_rpc_owner')
    AND (NOT EXISTS(SELECT 1 FROM pg_default_acl AS defaults WHERE
      defaults.defaclrole=owner_role.oid AND defaults.defaclnamespace=0
      AND defaults.defaclobjtype='f') OR EXISTS(SELECT 1 FROM pg_default_acl AS defaults,
      LATERAL aclexplode(defaults.defaclacl) AS privilege WHERE defaults.defaclrole=owner_role.oid
      AND defaults.defaclnamespace=0 AND defaults.defaclobjtype='f' AND privilege.grantee=0
      AND privilege.privilege_type='EXECUTE'))) THEN
    RAISE EXCEPTION 'function owners must globally revoke default PUBLIC EXECUTE'; END IF;
END
$$;

COMMIT;
