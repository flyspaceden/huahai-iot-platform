\set ON_ERROR_STOP on

-- Phase 0 management-plane foundation for PostgreSQL 16.
-- This migration is intentionally fail-closed and transactional. It creates
-- no usable administrator password and grants the admin LOGIN no table access.
-- A later, separately reviewed Phase 1 migration must expose narrow RPCs.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE SCHEMA IF NOT EXISTS iam;
COMMENT ON SCHEMA iam IS
  'Huahai management identities, fixed RBAC, scoped sessions, approvals, idempotency, and security audit';
REVOKE ALL ON SCHEMA iam FROM PUBLIC;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_rpc_owner') THEN
    CREATE ROLE huahai_admin_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_login') THEN
    CREATE ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_schema_owner') THEN
    CREATE ROLE huahai_schema_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END
$$;

-- -------------------------------------------------------------------------
-- IAM invariants and append-only security evidence
-- -------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION iam.bump_version_and_timestamp()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.version IS DISTINCT FROM OLD.version THEN
    RAISE EXCEPTION 'version is database managed';
  END IF;
  NEW.version := OLD.version + 1;
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iam.reject_append_only_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME;
END
$$;

CREATE OR REPLACE FUNCTION iam.enforce_mfa_credential_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.secret_ciphertext IS DISTINCT FROM OLD.secret_ciphertext
     OR NEW.key_version IS DISTINCT FROM OLD.key_version
     OR NEW.enrolled_at IS DISTINCT FROM OLD.enrolled_at
     OR NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at THEN
    RAISE EXCEPTION 'MFA credential identity and secret are immutable';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'revoked MFA credential is immutable';
  END IF;
  IF NEW.last_accepted_counter IS NOT NULL
     AND OLD.last_accepted_counter IS NOT NULL
     AND NEW.last_accepted_counter <= OLD.last_accepted_counter THEN
    RAISE EXCEPTION 'TOTP counter must increase to prevent replay';
  END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iam.enforce_recovery_code_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.code_hash IS DISTINCT FROM OLD.code_hash
     OR NEW.issued_at IS DISTINCT FROM OLD.issued_at
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
    RAISE EXCEPTION 'recovery code identity and hash are immutable';
  END IF;
  IF OLD.used_at IS NOT NULL AND NEW.used_at IS DISTINCT FROM OLD.used_at THEN
    RAISE EXCEPTION 'used recovery code cannot be reset';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
    RAISE EXCEPTION 'revoked recovery code cannot be restored';
  END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iam.enforce_session_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.session_id IS DISTINCT FROM OLD.session_id
     OR NEW.session_family_id IS DISTINCT FROM OLD.session_family_id
     OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.token_hash IS DISTINCT FROM OLD.token_hash
     OR NEW.csrf_hash IS DISTINCT FROM OLD.csrf_hash
     OR NEW.issued_at IS DISTINCT FROM OLD.issued_at
     OR NEW.absolute_expires_at IS DISTINCT FROM OLD.absolute_expires_at
     OR NEW.auth_time IS DISTINCT FROM OLD.auth_time
     OR NEW.mfa_assurance IS DISTINCT FROM OLD.mfa_assurance
     OR NEW.rotated_from_hash IS DISTINCT FROM OLD.rotated_from_hash THEN
    RAISE EXCEPTION 'session identity and authentication evidence are immutable';
  END IF;
  IF NEW.last_seen_at < OLD.last_seen_at OR NEW.idle_expires_at < OLD.idle_expires_at THEN
    RAISE EXCEPTION 'session activity timestamps cannot move backwards';
  END IF;
  IF NEW.idle_expires_at > NEW.absolute_expires_at THEN
    RAISE EXCEPTION 'idle expiry cannot exceed absolute expiry';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
    RAISE EXCEPTION 'revoked session cannot be restored';
  END IF;
  IF OLD.reuse_detected_at IS NOT NULL
     AND NEW.reuse_detected_at IS DISTINCT FROM OLD.reuse_detected_at THEN
    RAISE EXCEPTION 'session reuse evidence is immutable once recorded';
  END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iam.enforce_high_role_mfa()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE
  assigned_role TEXT;
  user_mfa TEXT;
BEGIN
  SELECT role_code INTO assigned_role FROM iam.roles WHERE role_id = NEW.role_id;
  SELECT mfa_status INTO user_mfa FROM iam.admin_users WHERE user_id = NEW.user_id;
  IF assigned_role IN (
    'PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER', 'CONTROL_OPERATOR'
  ) AND user_mfa <> 'ENROLLED' THEN
    RAISE EXCEPTION 'high-privilege role requires enrolled TOTP MFA';
  END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iam.enforce_change_request_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE
  required_approvals INTEGER;
  approval_count INTEGER;
  rejection_count INTEGER;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'DRAFT' OR NEW.submitted_by IS NOT NULL OR NEW.applied_by IS NOT NULL THEN
      RAISE EXCEPTION 'change request must start as an unsubmitted DRAFT';
    END IF;
    RETURN NEW;
  END IF;

  IF OLD.status <> 'DRAFT' AND (
    NEW.action IS DISTINCT FROM OLD.action
    OR NEW.object_type IS DISTINCT FROM OLD.object_type
    OR NEW.object_id IS DISTINCT FROM OLD.object_id
    OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
    OR NEW.station_id IS DISTINCT FROM OLD.station_id
    OR NEW.payload IS DISTINCT FROM OLD.payload
    OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash
    OR NEW.base_version IS DISTINCT FROM OLD.base_version
    OR NEW.scope_hash IS DISTINCT FROM OLD.scope_hash
    OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
    OR NEW.plan_hash IS DISTINCT FROM OLD.plan_hash
    OR NEW.approval_policy IS DISTINCT FROM OLD.approval_policy
    OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
    OR NEW.created_by IS DISTINCT FROM OLD.created_by
    OR NEW.intended_applier_id IS DISTINCT FROM OLD.intended_applier_id
    OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
    OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
    OR NEW.created_at IS DISTINCT FROM OLD.created_at
  ) THEN
    RAISE EXCEPTION 'submitted change request content and scope are immutable';
  END IF;

  IF OLD.status = 'APPLIED' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'APPLIED change request and result are immutable and cannot be reused';
  END IF;

  IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
    RETURN NEW;
  END IF;
  IF NOT (
    (OLD.status = 'DRAFT' AND NEW.status IN ('PENDING_REVIEW', 'CANCELLED')) OR
    (OLD.status = 'PENDING_REVIEW' AND NEW.status IN ('APPROVED', 'REJECTED', 'EXPIRED', 'CANCELLED')) OR
    (OLD.status = 'APPROVED' AND NEW.status IN ('APPLIED', 'FAILED', 'EXPIRED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid change request transition % -> %', OLD.status, NEW.status;
  END IF;

  IF NEW.status = 'PENDING_REVIEW' AND (
    NEW.submitted_by IS NULL OR NEW.submitted_at IS NULL
    OR NEW.submitted_by <> NEW.created_by OR NEW.expires_at <= now()
  ) THEN
    RAISE EXCEPTION 'submitted request requires current creator identity and future expiry';
  END IF;

  SELECT count(*) FILTER (WHERE decision = 'APPROVE'),
         count(*) FILTER (WHERE decision = 'REJECT')
  INTO approval_count, rejection_count
  FROM iam.change_request_reviews
  WHERE request_id = NEW.request_id
    AND action = NEW.action
    AND object_type = NEW.object_type
    AND object_id = NEW.object_id
    AND organization_id IS NOT DISTINCT FROM NEW.organization_id
    AND station_id IS NOT DISTINCT FROM NEW.station_id
    AND base_version IS NOT DISTINCT FROM NEW.base_version
    AND payload_hash = NEW.payload_hash
    AND scope_hash = NEW.scope_hash
    AND evidence_hash = NEW.evidence_hash
    AND intended_applier_id = NEW.intended_applier_id
    AND plan_hash IS NOT DISTINCT FROM NEW.plan_hash;
  required_approvals := (NEW.approval_policy ->> 'required_approvals')::integer;

  IF NEW.status = 'APPROVED'
     AND (NEW.expires_at <= now() OR rejection_count > 0 OR approval_count < required_approvals) THEN
    RAISE EXCEPTION 'change request lacks current matching approvals';
  END IF;
  IF NEW.status = 'REJECTED' AND rejection_count = 0 THEN
    RAISE EXCEPTION 'rejected request requires an immutable rejection review';
  END IF;
  IF NEW.status = 'APPLIED' AND (
    NEW.applied_by IS NULL OR NEW.applied_at IS NULL
    OR NEW.applied_by = NEW.submitted_by
    OR NEW.applied_by <> NEW.intended_applier_id
    OR NEW.application_result_hash IS NULL
    OR NEW.expires_at <= now()
  ) THEN
    RAISE EXCEPTION 'application requires a different actor and an unexpired approval';
  END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iam.enforce_change_request_review_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE
  request_row RECORD;
BEGIN
  SELECT * INTO request_row
  FROM iam.change_requests
  WHERE request_id = NEW.request_id
  FOR UPDATE;
  IF request_row.request_id IS NULL OR request_row.status <> 'PENDING_REVIEW'
     OR request_row.expires_at <= now() THEN
    RAISE EXCEPTION 'review requires an unexpired PENDING_REVIEW request';
  END IF;
  IF NEW.reviewer_id = request_row.submitted_by THEN
    RAISE EXCEPTION 'maker cannot review own request';
  END IF;
  IF NEW.action <> request_row.action
     OR NEW.object_type <> request_row.object_type
     OR NEW.object_id <> request_row.object_id
     OR NEW.organization_id IS DISTINCT FROM request_row.organization_id
     OR NEW.station_id IS DISTINCT FROM request_row.station_id
     OR NEW.base_version IS DISTINCT FROM request_row.base_version
     OR NEW.payload_hash <> request_row.payload_hash
     OR NEW.scope_hash <> request_row.scope_hash
     OR NEW.evidence_hash <> request_row.evidence_hash
     OR NEW.plan_hash IS DISTINCT FROM request_row.plan_hash THEN
    RAISE EXCEPTION 'review binding does not exactly match submitted request';
  END IF;
  IF NEW.intended_applier_id <> request_row.intended_applier_id THEN
    RAISE EXCEPTION 'review intended applier does not match submitted request';
  END IF;
  RETURN NEW;
END
$$;

-- -------------------------------------------------------------------------
-- Existing and new IoT fact/state invariants
-- -------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION iot.bump_row_version()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.version IS DISTINCT FROM OLD.version THEN
    RAISE EXCEPTION 'version is database managed';
  END IF;
  NEW.version := OLD.version + 1;
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iot.reject_fact_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION '% is immutable evidence; append a correction or revision',
    TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME;
END
$$;

CREATE OR REPLACE FUNCTION iot.enforce_ingest_fact_immutability()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.message_id IS DISTINCT FROM OLD.message_id
     OR NEW.trace_id IS DISTINCT FROM OLD.trace_id
     OR NEW.fingerprint IS DISTINCT FROM OLD.fingerprint
     OR NEW.observation_key IS DISTINCT FROM OLD.observation_key
     OR NEW.node_id IS DISTINCT FROM OLD.node_id
     OR NEW.metric_code IS DISTINCT FROM OLD.metric_code
     OR NEW.source_type IS DISTINCT FROM OLD.source_type
     OR NEW.quality IS DISTINCT FROM OLD.quality
     OR NEW.time_source IS DISTINCT FROM OLD.time_source
     OR NEW.raw_json IS DISTINCT FROM OLD.raw_json
     OR NEW.received_at IS DISTINCT FROM OLD.received_at THEN
    RAISE EXCEPTION 'ingest identity, provenance, and raw_json are immutable';
  END IF;
  IF OLD.status IN ('PROCESSED', 'REJECTED', 'DEAD') AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal inbox record is immutable';
  END IF;
  RETURN NEW;
END
$$;


-- The LOGIN is deliberately unusable until a protected-file bootstrap sets a
-- password. Do not embed that password in this migration or in command lines.
ALTER ROLE huahai_admin_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_schema_owner NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER SCHEMA iam OWNER TO huahai_schema_owner;
ALTER SCHEMA iot OWNER TO huahai_schema_owner;
ALTER ROLE huahai_ingest NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_worker NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_api NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_ai NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_inspection NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_control NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_backup NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

DO $$
DECLARE
  inherited_role NAME;
  service_role NAME;
  unauthorized_member NAME;
BEGIN
  FOR inherited_role IN
    SELECT parent.rolname
    FROM pg_auth_members AS membership
    JOIN pg_roles AS parent ON parent.oid = membership.roleid
    JOIN pg_roles AS member ON member.oid = membership.member
    WHERE member.rolname = 'huahai_admin_login'
  LOOP
    EXECUTE format('REVOKE %I FROM huahai_admin_login', inherited_role);
  END LOOP;
  FOR service_role, inherited_role IN
    SELECT member.rolname, parent.rolname
    FROM pg_auth_members AS membership
    JOIN pg_roles AS parent ON parent.oid = membership.roleid
    JOIN pg_roles AS member ON member.oid = membership.member
    WHERE member.rolname = ANY (ARRAY[
      'huahai_ingest', 'huahai_worker', 'huahai_api', 'huahai_ai',
      'huahai_inspection', 'huahai_control', 'huahai_backup'
    ])
  LOOP
    EXECUTE format('REVOKE %I FROM %I', inherited_role, service_role);
  END LOOP;
  FOR service_role, unauthorized_member IN
    SELECT parent.rolname, member.rolname
    FROM pg_auth_members AS membership
    JOIN pg_roles AS parent ON parent.oid = membership.roleid
    JOIN pg_roles AS member ON member.oid = membership.member
    WHERE parent.rolname = ANY (ARRAY[
      'huahai_ingest', 'huahai_worker', 'huahai_api', 'huahai_ai',
      'huahai_inspection', 'huahai_control', 'huahai_backup'
    ])
      AND NOT (
        member.rolname = 'huahai_runtime'
        AND parent.rolname IN ('huahai_ingest', 'huahai_worker', 'huahai_api')
      )
  LOOP
    EXECUTE format('REVOKE %I FROM %I', service_role, unauthorized_member);
  END LOOP;
END
$$;

REVOKE ALL ON SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON SCHEMA iot FROM huahai_admin_login;

CREATE TABLE IF NOT EXISTS iam.schema_migrations (
  migration_key TEXT PRIMARY KEY,
  contract_checksum CHAR(64) NOT NULL
    CHECK (contract_checksum ~ '^[0-9a-f]{64}$'),
  status TEXT NOT NULL
    CHECK (status IN ('APPLIED', 'ROLLED_BACK_PRESERVED')),
  applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_verified_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  details JSONB NOT NULL DEFAULT '{}'::jsonb
);

DO $$
DECLARE
  expected_checksum CONSTANT TEXT := encode(
    public.digest('004_admin_foundation:v4:2026-09-02-default-privilege-remediation', 'sha256'), 'hex'
  );
  installed_checksum TEXT;
BEGIN
  SELECT contract_checksum
  INTO installed_checksum
  FROM iam.schema_migrations
  WHERE migration_key = '004_admin_foundation';

  IF installed_checksum IS NOT NULL AND installed_checksum <> expected_checksum THEN
    RAISE EXCEPTION
      '004_admin_foundation checksum mismatch; refuse to reinterpret an installed migration';
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS iam.admin_users (
  user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  login_name VARCHAR(128) NOT NULL CHECK (btrim(login_name) <> ''),
  display_name TEXT NOT NULL CHECK (btrim(display_name) <> ''),
  password_hash TEXT NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
  status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING', 'ACTIVE', 'LOCKED', 'DISABLED')),
  mfa_status TEXT NOT NULL DEFAULT 'NOT_ENROLLED'
    CHECK (mfa_status IN ('NOT_ENROLLED', 'PENDING', 'ENROLLED', 'REVOKED')),
  failed_login_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_login_count >= 0),
  locked_until TIMESTAMPTZ,
  password_changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_login_at TIMESTAMPTZ,
  version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS admin_users_login_name_lower_uq
  ON iam.admin_users (lower(login_name));

CREATE TABLE IF NOT EXISTS iam.admin_mfa_credentials (
  credential_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  secret_ciphertext BYTEA NOT NULL CHECK (octet_length(secret_ciphertext) >= 32),
  key_version VARCHAR(64) NOT NULL CHECK (btrim(key_version) <> ''),
  enrolled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  confirmed_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  last_accepted_counter BIGINT CHECK (last_accepted_counter IS NULL OR last_accepted_counter >= 0),
  CHECK (confirmed_at IS NULL OR confirmed_at >= enrolled_at),
  CHECK (revoked_at IS NULL OR revoked_at >= enrolled_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS admin_mfa_one_active_uq
  ON iam.admin_mfa_credentials (user_id)
  WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS iam.admin_recovery_codes (
  recovery_code_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  code_hash TEXT NOT NULL CHECK (length(code_hash) >= 32),
  issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  used_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  CHECK (expires_at > issued_at),
  CHECK (used_at IS NULL OR used_at >= issued_at),
  CHECK (revoked_at IS NULL OR revoked_at >= issued_at),
  UNIQUE (user_id, code_hash)
);

CREATE TABLE IF NOT EXISTS iam.roles (
  role_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  role_code VARCHAR(64) NOT NULL UNIQUE
    CHECK (role_code IN (
      'PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR', 'INSPECTOR',
      'AI_ANALYST', 'REVIEWER', 'CONTROL_OPERATOR', 'AUDITOR', 'VIEWER'
    )),
  name TEXT NOT NULL CHECK (btrim(name) <> ''),
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status = 'ACTIVE'),
  is_system BOOLEAN NOT NULL DEFAULT true CHECK (is_system),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iam.permissions (
  permission_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  permission_code VARCHAR(128) NOT NULL UNIQUE,
  resource VARCHAR(64) NOT NULL CHECK (btrim(resource) <> ''),
  action VARCHAR(64) NOT NULL CHECK (btrim(action) <> ''),
  risk_level TEXT NOT NULL DEFAULT 'NORMAL'
    CHECK (risk_level IN ('NORMAL', 'SENSITIVE', 'HIGH')),
  maker_checker_required BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (resource, action)
);

CREATE TABLE IF NOT EXISTS iam.user_roles (
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  role_id UUID NOT NULL REFERENCES iam.roles(role_id),
  valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until TIMESTAMPTZ,
  granted_by UUID REFERENCES iam.admin_users(user_id),
  change_request_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, role_id, valid_from),
  CHECK (valid_until IS NULL OR valid_until > valid_from),
  CHECK (granted_by IS NULL OR granted_by <> user_id)
);

CREATE TABLE IF NOT EXISTS iam.role_permissions (
  role_id UUID NOT NULL REFERENCES iam.roles(role_id),
  permission_id UUID NOT NULL REFERENCES iam.permissions(permission_id),
  PRIMARY KEY (role_id, permission_id)
);

CREATE TABLE IF NOT EXISTS iam.user_organization_scopes (
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until TIMESTAMPTZ,
  granted_by UUID REFERENCES iam.admin_users(user_id),
  change_request_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, organization_id, valid_from),
  CHECK (valid_until IS NULL OR valid_until > valid_from),
  CHECK (granted_by IS NULL OR granted_by <> user_id)
);

CREATE TABLE IF NOT EXISTS iam.user_station_scopes (
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until TIMESTAMPTZ,
  granted_by UUID REFERENCES iam.admin_users(user_id),
  change_request_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, station_id, valid_from),
  CHECK (valid_until IS NULL OR valid_until > valid_from),
  CHECK (granted_by IS NULL OR granted_by <> user_id)
);

CREATE TABLE IF NOT EXISTS iam.admin_sessions (
  session_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  session_family_id UUID NOT NULL,
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  token_hash CHAR(64) NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  csrf_hash CHAR(64) NOT NULL CHECK (csrf_hash ~ '^[0-9a-f]{64}$'),
  issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  idle_expires_at TIMESTAMPTZ NOT NULL,
  absolute_expires_at TIMESTAMPTZ NOT NULL,
  auth_time TIMESTAMPTZ NOT NULL,
  mfa_assurance TEXT NOT NULL DEFAULT 'NONE'
    CHECK (mfa_assurance IN ('NONE', 'TOTP', 'RECOVERY_CODE')),
  rotated_from_hash CHAR(64) CHECK (
    rotated_from_hash IS NULL OR rotated_from_hash ~ '^[0-9a-f]{64}$'
  ),
  reuse_detected_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  revoke_reason VARCHAR(64),
  CHECK (auth_time <= issued_at),
  CHECK (last_seen_at >= issued_at),
  CHECK (idle_expires_at > issued_at),
  CHECK (absolute_expires_at >= idle_expires_at),
  CHECK (revoked_at IS NULL OR revoked_at >= issued_at),
  CHECK (reuse_detected_at IS NULL OR reuse_detected_at >= issued_at)
);
CREATE INDEX IF NOT EXISTS admin_sessions_family_idx
  ON iam.admin_sessions (session_family_id, revoked_at);
CREATE INDEX IF NOT EXISTS admin_sessions_user_active_idx
  ON iam.admin_sessions (user_id, absolute_expires_at)
  WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS iam.login_events (
  event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID REFERENCES iam.admin_users(user_id),
  login_name_hint TEXT,
  result TEXT NOT NULL
    CHECK (result IN (
      'SUCCESS', 'PASSWORD_FAILED', 'MFA_FAILED', 'LOCKED', 'DISABLED',
      'SESSION_ROTATED', 'SESSION_REUSE', 'LOGOUT'
    )),
  reason_code VARCHAR(96) NOT NULL,
  remote_address INET,
  user_agent_hash CHAR(64) CHECK (
    user_agent_hash IS NULL OR user_agent_hash ~ '^[0-9a-f]{64}$'
  ),
  trace_id UUID,
  occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iam.change_requests (
  request_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  action VARCHAR(128) NOT NULL CHECK (btrim(action) <> ''),
  object_type VARCHAR(64) NOT NULL CHECK (btrim(object_type) <> ''),
  object_id TEXT NOT NULL CHECK (btrim(object_id) <> ''),
  organization_id UUID REFERENCES iot.organizations(organization_id),
  station_id UUID REFERENCES iot.stations(station_id),
  payload JSONB NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
  payload_hash CHAR(64) NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  base_version BIGINT CHECK (base_version IS NULL OR base_version > 0),
  scope_hash CHAR(64) NOT NULL CHECK (scope_hash ~ '^[0-9a-f]{64}$'),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  plan_hash CHAR(64) CHECK (plan_hash IS NULL OR plan_hash ~ '^[0-9a-f]{64}$'),
  approval_policy JSONB NOT NULL CHECK (
    jsonb_typeof(approval_policy) = 'object'
    AND jsonb_typeof(approval_policy -> 'required_approvals') = 'number'
    AND (approval_policy ->> 'required_approvals')::integer BETWEEN 1 AND 4
  ),
  status TEXT NOT NULL DEFAULT 'DRAFT'
    CHECK (status IN (
      'DRAFT', 'PENDING_REVIEW', 'APPROVED', 'REJECTED', 'EXPIRED',
      'CANCELLED', 'APPLIED', 'FAILED'
    )),
  expires_at TIMESTAMPTZ NOT NULL,
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  intended_applier_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  submitted_by UUID REFERENCES iam.admin_users(user_id),
  submitted_at TIMESTAMPTZ,
  applied_by UUID REFERENCES iam.admin_users(user_id),
  applied_at TIMESTAMPTZ,
  apply_result_ref TEXT,
  application_result_hash CHAR(64)
    CHECK (application_result_hash IS NULL OR application_result_hash ~ '^[0-9a-f]{64}$'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
  CHECK (expires_at > created_at),
  CHECK ((submitted_by IS NULL) = (submitted_at IS NULL)),
  CHECK ((applied_by IS NULL) = (applied_at IS NULL)),
  CHECK (submitted_by IS NULL OR submitted_by = created_by),
  CHECK (applied_by IS NULL OR applied_by <> submitted_by),
  CHECK (intended_applier_id <> created_by),
  CHECK (applied_by IS NULL OR applied_by = intended_applier_id),
  CHECK (applied_at IS NULL OR application_result_hash IS NOT NULL),
  CHECK (station_id IS NULL OR organization_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS change_requests_scope_status_idx
  ON iam.change_requests (organization_id, station_id, status, expires_at);

CREATE TABLE IF NOT EXISTS iam.change_request_reviews (
  review_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  request_id UUID NOT NULL REFERENCES iam.change_requests(request_id),
  reviewer_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  sequence_no SMALLINT NOT NULL CHECK (sequence_no BETWEEN 1 AND 4),
  decision TEXT NOT NULL CHECK (decision IN ('APPROVE', 'REJECT')),
  action VARCHAR(128) NOT NULL,
  object_type VARCHAR(64) NOT NULL,
  object_id TEXT NOT NULL,
  organization_id UUID REFERENCES iot.organizations(organization_id),
  station_id UUID REFERENCES iot.stations(station_id),
  base_version BIGINT,
  payload_hash CHAR(64) NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  scope_hash CHAR(64) NOT NULL CHECK (scope_hash ~ '^[0-9a-f]{64}$'),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  plan_hash CHAR(64) CHECK (plan_hash IS NULL OR plan_hash ~ '^[0-9a-f]{64}$'),
  intended_applier_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  comment TEXT,
  reviewed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (request_id, reviewer_id),
  UNIQUE (request_id, sequence_no)
);

CREATE TABLE IF NOT EXISTS iam.change_request_applications (
  request_id UUID PRIMARY KEY REFERENCES iam.change_requests(request_id),
  action VARCHAR(128) NOT NULL,
  object_type VARCHAR(64) NOT NULL,
  object_id TEXT NOT NULL,
  organization_id UUID REFERENCES iot.organizations(organization_id),
  station_id UUID REFERENCES iot.stations(station_id),
  base_version BIGINT,
  payload_hash CHAR(64) NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  scope_hash CHAR(64) NOT NULL CHECK (scope_hash ~ '^[0-9a-f]{64}$'),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  applied_actor_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  application_result_hash CHAR(64) NOT NULL
    CHECK (application_result_hash ~ '^[0-9a-f]{64}$'),
  consumed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iam.idempotency_requests (
  actor_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  route_key VARCHAR(192) NOT NULL CHECK (btrim(route_key) <> ''),
  idempotency_key_hash CHAR(64) NOT NULL
    CHECK (idempotency_key_hash ~ '^[0-9a-f]{64}$'),
  request_hash CHAR(64) NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
  response_ref TEXT,
  status TEXT NOT NULL DEFAULT 'IN_PROGRESS'
    CHECK (status IN ('IN_PROGRESS', 'SUCCEEDED', 'FAILED', 'EXPIRED')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  completed_at TIMESTAMPTZ,
  PRIMARY KEY (actor_id, route_key, idempotency_key_hash),
  CHECK (expires_at > created_at),
  CHECK (completed_at IS NULL OR completed_at >= created_at),
  CHECK (status = 'IN_PROGRESS' OR completed_at IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS iam.security_audit_events (
  event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  trace_id UUID,
  actor_hint TEXT,
  session_hash CHAR(64) CHECK (session_hash IS NULL OR session_hash ~ '^[0-9a-f]{64}$'),
  action VARCHAR(128) NOT NULL,
  target_hint TEXT,
  result TEXT NOT NULL CHECK (result IN ('DENIED', 'FAILED', 'CONFLICT', 'RATE_LIMITED', 'RECORDED')),
  reason_code VARCHAR(96) NOT NULL,
  remote_address INET,
  context_hash CHAR(64) CHECK (context_hash IS NULL OR context_hash ~ '^[0-9a-f]{64}$'),
  occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS security_audit_events_time_idx
  ON iam.security_audit_events (occurred_at DESC);

-- Add foreign keys to change requests only after both sides exist.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'user_roles_change_request_fk'
      AND conrelid = 'iam.user_roles'::regclass
  ) THEN
    ALTER TABLE iam.user_roles
      ADD CONSTRAINT user_roles_change_request_fk
      FOREIGN KEY (change_request_id) REFERENCES iam.change_requests(request_id);
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'user_organization_scopes_change_request_fk'
      AND conrelid = 'iam.user_organization_scopes'::regclass
  ) THEN
    ALTER TABLE iam.user_organization_scopes
      ADD CONSTRAINT user_organization_scopes_change_request_fk
      FOREIGN KEY (change_request_id) REFERENCES iam.change_requests(request_id);
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'user_station_scopes_change_request_fk'
      AND conrelid = 'iam.user_station_scopes'::regclass
  ) THEN
    ALTER TABLE iam.user_station_scopes
      ADD CONSTRAINT user_station_scopes_change_request_fk
      FOREIGN KEY (change_request_id) REFERENCES iam.change_requests(request_id);
  END IF;
END
$$;

-- Fixed Phase 0 role vocabulary. No custom-role CRUD is granted.
INSERT INTO iam.roles (role_code, name) VALUES
  ('PLATFORM_SUPER_ADMIN', '平台超级管理员'),
  ('ORG_ADMIN', '组织管理员'),
  ('STATION_OPERATOR', '基地运营人员'),
  ('INSPECTOR', '检测人员'),
  ('AI_ANALYST', 'AI分析员'),
  ('REVIEWER', '复核人员'),
  ('CONTROL_OPERATOR', '控制操作员'),
  ('AUDITOR', '审计员'),
  ('VIEWER', '只读用户')
ON CONFLICT (role_code) DO NOTHING;

INSERT INTO iam.permissions (
  permission_code, resource, action, risk_level, maker_checker_required
) VALUES
  ('iam:user:read', 'iam_user', 'read', 'SENSITIVE', false),
  ('iam:user:create', 'iam_user', 'create', 'HIGH', true),
  ('iam:user:update', 'iam_user', 'update', 'HIGH', true),
  ('iam:role:read', 'iam_role', 'read', 'SENSITIVE', false),
  ('iam:role:assign', 'iam_role', 'assign', 'HIGH', true),
  ('iam:scope:assign', 'iam_scope', 'assign', 'HIGH', true),
  ('organization:read', 'organization', 'read', 'NORMAL', false),
  ('organization:update', 'organization', 'update', 'HIGH', true),
  ('station:read', 'station', 'read', 'NORMAL', false),
  ('station:update', 'station', 'update', 'SENSITIVE', false),
  ('gateway:read', 'gateway', 'read', 'NORMAL', false),
  ('gateway:update', 'gateway', 'update', 'SENSITIVE', false),
  ('gateway:credential:rotate', 'gateway_credential', 'rotate', 'HIGH', true),
  ('gateway:activate', 'gateway', 'activate', 'HIGH', true),
  ('gateway:revoke', 'gateway', 'revoke', 'HIGH', true),
  ('sensor:read', 'sensor', 'read', 'NORMAL', false),
  ('sensor:update', 'sensor', 'update', 'SENSITIVE', false),
  ('sensor:calibrate', 'sensor_calibration', 'create', 'HIGH', true),
  ('batch:read', 'batch', 'read', 'NORMAL', false),
  ('batch:update', 'batch', 'update', 'SENSITIVE', false),
  ('inspection:read', 'inspection', 'read', 'SENSITIVE', false),
  ('inspection:create', 'inspection', 'create', 'SENSITIVE', false),
  ('inspection:finalize', 'inspection', 'finalize', 'HIGH', true),
  ('telemetry:read', 'telemetry', 'read', 'NORMAL', false),
  ('telemetry:correct', 'telemetry_correction', 'create', 'HIGH', true),
  ('advice:read', 'decision_advice', 'read', 'NORMAL', false),
  ('advice:create', 'decision_advice', 'create', 'SENSITIVE', false),
  ('advice:review', 'decision_advice', 'review', 'HIGH', true),
  ('feeding:read', 'feeding', 'read', 'SENSITIVE', false),
  ('feeding:review', 'feeding', 'review', 'HIGH', true),
  ('feeding:prepare', 'feeding_command', 'prepare', 'HIGH', true),
  ('feeding:safety_lock', 'feeding_safety', 'lock', 'HIGH', false),
  ('feeding:safety_release', 'feeding_safety', 'release', 'HIGH', true),
  ('metric:read', 'metric_definition', 'read', 'NORMAL', false),
  ('metric:change', 'metric_definition', 'change', 'HIGH', true),
  ('audit:read', 'audit', 'read', 'SENSITIVE', false),
  ('audit:export', 'audit', 'export', 'HIGH', true),
  ('system:read', 'system', 'read', 'SENSITIVE', false),
  ('admin_job:read', 'admin_job', 'read', 'SENSITIVE', false),
  ('admin_job:create', 'admin_job', 'create', 'HIGH', true)
ON CONFLICT (permission_code) DO NOTHING;

-- Explicit role mappings keep v1 reviewable. PLATFORM_SUPER_ADMIN and AUDITOR
-- are still subject to maker-checker and scope rules at request time.
INSERT INTO iam.role_permissions (role_id, permission_id)
SELECT role.role_id, permission.permission_id
FROM iam.roles AS role
CROSS JOIN iam.permissions AS permission
WHERE
  role.role_code = 'PLATFORM_SUPER_ADMIN'
  OR (role.role_code = 'ORG_ADMIN' AND permission.permission_code = ANY (ARRAY[
    'iam:user:read', 'iam:user:create', 'iam:user:update', 'iam:role:read',
    'iam:role:assign', 'iam:scope:assign', 'organization:read',
    'station:read', 'station:update', 'gateway:read', 'gateway:update',
    'gateway:credential:rotate', 'gateway:activate', 'gateway:revoke',
    'sensor:read', 'sensor:update', 'sensor:calibrate', 'batch:read',
    'batch:update', 'inspection:read', 'telemetry:read', 'advice:read',
    'feeding:read', 'metric:read', 'system:read'
  ]))
  OR (role.role_code = 'STATION_OPERATOR' AND permission.permission_code = ANY (ARRAY[
    'station:read', 'station:update', 'gateway:read', 'gateway:update',
    'sensor:read', 'sensor:update', 'batch:read', 'batch:update',
    'inspection:read', 'telemetry:read', 'advice:read', 'feeding:read',
    'feeding:safety_lock', 'metric:read'
  ]))
  OR (role.role_code = 'INSPECTOR' AND permission.permission_code = ANY (ARRAY[
    'organization:read', 'station:read', 'batch:read', 'inspection:read',
    'inspection:create', 'inspection:finalize', 'telemetry:read'
  ]))
  OR (role.role_code = 'AI_ANALYST' AND permission.permission_code = ANY (ARRAY[
    'organization:read', 'station:read', 'sensor:read', 'batch:read',
    'inspection:read', 'telemetry:read', 'advice:read', 'advice:create',
    'metric:read'
  ]))
  OR (role.role_code = 'REVIEWER' AND permission.permission_code = ANY (ARRAY[
    'organization:read', 'station:read', 'gateway:read', 'sensor:read',
    'batch:read', 'inspection:read', 'inspection:finalize', 'telemetry:read',
    'telemetry:correct', 'advice:read', 'advice:review', 'feeding:read',
    'feeding:review', 'metric:read', 'metric:change', 'audit:read'
  ]))
  OR (role.role_code = 'CONTROL_OPERATOR' AND permission.permission_code = ANY (ARRAY[
    'organization:read', 'station:read', 'gateway:read', 'sensor:read',
    'batch:read', 'telemetry:read', 'advice:read', 'feeding:read',
    'feeding:prepare', 'feeding:safety_lock', 'feeding:safety_release', 'metric:read'
  ]))
  OR (role.role_code = 'AUDITOR' AND permission.permission_code = ANY (ARRAY[
    'organization:read', 'station:read', 'gateway:read', 'sensor:read',
    'batch:read', 'inspection:read', 'telemetry:read', 'advice:read',
    'feeding:read', 'metric:read', 'audit:read', 'audit:export',
    'system:read', 'admin_job:read'
  ]))
  OR (role.role_code = 'VIEWER' AND permission.permission_code = ANY (ARRAY[
    'organization:read', 'station:read', 'gateway:read', 'sensor:read',
    'batch:read', 'inspection:read', 'telemetry:read', 'advice:read',
    'feeding:read', 'metric:read'
  ]))
ON CONFLICT DO NOTHING;

-- -------------------------------------------------------------------------
-- Business evidence and safety tables
-- -------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS iot.gateway_credentials (
  credential_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  version_no INTEGER NOT NULL CHECK (version_no > 0),
  credential_hash CHAR(64) NOT NULL CHECK (credential_hash ~ '^[0-9a-f]{64}$'),
  hash_key_version VARCHAR(64) NOT NULL CHECK (btrim(hash_key_version) <> ''),
  valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  revoke_reason TEXT,
  created_by UUID REFERENCES iam.admin_users(user_id),
  change_request_id UUID REFERENCES iam.change_requests(request_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (valid_until IS NULL OR valid_until > valid_from),
  CHECK (revoked_at IS NULL OR revoked_at >= valid_from),
  CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL)),
  UNIQUE (gateway_id, version_no),
  UNIQUE (gateway_id, credential_hash)
);
CREATE UNIQUE INDEX IF NOT EXISTS gateway_credentials_one_unrevoked_uq
  ON iot.gateway_credentials (gateway_id)
  WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS iot.sensor_calibrations (
  calibration_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  sensor_id UUID NOT NULL REFERENCES iot.sensors(sensor_id),
  version_no INTEGER NOT NULL CHECK (version_no > 0),
  version_label VARCHAR(64) NOT NULL CHECK (btrim(version_label) <> ''),
  parameters JSONB NOT NULL CHECK (jsonb_typeof(parameters) = 'object'),
  certificate_asset_id UUID REFERENCES iot.inspection_assets(asset_id),
  calibrated_by TEXT NOT NULL CHECK (btrim(calibrated_by) <> ''),
  calibrated_at TIMESTAMPTZ NOT NULL,
  valid_from TIMESTAMPTZ NOT NULL,
  due_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  revoke_reason TEXT,
  source_type TEXT NOT NULL DEFAULT 'MANUAL'
    CHECK (source_type IN ('LAB', 'MANUAL', 'LEGACY_IMPORT')),
  calibration_purpose TEXT NOT NULL DEFAULT 'SENSOR_MEASUREMENT'
    CHECK (calibration_purpose IN ('SENSOR_MEASUREMENT', 'FEEDER_DURATION_TO_KG')),
  quality_status TEXT NOT NULL DEFAULT 'UNVERIFIED'
    CHECK (quality_status IN ('VERIFIED', 'UNVERIFIED', 'REJECTED')),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  created_by UUID REFERENCES iam.admin_users(user_id),
  change_request_id UUID REFERENCES iam.change_requests(request_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (valid_from >= calibrated_at),
  CHECK (due_at IS NULL OR due_at > valid_from),
  CHECK (revoked_at IS NULL OR revoked_at >= valid_from),
  CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL)),
  UNIQUE (sensor_id, version_no),
  UNIQUE (sensor_id, version_label)
);
CREATE INDEX IF NOT EXISTS sensor_calibrations_validity_idx
  ON iot.sensor_calibrations (sensor_id, valid_from DESC, due_at)
  WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS iot.inspection_revisions (
  revision_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  original_inspection_id UUID NOT NULL REFERENCES iot.inspection_records(inspection_id),
  replacement_inspection_id UUID NOT NULL REFERENCES iot.inspection_records(inspection_id),
  supersedes_revision_id UUID UNIQUE REFERENCES iot.inspection_revisions(revision_id),
  reason TEXT NOT NULL CHECK (btrim(reason) <> ''),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  status TEXT NOT NULL DEFAULT 'PENDING_REVIEW'
    CHECK (status IN ('PENDING_REVIEW', 'APPROVED', 'REJECTED', 'CANCELLED')),
  submitted_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  approved_by UUID REFERENCES iam.admin_users(user_id),
  reviewed_at TIMESTAMPTZ,
  change_request_id UUID NOT NULL REFERENCES iam.change_requests(request_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (original_inspection_id <> replacement_inspection_id),
  CHECK ((approved_by IS NULL) = (reviewed_at IS NULL)),
  CHECK (approved_by IS NULL OR approved_by <> submitted_by),
  UNIQUE (original_inspection_id, replacement_inspection_id)
);

CREATE TABLE IF NOT EXISTS iot.metric_definition_versions (
  version_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  code INTEGER NOT NULL REFERENCES iot.metric_definitions(code)
    DEFERRABLE INITIALLY DEFERRED,
  version_no INTEGER NOT NULL CHECK (version_no > 0),
  direction_domain TEXT NOT NULL
    CHECK (direction_domain IN ('DISPLAY', 'CONTROL', 'STATION_REPORT', 'TERMINAL_REPORT')),
  name TEXT NOT NULL CHECK (btrim(name) <> ''),
  unit VARCHAR(24),
  value_type VARCHAR(16) NOT NULL
    CHECK (value_type IN ('NUMBER', 'INTEGER', 'STRING', 'BOOLEAN', 'JSON')),
  recommended_interval_seconds INTEGER CHECK (recommended_interval_seconds > 0),
  display_interval_seconds INTEGER CHECK (display_interval_seconds > 0),
  valid_min DOUBLE PRECISION,
  valid_max DOUBLE PRECISION,
  allowed_station_types TEXT[] NOT NULL DEFAULT '{}',
  registry_status TEXT NOT NULL
    CHECK (registry_status IN ('ACTIVE', 'PENDING_CONFIRMATION', 'TEST_ONLY', 'DEPRECATED')),
  protocol_version VARCHAR(16) NOT NULL,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  source_document_ref TEXT NOT NULL CHECK (btrim(source_document_ref) <> ''),
  compatibility_plan TEXT,
  snapshot_hash CHAR(64) NOT NULL CHECK (snapshot_hash ~ '^[0-9a-f]{64}$'),
  status TEXT NOT NULL DEFAULT 'DRAFT'
    CHECK (status IN ('DRAFT', 'APPROVED', 'EFFECTIVE', 'REJECTED', 'SUPERSEDED')),
  change_request_id UUID REFERENCES iam.change_requests(request_id),
  created_by UUID REFERENCES iam.admin_users(user_id),
  approved_by UUID REFERENCES iam.admin_users(user_id),
  approved_at TIMESTAMPTZ,
  effective_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (valid_min IS NULL OR valid_max IS NULL OR valid_min <= valid_max),
  CHECK (
    (code BETWEEN 20000 AND 29999 AND direction_domain = 'DISPLAY') OR
    (code BETWEEN 30000 AND 39999 AND direction_domain = 'CONTROL') OR
    (code BETWEEN 40000 AND 49999 AND direction_domain = 'STATION_REPORT') OR
    (code BETWEEN 60000 AND 69999 AND direction_domain = 'TERMINAL_REPORT')
  ),
  CHECK (approved_by IS NULL OR approved_at IS NOT NULL),
  CHECK (
    approved_at IS NULL OR approved_by IS NOT NULL OR
    (version_no = 1 AND change_request_id IS NULL
      AND source_document_ref = 'pre-004 runtime snapshot; requires source reconciliation')
  ),
  CHECK (status <> 'EFFECTIVE' OR (approved_at IS NOT NULL AND effective_at IS NOT NULL)),
  UNIQUE (code, version_no),
  UNIQUE (code, snapshot_hash)
);

CREATE TABLE IF NOT EXISTS iot.telemetry_corrections (
  correction_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  sensor_id UUID REFERENCES iot.sensors(sensor_id),
  metric_code INTEGER NOT NULL REFERENCES iot.metric_definitions(code),
  observed_at TIMESTAMPTZ NOT NULL,
  ingest_message_id UUID REFERENCES iot.ingest_messages(message_id),
  observation_event_id UUID REFERENCES iot.observation_events(event_id),
  original_trace_id UUID,
  correction_type TEXT NOT NULL
    CHECK (correction_type IN ('INVALIDATE', 'RECLASSIFY_QUALITY', 'REPLACE_DISPLAY_VALUE')),
  operation TEXT NOT NULL DEFAULT 'APPLY' CHECK (operation IN ('APPLY', 'REVOKE')),
  replacement_quality TEXT CHECK (
    replacement_quality IS NULL OR replacement_quality IN ('GOOD', 'SUSPECT', 'BAD', 'MISSING')
  ),
  corrected_value TEXT,
  reason TEXT NOT NULL CHECK (btrim(reason) <> ''),
  evidence_asset_id UUID REFERENCES iot.inspection_assets(asset_id),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  supersedes_correction_id UUID UNIQUE REFERENCES iot.telemetry_corrections(correction_id),
  revokes_correction_id UUID UNIQUE REFERENCES iot.telemetry_corrections(correction_id),
  status TEXT NOT NULL DEFAULT 'PENDING_REVIEW'
    CHECK (status IN ('PENDING_REVIEW', 'APPROVED', 'REJECTED', 'CANCELLED')),
  submitted_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  approved_by UUID REFERENCES iam.admin_users(user_id),
  reviewed_at TIMESTAMPTZ,
  change_request_id UUID NOT NULL REFERENCES iam.change_requests(request_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (ingest_message_id IS NOT NULL OR observation_event_id IS NOT NULL),
  CHECK ((approved_by IS NULL) = (reviewed_at IS NULL)),
  CHECK (approved_by IS NULL OR approved_by <> submitted_by),
  CHECK (
    (correction_type = 'INVALIDATE' AND replacement_quality IS NULL AND corrected_value IS NULL) OR
    (correction_type = 'RECLASSIFY_QUALITY' AND replacement_quality IS NOT NULL AND corrected_value IS NULL) OR
    (correction_type = 'REPLACE_DISPLAY_VALUE' AND replacement_quality IS NULL AND corrected_value IS NOT NULL)
  ),
  CHECK (
    (operation = 'APPLY' AND revokes_correction_id IS NULL) OR
    (operation = 'REVOKE' AND revokes_correction_id IS NOT NULL AND supersedes_correction_id IS NULL)
  )
);
CREATE INDEX IF NOT EXISTS telemetry_corrections_target_idx
  ON iot.telemetry_corrections (
    station_id, metric_code, observation_event_id, observed_at, status
  );

CREATE TABLE IF NOT EXISTS iot.decision_evidence_items (
  evidence_item_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  advice_id VARCHAR(96) NOT NULL REFERENCES iot.decision_advice(advice_id),
  evidence_type TEXT NOT NULL
    CHECK (evidence_type IN ('OBSERVATION', 'INSPECTION', 'CALIBRATION', 'BATCH')),
  ingest_message_id UUID REFERENCES iot.ingest_messages(message_id),
  observation_event_id UUID REFERENCES iot.observation_events(event_id),
  inspection_id UUID REFERENCES iot.inspection_records(inspection_id),
  calibration_id UUID REFERENCES iot.sensor_calibrations(calibration_id),
  batch_id UUID REFERENCES iot.production_batches(batch_id),
  source_type TEXT NOT NULL
    CHECK (source_type IN ('DEVICE', 'MANUAL', 'LAB')),
  quality TEXT NOT NULL CHECK (quality IN ('GOOD', 'SUSPECT', 'BAD', 'MISSING')),
  observed_at TIMESTAMPTZ NOT NULL,
  evidence_role VARCHAR(32) NOT NULL DEFAULT 'SUPPORTING'
    CHECK (evidence_role IN ('PRIMARY', 'SUPPORTING', 'CONTEXT')),
  snapshot_hash CHAR(64) NOT NULL CHECK (snapshot_hash ~ '^[0-9a-f]{64}$'),
  generated_by TEXT NOT NULL CHECK (btrim(generated_by) <> ''),
  created_by UUID REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (
    (evidence_type = 'OBSERVATION'
      AND ingest_message_id IS NOT NULL AND observation_event_id IS NOT NULL
      AND inspection_id IS NULL AND calibration_id IS NULL AND batch_id IS NULL) OR
    (evidence_type = 'INSPECTION'
      AND ingest_message_id IS NULL AND observation_event_id IS NULL
      AND inspection_id IS NOT NULL AND calibration_id IS NULL AND batch_id IS NULL) OR
    (evidence_type = 'CALIBRATION'
      AND ingest_message_id IS NULL AND observation_event_id IS NULL
      AND inspection_id IS NULL AND calibration_id IS NOT NULL AND batch_id IS NULL) OR
    (evidence_type = 'BATCH'
      AND ingest_message_id IS NULL AND observation_event_id IS NULL
      AND inspection_id IS NULL AND calibration_id IS NULL AND batch_id IS NOT NULL)
  ),
  UNIQUE (advice_id, evidence_type, snapshot_hash)
);
CREATE INDEX IF NOT EXISTS decision_evidence_items_advice_idx
  ON iot.decision_evidence_items (advice_id, evidence_type, observed_at);

CREATE TABLE IF NOT EXISTS iot.advice_feedback_events (
  feedback_event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  advice_id VARCHAR(96) NOT NULL REFERENCES iot.decision_advice(advice_id),
  actor_user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  feedback JSONB NOT NULL CHECK (jsonb_typeof(feedback) = 'object'),
  feedback_hash CHAR(64) NOT NULL CHECK (feedback_hash ~ '^[0-9a-f]{64}$'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS advice_feedback_events_advice_idx
  ON iot.advice_feedback_events (advice_id, created_at);

CREATE TABLE IF NOT EXISTS iot.admin_jobs (
  job_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_type TEXT NOT NULL
    CHECK (job_type IN ('AUDIT_EXPORT', 'BACKUP', 'RESTORE_DRILL', 'TEST_DATA_CLEANUP', 'MIGRATION', 'BULK_CORRECTION')),
  organization_id UUID REFERENCES iot.organizations(organization_id),
  station_id UUID REFERENCES iot.stations(station_id),
  input_hash CHAR(64) NOT NULL CHECK (input_hash ~ '^[0-9a-f]{64}$'),
  plan_hash CHAR(64) CHECK (plan_hash IS NULL OR plan_hash ~ '^[0-9a-f]{64}$'),
  status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')),
  lease_owner VARCHAR(128),
  lease_expires_at TIMESTAMPTZ,
  result_ref TEXT,
  result_hash CHAR(64) CHECK (result_hash IS NULL OR result_hash ~ '^[0-9a-f]{64}$'),
  error_code VARCHAR(96),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  change_request_id UUID REFERENCES iam.change_requests(request_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at TIMESTAMPTZ,
  finished_at TIMESTAMPTZ,
  CHECK ((lease_owner IS NULL) = (lease_expires_at IS NULL)),
  CHECK (station_id IS NULL OR organization_id IS NOT NULL),
  CHECK (started_at IS NULL OR started_at >= created_at),
  CHECK (finished_at IS NULL OR (started_at IS NOT NULL AND finished_at >= started_at)),
  CHECK (status NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED') OR finished_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS admin_jobs_claim_idx
  ON iot.admin_jobs (status, lease_expires_at, created_at)
  WHERE status IN ('PENDING', 'RUNNING');

CREATE TABLE IF NOT EXISTS iot.feeding_daily_ledgers (
  ledger_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  batch_id UUID NOT NULL REFERENCES iot.production_batches(batch_id),
  ledger_date DATE NOT NULL,
  daily_limit_kg NUMERIC(14, 3) NOT NULL CHECK (daily_limit_kg > 0),
  reserved_kg NUMERIC(14, 3) NOT NULL DEFAULT 0 CHECK (reserved_kg >= 0),
  executed_kg NUMERIC(14, 3) NOT NULL DEFAULT 0 CHECK (executed_kg >= 0),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (reserved_kg + executed_kg <= daily_limit_kg),
  UNIQUE (station_id, batch_id, ledger_date)
);

CREATE TABLE IF NOT EXISTS iot.feeding_reservations (
  reservation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  plan_id VARCHAR(96) NOT NULL UNIQUE REFERENCES iot.feeding_plans(plan_id),
  ledger_id UUID NOT NULL REFERENCES iot.feeding_daily_ledgers(ledger_id),
  reserved_kg NUMERIC(14, 3) NOT NULL CHECK (reserved_kg > 0),
  status TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'CONSUMED', 'RELEASED', 'EXPIRED')),
  expires_at TIMESTAMPTZ NOT NULL,
  consumed_at TIMESTAMPTZ,
  released_at TIMESTAMPTZ,
  release_reason TEXT,
  created_by UUID REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (expires_at > created_at),
  CHECK (consumed_at IS NULL OR consumed_at >= created_at),
  CHECK (released_at IS NULL OR released_at >= created_at),
  CHECK (status <> 'CONSUMED' OR consumed_at IS NOT NULL),
  CHECK (status NOT IN ('RELEASED', 'EXPIRED') OR released_at IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS iot.feeder_safety_states (
  safety_state_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  batch_id UUID REFERENCES iot.production_batches(batch_id),
  state TEXT NOT NULL DEFAULT 'LOCKED' CHECK (state IN ('LOCKED', 'RELEASED')),
  reason TEXT NOT NULL CHECK (btrim(reason) <> ''),
  evidence_hash CHAR(64) NOT NULL CHECK (evidence_hash ~ '^[0-9a-f]{64}$'),
  locked_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  locked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  released_by UUID REFERENCES iam.admin_users(user_id),
  released_at TIMESTAMPTZ,
  release_change_request_id UUID REFERENCES iam.change_requests(request_id),
  CHECK ((released_by IS NULL) = (released_at IS NULL)),
  CHECK (released_by IS NULL OR released_by <> locked_by),
  CHECK (state = 'LOCKED' OR (
    released_by IS NOT NULL AND release_change_request_id IS NOT NULL
  ))
);
CREATE UNIQUE INDEX IF NOT EXISTS feeder_safety_one_station_lock_uq
  ON iot.feeder_safety_states (station_id)
  WHERE state = 'LOCKED' AND batch_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS feeder_safety_one_batch_lock_uq
  ON iot.feeder_safety_states (station_id, batch_id)
  WHERE state = 'LOCKED' AND batch_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS iot.feeding_evidence_snapshots (
  snapshot_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  plan_id VARCHAR(96) NOT NULL REFERENCES iot.feeding_plans(plan_id),
  evidence_type TEXT NOT NULL CHECK (evidence_type IN (
    'FISH_QUANTITY', 'FISH_WEIGHT', 'AGE', 'WATER_QUALITY', 'CLIMATE', 'CALIBRATION'
  )),
  observation_event_id UUID REFERENCES iot.observation_events(event_id),
  inspection_id UUID REFERENCES iot.inspection_records(inspection_id),
  calibration_id UUID REFERENCES iot.sensor_calibrations(calibration_id),
  batch_id UUID REFERENCES iot.production_batches(batch_id),
  value_numeric NUMERIC(20, 6),
  value_text TEXT,
  unit VARCHAR(24),
  source_type TEXT NOT NULL CHECK (source_type IN ('DEVICE', 'MANUAL', 'LAB')),
  quality TEXT NOT NULL CHECK (quality IN ('GOOD', 'SUSPECT', 'BAD', 'MISSING')),
  observed_at TIMESTAMPTZ NOT NULL,
  snapshot_hash CHAR(64) NOT NULL CHECK (snapshot_hash ~ '^[0-9a-f]{64}$'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK ((value_numeric IS NULL) <> (value_text IS NULL)),
  CHECK (num_nonnulls(observation_event_id, inspection_id, calibration_id, batch_id) = 1),
  CHECK (evidence_type <> 'CALIBRATION' OR calibration_id IS NOT NULL),
  UNIQUE (plan_id, evidence_type, snapshot_hash)
);
CREATE INDEX IF NOT EXISTS feeding_evidence_snapshots_plan_idx
  ON iot.feeding_evidence_snapshots (plan_id, evidence_type);

-- -------------------------------------------------------------------------
-- Safer defaults, optimistic versions, and immutable current-version links
-- -------------------------------------------------------------------------

ALTER TABLE iot.organizations ALTER COLUMN status SET DEFAULT 'INACTIVE';
ALTER TABLE iot.stations ALTER COLUMN status SET DEFAULT 'INACTIVE';
ALTER TABLE iot.sensors ALTER COLUMN status SET DEFAULT 'INACTIVE';
ALTER TABLE iot.production_batches ALTER COLUMN status SET DEFAULT 'PLANNED';

ALTER TABLE iot.organizations ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.stations ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.gateways ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.sensors ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.metric_definitions ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.production_batches ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.inspection_records ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.inspection_records
  ADD COLUMN IF NOT EXISTS finalization_change_request_id UUID
  REFERENCES iam.change_requests(request_id);
ALTER TABLE iot.inspection_records
  ADD COLUMN IF NOT EXISTS finalized_by UUID REFERENCES iam.admin_users(user_id);
ALTER TABLE iot.alerts ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.alerts ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE iot.decision_advice ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.decision_advice ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE iot.decision_advice ADD COLUMN IF NOT EXISTS evidence_set_hash CHAR(64);
ALTER TABLE iot.decision_advice
  ADD COLUMN IF NOT EXISTS generated_by_user_id UUID
  REFERENCES iam.admin_users(user_id);
ALTER TABLE iot.advice_reviews
  ADD COLUMN IF NOT EXISTS reviewer_user_id UUID REFERENCES iam.admin_users(user_id);
ALTER TABLE iot.advice_reviews
  ADD COLUMN IF NOT EXISTS change_request_id UUID UNIQUE
  REFERENCES iam.change_requests(request_id);
ALTER TABLE iot.advice_reviews
  ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES iot.organizations(organization_id);
ALTER TABLE iot.advice_reviews
  ADD COLUMN IF NOT EXISTS station_id UUID REFERENCES iot.stations(station_id);
ALTER TABLE iot.advice_reviews ADD COLUMN IF NOT EXISTS base_version BIGINT;
ALTER TABLE iot.advice_reviews ADD COLUMN IF NOT EXISTS evidence_set_hash CHAR(64);
ALTER TABLE iot.advice_reviews ADD COLUMN IF NOT EXISTS payload_hash CHAR(64);
ALTER TABLE iot.advice_reviews ADD COLUMN IF NOT EXISTS scope_hash CHAR(64);
ALTER TABLE iot.advice_reviews ADD COLUMN IF NOT EXISTS application_result_hash CHAR(64);
ALTER TABLE iot.feeding_plans ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE iot.feeding_plans
  ADD COLUMN IF NOT EXISTS review_change_request_id UUID
  REFERENCES iam.change_requests(request_id);
ALTER TABLE iot.feeding_plans ADD COLUMN IF NOT EXISTS evidence_set_hash CHAR(64);

DO $$
DECLARE
  target_name TEXT;
  fixed_constraint_name TEXT;
BEGIN
  FOREACH target_name IN ARRAY ARRAY[
    'organizations', 'stations', 'gateways', 'sensors',
    'metric_definitions', 'production_batches', 'inspection_records',
    'alerts', 'decision_advice', 'feeding_plans'
  ] LOOP
    fixed_constraint_name := 'phase0_' || target_name || '_version_positive_ck';
    EXECUTE format(
      'ALTER TABLE %I.%I DROP CONSTRAINT IF EXISTS %I',
      'iot', target_name, 'iot_' || target_name || '_version_positive_ck'
    );
    EXECUTE format(
      'ALTER TABLE %I.%I DROP CONSTRAINT IF EXISTS %I',
      'iot', target_name, target_name || '_version_positive_ck'
    );
    EXECUTE format(
      'ALTER TABLE %I.%I DROP CONSTRAINT IF EXISTS %I',
      'iot', target_name, fixed_constraint_name
    );
    EXECUTE format(
      'ALTER TABLE %I.%I ADD CONSTRAINT %I CHECK (version > 0)',
      'iot', target_name, fixed_constraint_name
    );
  END LOOP;
END
$$;

-- Preserve legacy calibration facts as explicitly labelled imports. This is
-- not a claim that the source is a current laboratory certificate.
INSERT INTO iot.sensor_calibrations (
  sensor_id, version_no, version_label, parameters, calibrated_by,
  calibrated_at, valid_from, due_at, source_type, evidence_hash
)
SELECT
  sensor.sensor_id,
  1,
  sensor.calibration_version,
  jsonb_build_object('legacy_column_import', true),
  'legacy-001-schema',
  sensor.created_at,
  sensor.created_at,
  sensor.calibration_due_at,
  'LEGACY_IMPORT',
  encode(public.digest(
    sensor.sensor_id::text || ':' || sensor.calibration_version || ':' ||
    coalesce(sensor.calibration_due_at::text, ''),
    'sha256'
  ), 'hex')
FROM iot.sensors AS sensor
WHERE sensor.calibration_version IS NOT NULL
ON CONFLICT (sensor_id, version_label) DO NOTHING;

INSERT INTO iot.metric_definition_versions (
  code, version_no, direction_domain, name, unit, value_type,
  recommended_interval_seconds, display_interval_seconds, valid_min, valid_max,
  allowed_station_types, registry_status, protocol_version, metadata,
  source_document_ref, compatibility_plan, snapshot_hash,
  status, approved_at, effective_at
)
SELECT
  definition.code,
  1,
  CASE
    WHEN definition.code BETWEEN 20000 AND 29999 THEN 'DISPLAY'
    WHEN definition.code BETWEEN 30000 AND 39999 THEN 'CONTROL'
    WHEN definition.code BETWEEN 40000 AND 49999 THEN 'STATION_REPORT'
    WHEN definition.code BETWEEN 60000 AND 69999 THEN 'TERMINAL_REPORT'
  END,
  definition.name,
  definition.unit,
  definition.value_type,
  definition.recommended_interval_seconds,
  definition.display_interval_seconds,
  definition.valid_min,
  definition.valid_max,
  definition.allowed_station_types,
  definition.registry_status,
  definition.protocol_version,
  definition.metadata,
  'pre-004 runtime snapshot; requires source reconciliation',
  'Reconcile runtime values against v2.1 sources before a later semantic change.',
  encode(public.digest(jsonb_build_object(
    'code', definition.code,
    'name', definition.name,
    'unit', definition.unit,
    'value_type', definition.value_type,
    'recommended_interval_seconds', definition.recommended_interval_seconds,
    'display_interval_seconds', definition.display_interval_seconds,
    'valid_min', definition.valid_min,
    'valid_max', definition.valid_max,
    'allowed_station_types', definition.allowed_station_types,
    'registry_status', definition.registry_status,
    'protocol_version', definition.protocol_version,
    'metadata', definition.metadata
  )::text, 'sha256'), 'hex'),
  'EFFECTIVE',
  now(),
  now()
FROM iot.metric_definitions AS definition
WHERE definition.code BETWEEN 20000 AND 49999
   OR definition.code BETWEEN 60000 AND 69999
ON CONFLICT (code, version_no) DO NOTHING;

ALTER TABLE iot.metric_definitions
  ADD COLUMN IF NOT EXISTS current_version_id UUID;
UPDATE iot.metric_definitions AS definition
SET current_version_id = version.version_id
FROM iot.metric_definition_versions AS version
WHERE version.code = definition.code
  AND version.status = 'EFFECTIVE'
  AND definition.current_version_id IS NULL;
ALTER TABLE iot.metric_definitions ALTER COLUMN current_version_id SET NOT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'metric_definitions_current_version_fk'
      AND conrelid = 'iot.metric_definitions'::regclass
  ) THEN
    ALTER TABLE iot.metric_definitions
      ADD CONSTRAINT metric_definitions_current_version_fk
      FOREIGN KEY (current_version_id)
      REFERENCES iot.metric_definition_versions(version_id)
      DEFERRABLE INITIALLY DEFERRED;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'decision_advice_evidence_set_hash_ck'
      AND conrelid = 'iot.decision_advice'::regclass
  ) THEN
    ALTER TABLE iot.decision_advice
      ADD CONSTRAINT decision_advice_evidence_set_hash_ck
      CHECK (evidence_set_hash IS NULL OR evidence_set_hash ~ '^[0-9a-f]{64}$');
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'feeding_plans_evidence_set_hash_ck'
      AND conrelid = 'iot.feeding_plans'::regclass
  ) THEN
    ALTER TABLE iot.feeding_plans
      ADD CONSTRAINT feeding_plans_evidence_set_hash_ck
      CHECK (evidence_set_hash IS NULL OR evidence_set_hash ~ '^[0-9a-f]{64}$');
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'advice_reviews_bound_hashes_ck'
      AND conrelid = 'iot.advice_reviews'::regclass
  ) THEN
    ALTER TABLE iot.advice_reviews
      ADD CONSTRAINT advice_reviews_bound_hashes_ck CHECK (
        (evidence_set_hash IS NULL OR evidence_set_hash ~ '^[0-9a-f]{64}$')
        AND (payload_hash IS NULL OR payload_hash ~ '^[0-9a-f]{64}$')
        AND (scope_hash IS NULL OR scope_hash ~ '^[0-9a-f]{64}$')
        AND (application_result_hash IS NULL
          OR application_result_hash ~ '^[0-9a-f]{64}$')
      );
  END IF;
END
$$;

-- Install triggers only after all referenced tables and added columns exist.
DROP TRIGGER IF EXISTS admin_users_version_guard ON iam.admin_users;
CREATE TRIGGER admin_users_version_guard
  BEFORE UPDATE ON iam.admin_users
  FOR EACH ROW EXECUTE FUNCTION iam.bump_version_and_timestamp();
DROP TRIGGER IF EXISTS change_requests_version_guard ON iam.change_requests;
CREATE TRIGGER change_requests_version_guard
  BEFORE UPDATE ON iam.change_requests
  FOR EACH ROW EXECUTE FUNCTION iam.bump_version_and_timestamp();
DROP TRIGGER IF EXISTS login_events_append_only ON iam.login_events;
CREATE TRIGGER login_events_append_only
  BEFORE UPDATE OR DELETE ON iam.login_events
  FOR EACH ROW EXECUTE FUNCTION iam.reject_append_only_mutation();
DROP TRIGGER IF EXISTS security_audit_events_append_only ON iam.security_audit_events;
CREATE TRIGGER security_audit_events_append_only
  BEFORE UPDATE OR DELETE ON iam.security_audit_events
  FOR EACH ROW EXECUTE FUNCTION iam.reject_append_only_mutation();
DROP TRIGGER IF EXISTS change_request_reviews_append_only ON iam.change_request_reviews;
CREATE TRIGGER change_request_reviews_append_only
  BEFORE UPDATE OR DELETE ON iam.change_request_reviews
  FOR EACH ROW EXECUTE FUNCTION iam.reject_append_only_mutation();
DROP TRIGGER IF EXISTS admin_mfa_credentials_update_guard ON iam.admin_mfa_credentials;
CREATE TRIGGER admin_mfa_credentials_update_guard
  BEFORE UPDATE ON iam.admin_mfa_credentials
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_mfa_credential_update();
DROP TRIGGER IF EXISTS admin_recovery_codes_update_guard ON iam.admin_recovery_codes;
CREATE TRIGGER admin_recovery_codes_update_guard
  BEFORE UPDATE ON iam.admin_recovery_codes
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_recovery_code_update();
DROP TRIGGER IF EXISTS admin_sessions_update_guard ON iam.admin_sessions;
CREATE TRIGGER admin_sessions_update_guard
  BEFORE UPDATE ON iam.admin_sessions
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_session_update();
DROP TRIGGER IF EXISTS user_roles_high_role_mfa_guard ON iam.user_roles;
CREATE TRIGGER user_roles_high_role_mfa_guard
  BEFORE INSERT ON iam.user_roles
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_high_role_mfa();
DROP TRIGGER IF EXISTS change_requests_transition_guard ON iam.change_requests;
CREATE TRIGGER change_requests_transition_guard
  BEFORE INSERT OR UPDATE ON iam.change_requests
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_change_request_transition();
DROP TRIGGER IF EXISTS change_request_reviews_insert_guard ON iam.change_request_reviews;
CREATE TRIGGER change_request_reviews_insert_guard
  BEFORE INSERT ON iam.change_request_reviews
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_change_request_review_insert();

DROP TRIGGER IF EXISTS change_request_applications_append_only
  ON iam.change_request_applications;
CREATE TRIGGER change_request_applications_append_only
  BEFORE UPDATE OR DELETE ON iam.change_request_applications
  FOR EACH ROW EXECUTE FUNCTION iam.reject_append_only_mutation();

CREATE OR REPLACE FUNCTION iam.consume_applied_change_request(
  target_request_id UUID,
  expected_action TEXT,
  expected_object_type TEXT,
  expected_object_id TEXT,
  expected_organization_id UUID,
  expected_station_id UUID,
  expected_base_version BIGINT,
  expected_payload_hash CHAR(64),
  expected_scope_hash CHAR(64),
  expected_evidence_hash CHAR(64),
  expected_applied_actor_id UUID,
  expected_result_hash CHAR(64)
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE
  request_row iam.change_requests%ROWTYPE;
BEGIN
  SELECT * INTO request_row
  FROM iam.change_requests
  WHERE request_id = target_request_id
  FOR UPDATE;
  IF request_row.request_id IS NULL OR request_row.status <> 'APPLIED'
     OR request_row.expires_at <= now()
     OR request_row.action <> expected_action
     OR request_row.object_type <> expected_object_type
     OR request_row.object_id <> expected_object_id
     OR request_row.organization_id IS DISTINCT FROM expected_organization_id
     OR request_row.station_id IS DISTINCT FROM expected_station_id
     OR request_row.base_version IS DISTINCT FROM expected_base_version
     OR request_row.payload_hash <> expected_payload_hash
     OR request_row.scope_hash <> expected_scope_hash
     OR request_row.evidence_hash <> expected_evidence_hash
     OR request_row.applied_by <> expected_applied_actor_id
     OR request_row.intended_applier_id <> expected_applied_actor_id
     OR request_row.application_result_hash <> expected_result_hash THEN
    RAISE EXCEPTION 'applied change request binding does not match operation';
  END IF;

  INSERT INTO iam.change_request_applications (
    request_id, action, object_type, object_id, organization_id, station_id,
    base_version, payload_hash, scope_hash, evidence_hash,
    applied_actor_id, application_result_hash
  ) VALUES (
    request_row.request_id, request_row.action, request_row.object_type,
    request_row.object_id, request_row.organization_id, request_row.station_id,
    request_row.base_version, request_row.payload_hash, request_row.scope_hash,
    request_row.evidence_hash, request_row.applied_by,
    request_row.application_result_hash
  );
EXCEPTION
  WHEN unique_violation THEN
    RAISE EXCEPTION 'applied change request has already been consumed and cannot be reused';
END
$$;

DO $$
DECLARE
  target_name TEXT;
  trigger_name TEXT;
BEGIN
  FOREACH target_name IN ARRAY ARRAY[
    'organizations', 'stations', 'gateways', 'sensors',
    'metric_definitions', 'production_batches', 'inspection_records',
    'alerts', 'decision_advice', 'feeding_plans'
  ] LOOP
    trigger_name := 'phase0_' || target_name || '_version_guard';
    -- Remove names emitted by the rejected search_path-dependent revision.
    EXECUTE format(
      'DROP TRIGGER IF EXISTS %I ON %I.%I',
      'iot_' || target_name || '_version_guard', 'iot', target_name
    );
    EXECUTE format(
      'DROP TRIGGER IF EXISTS %I ON %I.%I',
      target_name || '_version_guard', 'iot', target_name
    );
    EXECUTE format(
      'DROP TRIGGER IF EXISTS %I ON %I.%I',
      trigger_name, 'iot', target_name
    );
    EXECUTE format(
      'CREATE TRIGGER %I BEFORE UPDATE ON %I.%I FOR EACH ROW EXECUTE FUNCTION iot.bump_row_version()',
      trigger_name,
      'iot',
      target_name
    );
  END LOOP;
END
$$;

DROP TRIGGER IF EXISTS observation_events_immutable ON iot.observation_events;
CREATE TRIGGER observation_events_immutable
  BEFORE UPDATE OR DELETE ON iot.observation_events
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS inspection_assets_immutable ON iot.inspection_assets;
CREATE TRIGGER inspection_assets_immutable
  BEFORE UPDATE OR DELETE ON iot.inspection_assets
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS feeding_evidence_snapshots_immutable ON iot.feeding_evidence_snapshots;
CREATE TRIGGER feeding_evidence_snapshots_immutable
  BEFORE UPDATE OR DELETE ON iot.feeding_evidence_snapshots
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS metric_definition_versions_no_delete ON iot.metric_definition_versions;
CREATE TRIGGER metric_definition_versions_no_delete
  BEFORE DELETE ON iot.metric_definition_versions
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS ingest_messages_fact_guard ON iot.ingest_messages;
CREATE TRIGGER ingest_messages_fact_guard
  BEFORE UPDATE ON iot.ingest_messages
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_ingest_fact_immutability();
DROP TRIGGER IF EXISTS ingest_messages_no_delete ON iot.ingest_messages;
CREATE TRIGGER ingest_messages_no_delete
  BEFORE DELETE ON iot.ingest_messages
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_organization_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'INACTIVE' THEN
      RAISE EXCEPTION 'organization initial status must be INACTIVE';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'INACTIVE' AND NEW.status = 'ACTIVE') OR
    (OLD.status = 'ACTIVE' AND NEW.status IN ('SUSPENDED', 'INACTIVE')) OR
    (OLD.status = 'SUSPENDED' AND NEW.status IN ('ACTIVE', 'INACTIVE'))
  ) THEN
    RAISE EXCEPTION 'invalid organization state transition % -> %', OLD.status, NEW.status;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS organizations_state_guard ON iot.organizations;
CREATE TRIGGER organizations_state_guard
  BEFORE INSERT OR UPDATE OF status ON iot.organizations
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_organization_state();

CREATE OR REPLACE FUNCTION iot.enforce_station_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'INACTIVE' THEN
      RAISE EXCEPTION 'station initial status must be INACTIVE';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'INACTIVE' AND NEW.status = 'ACTIVE') OR
    (OLD.status = 'ACTIVE' AND NEW.status IN ('MAINTENANCE', 'INACTIVE')) OR
    (OLD.status = 'MAINTENANCE' AND NEW.status IN ('ACTIVE', 'INACTIVE'))
  ) THEN
    RAISE EXCEPTION 'invalid station state transition % -> %', OLD.status, NEW.status;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS stations_state_guard ON iot.stations;
CREATE TRIGGER stations_state_guard
  BEFORE INSERT OR UPDATE OF status ON iot.stations
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_station_state();

CREATE OR REPLACE FUNCTION iot.enforce_gateway_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.auth_status <> 'PENDING' THEN
    RAISE EXCEPTION 'gateway initial status must be PENDING';
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.auth_status IS DISTINCT FROM OLD.auth_status THEN
    IF OLD.auth_status = 'REVOKED' OR NOT (
      (OLD.auth_status = 'PENDING' AND NEW.auth_status IN ('ACTIVE', 'QUARANTINED', 'REVOKED')) OR
      (OLD.auth_status = 'ACTIVE' AND NEW.auth_status IN ('QUARANTINED', 'REVOKED')) OR
      (OLD.auth_status = 'QUARANTINED' AND NEW.auth_status IN ('ACTIVE', 'REVOKED'))
    ) THEN
      RAISE EXCEPTION 'invalid gateway state transition % -> %', OLD.auth_status, NEW.auth_status;
    END IF;
  END IF;
  IF NEW.auth_status = 'ACTIVE' AND (
    NEW.serial_no IS NULL OR btrim(NEW.serial_no) = ''
    OR NOT EXISTS (
      SELECT 1 FROM iot.stations AS station
      WHERE station.station_id = NEW.station_id AND station.status = 'ACTIVE'
    )
    OR NOT EXISTS (
      SELECT 1 FROM iot.gateway_credentials AS credential
      WHERE credential.gateway_id = NEW.gateway_id
        AND credential.revoked_at IS NULL
        AND credential.valid_from <= now()
        AND (credential.valid_until IS NULL OR credential.valid_until > now())
    )
  ) THEN
    RAISE EXCEPTION 'ACTIVE gateway requires active station, serial number, and valid credential';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS gateways_state_guard ON iot.gateways;
CREATE TRIGGER gateways_state_guard
  BEFORE INSERT OR UPDATE OF auth_status, serial_no, station_id ON iot.gateways
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_gateway_state();

CREATE OR REPLACE FUNCTION iot.enforce_sensor_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.status <> 'INACTIVE' THEN
    RAISE EXCEPTION 'sensor initial status must be INACTIVE';
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'INACTIVE' AND NEW.status = 'ACTIVE') OR
    (OLD.status = 'ACTIVE' AND NEW.status IN ('INACTIVE', 'CALIBRATION_DUE', 'FAULT')) OR
    (OLD.status IN ('CALIBRATION_DUE', 'FAULT') AND NEW.status IN ('ACTIVE', 'INACTIVE'))
  ) THEN
    RAISE EXCEPTION 'invalid sensor state transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.sensor_calibrations AS calibration
    WHERE calibration.sensor_id = NEW.sensor_id
      AND calibration.revoked_at IS NULL
      AND calibration.source_type <> 'LEGACY_IMPORT'
      AND calibration.calibration_purpose = 'SENSOR_MEASUREMENT'
      AND calibration.quality_status = 'VERIFIED'
      AND calibration.valid_from <= now()
      AND calibration.due_at > now()
  ) THEN
    RAISE EXCEPTION 'ACTIVE sensor requires a current calibration version';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS sensors_state_guard ON iot.sensors;
CREATE TRIGGER sensors_state_guard
  BEFORE INSERT OR UPDATE OF status, gateway_id, metric_code ON iot.sensors
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_sensor_state();

CREATE OR REPLACE FUNCTION iot.enforce_batch_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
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

DROP TRIGGER IF EXISTS production_batches_state_guard ON iot.production_batches;
CREATE TRIGGER production_batches_state_guard
  BEFORE INSERT OR UPDATE ON iot.production_batches
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_batch_state();

CREATE OR REPLACE FUNCTION iot.enforce_inspection_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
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
  IF NEW.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE')
     AND (
       NEW.result IS NULL OR NEW.reported_at IS NULL
       OR NEW.finalized_by IS NULL OR NEW.finalization_change_request_id IS NULL
       OR NOT EXISTS (
         SELECT 1 FROM iam.change_requests AS request
         WHERE request.request_id = NEW.finalization_change_request_id
           AND request.status = 'APPLIED'
           AND request.action = 'inspection:finalize'
           AND request.applied_by = NEW.finalized_by
       )
     ) THEN
    RAISE EXCEPTION 'final inspection requires result, report time, and applied finalization request';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS inspection_records_state_guard ON iot.inspection_records;
CREATE TRIGGER inspection_records_state_guard
  BEFORE INSERT OR UPDATE ON iot.inspection_records
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_inspection_state();

-- v1 never physically deletes these identities or their historical scope.
DROP TRIGGER IF EXISTS organizations_no_delete ON iot.organizations;
CREATE TRIGGER organizations_no_delete BEFORE DELETE ON iot.organizations
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS stations_no_delete ON iot.stations;
CREATE TRIGGER stations_no_delete BEFORE DELETE ON iot.stations
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS gateways_no_delete ON iot.gateways;
CREATE TRIGGER gateways_no_delete BEFORE DELETE ON iot.gateways
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS sensors_no_delete ON iot.sensors;
CREATE TRIGGER sensors_no_delete BEFORE DELETE ON iot.sensors
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS production_batches_no_delete ON iot.production_batches;
CREATE TRIGGER production_batches_no_delete BEFORE DELETE ON iot.production_batches
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();
DROP TRIGGER IF EXISTS inspection_records_no_delete ON iot.inspection_records;
CREATE TRIGGER inspection_records_no_delete BEFORE DELETE ON iot.inspection_records
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_gateway_credential_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.gateway_id IS DISTINCT FROM OLD.gateway_id
     OR NEW.version_no IS DISTINCT FROM OLD.version_no
     OR NEW.credential_hash IS DISTINCT FROM OLD.credential_hash
     OR NEW.hash_key_version IS DISTINCT FROM OLD.hash_key_version
     OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
     OR NEW.valid_until IS DISTINCT FROM OLD.valid_until
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'gateway credential version and hash are immutable';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'revoked gateway credential is immutable';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS gateway_credentials_update_guard ON iot.gateway_credentials;
CREATE TRIGGER gateway_credentials_update_guard
  BEFORE UPDATE ON iot.gateway_credentials
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_gateway_credential_update();
DROP TRIGGER IF EXISTS gateway_credentials_no_delete ON iot.gateway_credentials;
CREATE TRIGGER gateway_credentials_no_delete
  BEFORE DELETE ON iot.gateway_credentials
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_sensor_calibration_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.source_type = 'LEGACY_IMPORT' THEN
      IF NEW.quality_status <> 'UNVERIFIED'
         OR NEW.calibration_purpose <> 'SENSOR_MEASUREMENT'
         OR NEW.change_request_id IS NOT NULL THEN
        RAISE EXCEPTION 'LEGACY_IMPORT calibration must remain unverified historical evidence';
      END IF;
    ELSE
      IF NEW.quality_status <> 'VERIFIED' OR NEW.due_at IS NULL
         OR NEW.change_request_id IS NULL THEN
        RAISE EXCEPTION 'production calibration requires VERIFIED quality, explicit expiry, and change request';
      END IF;
      IF NEW.calibration_purpose = 'FEEDER_DURATION_TO_KG' AND (
        jsonb_typeof(NEW.parameters -> 'kg_per_second') <> 'number'
        OR (NEW.parameters ->> 'kg_per_second')::numeric <= 0
      ) THEN
        RAISE EXCEPTION 'feeder calibration requires positive kg_per_second';
      END IF;
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.sensor_id IS DISTINCT FROM OLD.sensor_id
     OR NEW.version_no IS DISTINCT FROM OLD.version_no
     OR NEW.version_label IS DISTINCT FROM OLD.version_label
     OR NEW.parameters IS DISTINCT FROM OLD.parameters
     OR NEW.certificate_asset_id IS DISTINCT FROM OLD.certificate_asset_id
     OR NEW.calibrated_by IS DISTINCT FROM OLD.calibrated_by
     OR NEW.calibrated_at IS DISTINCT FROM OLD.calibrated_at
     OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
     OR NEW.due_at IS DISTINCT FROM OLD.due_at
     OR NEW.source_type IS DISTINCT FROM OLD.source_type
     OR NEW.calibration_purpose IS DISTINCT FROM OLD.calibration_purpose
     OR NEW.quality_status IS DISTINCT FROM OLD.quality_status
     OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'sensor calibration evidence is immutable';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'revoked sensor calibration is immutable';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS sensor_calibrations_update_guard ON iot.sensor_calibrations;
CREATE TRIGGER sensor_calibrations_update_guard
  BEFORE INSERT OR UPDATE ON iot.sensor_calibrations
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_sensor_calibration_update();
DROP TRIGGER IF EXISTS sensor_calibrations_no_delete ON iot.sensor_calibrations;
CREATE TRIGGER sensor_calibrations_no_delete
  BEFORE DELETE ON iot.sensor_calibrations
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_inspection_revision_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PENDING_REVIEW' THEN
      RAISE EXCEPTION 'inspection revision must start PENDING_REVIEW';
    END IF;
    IF NOT EXISTS (
      SELECT 1
      FROM iot.inspection_records AS original
      JOIN iot.inspection_records AS replacement
        ON replacement.inspection_id = NEW.replacement_inspection_id
      WHERE original.inspection_id = NEW.original_inspection_id
        AND original.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE')
        AND replacement.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE')
        AND replacement.batch_id = original.batch_id
        AND replacement.inspection_type = original.inspection_type
    ) THEN
      RAISE EXCEPTION 'inspection revision must link finalized records of the same batch and type';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.original_inspection_id IS DISTINCT FROM OLD.original_inspection_id
     OR NEW.replacement_inspection_id IS DISTINCT FROM OLD.replacement_inspection_id
     OR NEW.supersedes_revision_id IS DISTINCT FROM OLD.supersedes_revision_id
     OR NEW.reason IS DISTINCT FROM OLD.reason
     OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
     OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
     OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'inspection revision content is immutable';
  END IF;
  IF OLD.status <> 'PENDING_REVIEW' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal inspection revision is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status
     AND NOT (OLD.status = 'PENDING_REVIEW'
       AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED')) THEN
    RAISE EXCEPTION 'invalid inspection revision transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status = 'APPROVED' AND (
    NEW.approved_by IS NULL OR NEW.reviewed_at IS NULL
    OR NEW.approved_by = NEW.submitted_by
  ) THEN
    RAISE EXCEPTION 'approved inspection revision requires independent reviewer';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS inspection_revisions_state_guard ON iot.inspection_revisions;
CREATE TRIGGER inspection_revisions_state_guard
  BEFORE INSERT OR UPDATE ON iot.inspection_revisions
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_inspection_revision_state();
DROP TRIGGER IF EXISTS inspection_revisions_no_delete ON iot.inspection_revisions;
CREATE TRIGGER inspection_revisions_no_delete
  BEFORE DELETE ON iot.inspection_revisions
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_metric_version_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    RETURN NEW;
  END IF;
  IF NEW.code IS DISTINCT FROM OLD.code
     OR NEW.version_no IS DISTINCT FROM OLD.version_no
     OR NEW.direction_domain IS DISTINCT FROM OLD.direction_domain
     OR NEW.name IS DISTINCT FROM OLD.name
     OR NEW.unit IS DISTINCT FROM OLD.unit
     OR NEW.value_type IS DISTINCT FROM OLD.value_type
     OR NEW.recommended_interval_seconds IS DISTINCT FROM OLD.recommended_interval_seconds
     OR NEW.display_interval_seconds IS DISTINCT FROM OLD.display_interval_seconds
     OR NEW.valid_min IS DISTINCT FROM OLD.valid_min
     OR NEW.valid_max IS DISTINCT FROM OLD.valid_max
     OR NEW.allowed_station_types IS DISTINCT FROM OLD.allowed_station_types
     OR NEW.registry_status IS DISTINCT FROM OLD.registry_status
     OR NEW.protocol_version IS DISTINCT FROM OLD.protocol_version
     OR NEW.metadata IS DISTINCT FROM OLD.metadata
     OR NEW.source_document_ref IS DISTINCT FROM OLD.source_document_ref
     OR NEW.compatibility_plan IS DISTINCT FROM OLD.compatibility_plan
     OR NEW.snapshot_hash IS DISTINCT FROM OLD.snapshot_hash
     OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'metric definition version snapshot is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'DRAFT' AND NEW.status IN ('APPROVED', 'REJECTED')) OR
    (OLD.status = 'APPROVED' AND NEW.status IN ('EFFECTIVE', 'REJECTED')) OR
    (OLD.status = 'EFFECTIVE' AND NEW.status = 'SUPERSEDED')
  ) THEN
    RAISE EXCEPTION 'invalid metric version transition % -> %', OLD.status, NEW.status;
  END IF;
  IF OLD.status IN ('REJECTED', 'SUPERSEDED') AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal metric version is immutable';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS metric_definition_versions_state_guard ON iot.metric_definition_versions;
CREATE TRIGGER metric_definition_versions_state_guard
  BEFORE UPDATE ON iot.metric_definition_versions
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_metric_version_state();

CREATE OR REPLACE FUNCTION iot.enforce_metric_current_version()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM iot.metric_definition_versions AS version
    WHERE version.version_id = NEW.current_version_id
      AND version.code = NEW.code
      AND version.status = 'EFFECTIVE'
      AND version.name = NEW.name
      AND version.unit IS NOT DISTINCT FROM NEW.unit
      AND version.value_type = NEW.value_type
      AND version.recommended_interval_seconds
        IS NOT DISTINCT FROM NEW.recommended_interval_seconds
      AND version.display_interval_seconds
        IS NOT DISTINCT FROM NEW.display_interval_seconds
      AND version.valid_min IS NOT DISTINCT FROM NEW.valid_min
      AND version.valid_max IS NOT DISTINCT FROM NEW.valid_max
      AND version.allowed_station_types = NEW.allowed_station_types
      AND version.registry_status = NEW.registry_status
      AND version.protocol_version = NEW.protocol_version
      AND version.metadata = NEW.metadata
  ) THEN
    RAISE EXCEPTION 'metric current row must match its EFFECTIVE immutable version';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS metric_definitions_current_version_guard ON iot.metric_definitions;
CREATE TRIGGER metric_definitions_current_version_guard
  BEFORE INSERT OR UPDATE ON iot.metric_definitions
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_metric_current_version();

CREATE OR REPLACE FUNCTION iot.enforce_telemetry_correction_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  actual_station UUID;
  actual_metric INTEGER;
  actual_observed_at TIMESTAMPTZ;
  actual_ingest UUID;
  actual_batch UUID;
  parent_row iot.telemetry_corrections%ROWTYPE;
BEGIN
  IF TG_OP = 'INSERT' AND NEW.status <> 'PENDING_REVIEW' THEN
    RAISE EXCEPTION 'telemetry correction must start PENDING_REVIEW';
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF NEW.station_id IS DISTINCT FROM OLD.station_id
       OR NEW.sensor_id IS DISTINCT FROM OLD.sensor_id
       OR NEW.metric_code IS DISTINCT FROM OLD.metric_code
       OR NEW.observed_at IS DISTINCT FROM OLD.observed_at
       OR NEW.ingest_message_id IS DISTINCT FROM OLD.ingest_message_id
       OR NEW.observation_event_id IS DISTINCT FROM OLD.observation_event_id
       OR NEW.original_trace_id IS DISTINCT FROM OLD.original_trace_id
       OR NEW.correction_type IS DISTINCT FROM OLD.correction_type
       OR NEW.operation IS DISTINCT FROM OLD.operation
       OR NEW.replacement_quality IS DISTINCT FROM OLD.replacement_quality
       OR NEW.corrected_value IS DISTINCT FROM OLD.corrected_value
       OR NEW.reason IS DISTINCT FROM OLD.reason
       OR NEW.evidence_asset_id IS DISTINCT FROM OLD.evidence_asset_id
       OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
       OR NEW.supersedes_correction_id IS DISTINCT FROM OLD.supersedes_correction_id
       OR NEW.revokes_correction_id IS DISTINCT FROM OLD.revokes_correction_id
       OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
       OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
      RAISE EXCEPTION 'telemetry correction content and target are immutable';
    END IF;
    IF OLD.status <> 'PENDING_REVIEW' AND NEW IS DISTINCT FROM OLD THEN
      RAISE EXCEPTION 'reviewed telemetry correction is immutable';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status
       AND NOT (OLD.status = 'PENDING_REVIEW'
         AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED')) THEN
      RAISE EXCEPTION 'invalid telemetry correction transition % -> %', OLD.status, NEW.status;
    END IF;
  END IF;

  IF NEW.observation_event_id IS NOT NULL THEN
    SELECT event.station_id, event.metric_code, event.observed_at,
           event.ingest_message_id, event.batch_id
    INTO actual_station, actual_metric, actual_observed_at, actual_ingest, actual_batch
    FROM iot.observation_events AS event
    WHERE event.event_id = NEW.observation_event_id;
    IF actual_station IS DISTINCT FROM NEW.station_id
       OR actual_metric IS DISTINCT FROM NEW.metric_code
       OR actual_observed_at IS DISTINCT FROM NEW.observed_at
       OR (NEW.ingest_message_id IS NOT NULL AND actual_ingest <> NEW.ingest_message_id) THEN
      RAISE EXCEPTION 'telemetry correction target does not match observation fact';
    END IF;
  ELSE
    SELECT gateway.station_id, message.metric_code, message.message_id
    INTO actual_station, actual_metric, actual_ingest
    FROM iot.ingest_messages AS message
    JOIN iot.gateways AS gateway ON gateway.gateway_id = message.gateway_id
    WHERE message.message_id = NEW.ingest_message_id;
    IF actual_station IS DISTINCT FROM NEW.station_id
       OR actual_metric IS DISTINCT FROM NEW.metric_code THEN
      RAISE EXCEPTION 'telemetry correction target does not match ingest fact';
    END IF;
  END IF;

  IF NEW.status = 'APPROVED' THEN
    IF NEW.approved_by IS NULL OR NEW.reviewed_at IS NULL
       OR NEW.approved_by = NEW.submitted_by THEN
      RAISE EXCEPTION 'approved telemetry correction requires independent reviewer';
    END IF;
    PERFORM iot.lock_feeding_scope(NEW.station_id, actual_batch);
    PERFORM pg_advisory_xact_lock(hashtextextended(
      coalesce(NEW.observation_event_id::text, NEW.ingest_message_id::text)
      || ':' || NEW.correction_type,
      0
    ));
    IF NEW.supersedes_correction_id IS NOT NULL OR NEW.revokes_correction_id IS NOT NULL THEN
      SELECT * INTO parent_row
      FROM iot.telemetry_corrections
      WHERE correction_id = coalesce(NEW.supersedes_correction_id, NEW.revokes_correction_id)
      FOR UPDATE;
      IF parent_row.status <> 'APPROVED'
         OR parent_row.station_id <> NEW.station_id
         OR parent_row.metric_code <> NEW.metric_code
         OR parent_row.observation_event_id IS DISTINCT FROM NEW.observation_event_id
         OR parent_row.ingest_message_id IS DISTINCT FROM NEW.ingest_message_id
         OR parent_row.correction_type <> NEW.correction_type THEN
        RAISE EXCEPTION 'correction chain must extend the matching approved fact';
      END IF;
      IF EXISTS (
        SELECT 1 FROM iot.telemetry_corrections AS child
        WHERE child.status = 'APPROVED'
          AND (child.supersedes_correction_id = parent_row.correction_id
            OR child.revokes_correction_id = parent_row.correction_id)
          AND child.correction_id <> NEW.correction_id
      ) THEN
        RAISE EXCEPTION 'approved correction chain cannot fork';
      END IF;
    ELSIF EXISTS (
      SELECT 1 FROM iot.telemetry_corrections AS existing
      WHERE existing.status = 'APPROVED'
        AND existing.correction_id <> NEW.correction_id
        AND existing.observation_event_id IS NOT DISTINCT FROM NEW.observation_event_id
        AND existing.ingest_message_id IS NOT DISTINCT FROM NEW.ingest_message_id
        AND existing.correction_type = NEW.correction_type
        AND NOT EXISTS (
          SELECT 1 FROM iot.telemetry_corrections AS child
          WHERE child.status = 'APPROVED'
            AND (child.supersedes_correction_id = existing.correction_id
              OR child.revokes_correction_id = existing.correction_id)
        )
    ) THEN
      RAISE EXCEPTION 'new approved correction must extend the current leaf';
    END IF;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS telemetry_corrections_state_guard ON iot.telemetry_corrections;
CREATE TRIGGER telemetry_corrections_state_guard
  BEFORE INSERT OR UPDATE ON iot.telemetry_corrections
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_telemetry_correction_state();
DROP TRIGGER IF EXISTS telemetry_corrections_no_delete ON iot.telemetry_corrections;
CREATE TRIGGER telemetry_corrections_no_delete
  BEFORE DELETE ON iot.telemetry_corrections
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.observation_has_blocking_correction(
  target_observation_event_id UUID
)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SET search_path = pg_catalog, iot
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM iot.telemetry_corrections AS correction
    WHERE correction.observation_event_id = target_observation_event_id
      AND correction.status = 'APPROVED'
      AND correction.operation = 'APPLY'
      AND (
        correction.correction_type = 'INVALIDATE'
        OR (
          correction.correction_type = 'RECLASSIFY_QUALITY'
          AND correction.replacement_quality IN ('SUSPECT', 'BAD', 'MISSING')
        )
      )
      AND NOT EXISTS (
        SELECT 1 FROM iot.telemetry_corrections AS child
        WHERE child.status = 'APPROVED'
          AND (
            child.supersedes_correction_id = correction.correction_id
            OR child.revokes_correction_id = correction.correction_id
          )
      )
  )
$$;

CREATE OR REPLACE FUNCTION iot.advice_has_required_evidence(
  target_advice_id VARCHAR,
  target_advice_type VARCHAR
)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SET search_path = pg_catalog, iot
AS $$
  SELECT CASE target_advice_type
    WHEN 'WATER_QUALITY' THEN EXISTS (
      SELECT 1 FROM iot.decision_evidence_items AS item
      JOIN iot.observation_events AS event
        ON event.event_id = item.observation_event_id
      WHERE item.advice_id = target_advice_id
        AND event.metric_code BETWEEN 41200 AND 41299
    )
    WHEN 'DISEASE' THEN EXISTS (
      SELECT 1 FROM iot.decision_evidence_items AS item
      JOIN iot.inspection_records AS inspection
        ON inspection.inspection_id = item.inspection_id
      WHERE item.advice_id = target_advice_id
        AND inspection.inspection_type IN (
          'VIRUS_BACTERIA', 'ANTIBIOTIC_FREE', 'DRUG_RESIDUE'
        )
    )
    WHEN 'CROP' THEN EXISTS (
      SELECT 1 FROM iot.decision_evidence_items AS item
      JOIN iot.observation_events AS event
        ON event.event_id = item.observation_event_id
      WHERE item.advice_id = target_advice_id
        AND (event.metric_code BETWEEN 41100 AND 41199
          OR event.metric_code BETWEEN 41300 AND 41399)
    )
    WHEN 'FEEDING' THEN (
      SELECT count(DISTINCT event.metric_code) = 3
      FROM iot.decision_evidence_items AS item
      JOIN iot.observation_events AS event
        ON event.event_id = item.observation_event_id
      WHERE item.advice_id = target_advice_id
        AND event.metric_code IN (42402, 42403, 42404)
    ) AND EXISTS (
      SELECT 1 FROM iot.decision_evidence_items AS item
      JOIN iot.observation_events AS event
        ON event.event_id = item.observation_event_id
      WHERE item.advice_id = target_advice_id
        AND event.metric_code BETWEEN 41200 AND 41299
    )
    WHEN 'RISK' THEN (
      SELECT count(DISTINCT item.evidence_type) >= 2
      FROM iot.decision_evidence_items AS item
      WHERE item.advice_id = target_advice_id
    )
    WHEN 'CREDIT_EVIDENCE' THEN EXISTS (
      SELECT 1 FROM iot.decision_evidence_items
      WHERE advice_id = target_advice_id AND evidence_type = 'BATCH'
    ) AND EXISTS (
      SELECT 1 FROM iot.decision_evidence_items AS item
      JOIN iot.inspection_records AS inspection
        ON inspection.inspection_id = item.inspection_id
      WHERE item.advice_id = target_advice_id
        AND inspection.result_status = 'PASS'
    )
    ELSE false
  END
$$;

CREATE OR REPLACE FUNCTION iot.compute_decision_evidence_set_hash(target_advice_id VARCHAR)
RETURNS CHAR(64)
LANGUAGE SQL
STABLE
SET search_path = pg_catalog, iot
AS $$
  SELECT encode(public.digest(coalesce(string_agg(
    item.evidence_item_id::text || ':' || item.snapshot_hash,
    '|' ORDER BY item.evidence_item_id
  ), ''), 'sha256'), 'hex')::char(64)
  FROM iot.decision_evidence_items AS item
  WHERE item.advice_id = target_advice_id
$$;

CREATE OR REPLACE FUNCTION iot.compute_advice_review_payload_hash(
  target_advice_id VARCHAR,
  target_decision VARCHAR,
  target_comment TEXT,
  target_reviewer_user_id UUID
)
RETURNS CHAR(64)
LANGUAGE SQL
IMMUTABLE
SET search_path = pg_catalog
AS $$
  SELECT encode(public.digest(jsonb_build_object(
    'advice_id', target_advice_id,
    'decision', target_decision,
    'comment', target_comment,
    'reviewer_user_id', target_reviewer_user_id
  )::text, 'sha256'), 'hex')::char(64)
$$;

CREATE OR REPLACE FUNCTION iot.compute_advice_review_scope_hash(
  target_organization_id UUID,
  target_station_id UUID
)
RETURNS CHAR(64)
LANGUAGE SQL
IMMUTABLE
SET search_path = pg_catalog
AS $$
  SELECT encode(public.digest(jsonb_build_object(
    'organization_id', target_organization_id,
    'station_id', target_station_id
  )::text, 'sha256'), 'hex')::char(64)
$$;

CREATE OR REPLACE FUNCTION iot.compute_advice_review_result_hash(
  target_advice_id VARCHAR,
  target_decision VARCHAR,
  target_evidence_set_hash CHAR(64),
  target_reviewer_user_id UUID
)
RETURNS CHAR(64)
LANGUAGE SQL
IMMUTABLE
SET search_path = pg_catalog
AS $$
  SELECT encode(public.digest(jsonb_build_object(
    'advice_id', target_advice_id,
    'review_status', target_decision,
    'evidence_set_hash', target_evidence_set_hash,
    'reviewer_user_id', target_reviewer_user_id
  )::text, 'sha256'), 'hex')::char(64)
$$;

CREATE OR REPLACE FUNCTION iot.enforce_advice_review_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot, iam
AS $$
DECLARE
  actual_organization_id UUID;
  actual_station_id UUID;
  actual_base_version BIGINT;
  actual_generated_by_user_id UUID;
  actual_evidence_set_hash CHAR(64);
  expected_payload_hash CHAR(64);
  expected_scope_hash CHAR(64);
  expected_result_hash CHAR(64);
  request_row iam.change_requests%ROWTYPE;
BEGIN
  IF NEW.reviewer_user_id IS NULL OR NEW.change_request_id IS NULL THEN
    RAISE EXCEPTION 'AI review requires IAM reviewer and exact change request';
  END IF;
  SELECT station.organization_id, advice.station_id, advice.version,
         advice.generated_by_user_id
  INTO actual_organization_id, actual_station_id, actual_base_version,
       actual_generated_by_user_id
  FROM iot.decision_advice AS advice
  JOIN iot.stations AS station ON station.station_id = advice.station_id
  WHERE advice.advice_id = NEW.advice_id
    AND advice.review_status = 'PENDING_REVIEW'
  FOR UPDATE OF advice;
  IF actual_station_id IS NULL THEN
    RAISE EXCEPTION 'AI review requires pending advice in a real station scope';
  END IF;
  IF actual_generated_by_user_id = NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'AI advice generator cannot review own advice';
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM iam.admin_users AS reviewer
    WHERE reviewer.user_id = NEW.reviewer_user_id
      AND reviewer.status = 'ACTIVE'
      AND reviewer.mfa_status = 'ENROLLED'
      AND EXISTS (
        SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id = reviewer.user_id
          AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL
      )
      AND EXISTS (
        SELECT 1
        FROM iam.user_roles AS binding
        JOIN iam.roles AS role ON role.role_id = binding.role_id
        WHERE binding.user_id = reviewer.user_id
          AND role.role_code = 'REVIEWER' AND role.status = 'ACTIVE'
          AND binding.valid_from <= now()
          AND (binding.valid_until IS NULL OR binding.valid_until > now())
      )
      AND EXISTS (
        SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id = reviewer.user_id
          AND scope.organization_id = actual_organization_id
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now())
      )
      AND EXISTS (
        SELECT 1 FROM iam.user_station_scopes AS scope
        WHERE scope.user_id = reviewer.user_id
          AND scope.station_id = actual_station_id
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now())
      )
  ) THEN
    RAISE EXCEPTION 'AI reviewer lacks active MFA, REVIEWER role, or exact organization/station scope';
  END IF;

  actual_evidence_set_hash := iot.compute_decision_evidence_set_hash(NEW.advice_id);
  expected_payload_hash := iot.compute_advice_review_payload_hash(
    NEW.advice_id, NEW.decision, NEW.comment, NEW.reviewer_user_id
  );
  expected_scope_hash := iot.compute_advice_review_scope_hash(
    actual_organization_id, actual_station_id
  );
  expected_result_hash := iot.compute_advice_review_result_hash(
    NEW.advice_id, NEW.decision, actual_evidence_set_hash, NEW.reviewer_user_id
  );
  SELECT * INTO request_row
  FROM iam.change_requests
  WHERE request_id = NEW.change_request_id
  FOR UPDATE;
  IF request_row.status <> 'APPROVED'
     OR request_row.action <> 'advice:review'
     OR request_row.object_type <> 'decision_advice'
     OR request_row.object_id <> NEW.advice_id
     OR request_row.organization_id IS DISTINCT FROM actual_organization_id
     OR request_row.station_id IS DISTINCT FROM actual_station_id
     OR request_row.base_version IS DISTINCT FROM actual_base_version
     OR request_row.payload_hash <> expected_payload_hash
     OR request_row.scope_hash <> expected_scope_hash
     OR request_row.evidence_hash <> actual_evidence_set_hash
     OR request_row.plan_hash IS NOT NULL
     OR request_row.intended_applier_id <> NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'AI review change request does not exactly bind review, scope, version, evidence, and actor';
  END IF;
  NEW.reviewer := NEW.reviewer_user_id::text;
  NEW.organization_id := actual_organization_id;
  NEW.station_id := actual_station_id;
  NEW.base_version := actual_base_version;
  NEW.evidence_set_hash := actual_evidence_set_hash;
  NEW.payload_hash := expected_payload_hash;
  NEW.scope_hash := expected_scope_hash;
  NEW.application_result_hash := expected_result_hash;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS advice_reviews_insert_guard ON iot.advice_reviews;
CREATE TRIGGER advice_reviews_insert_guard
  BEFORE INSERT ON iot.advice_reviews
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_advice_review_insert();

CREATE OR REPLACE FUNCTION iot.enforce_decision_evidence_item()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  advice_station UUID;
  advice_status TEXT;
  actual_station UUID;
  actual_source TEXT;
  actual_quality TEXT;
  actual_observed_at TIMESTAMPTZ;
  actual_ingest UUID;
BEGIN
  SELECT station_id, review_status
  INTO advice_station, advice_status
  FROM iot.decision_advice
  WHERE advice_id = coalesce(NEW.advice_id, OLD.advice_id)
  FOR UPDATE;
  IF advice_status <> 'PENDING_REVIEW' THEN
    RAISE EXCEPTION 'decision evidence set is frozen after review';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    RAISE EXCEPTION 'decision evidence items are immutable; replace while PENDING_REVIEW';
  END IF;

  CASE NEW.evidence_type
    WHEN 'OBSERVATION' THEN
      SELECT event.station_id, event.source_type, event.quality,
             event.observed_at, event.ingest_message_id
      INTO actual_station, actual_source, actual_quality,
           actual_observed_at, actual_ingest
      FROM iot.observation_events AS event
      WHERE event.event_id = NEW.observation_event_id;
      IF actual_station IS DISTINCT FROM advice_station
         OR actual_ingest IS DISTINCT FROM NEW.ingest_message_id
         OR actual_source IS DISTINCT FROM NEW.source_type
         OR actual_quality IS DISTINCT FROM NEW.quality
         OR actual_observed_at IS DISTINCT FROM NEW.observed_at THEN
        RAISE EXCEPTION 'typed observation evidence does not match immutable fact';
      END IF;
    WHEN 'INSPECTION' THEN
      SELECT batch.station_id, 'LAB', 'GOOD',
             coalesce(inspection.reported_at, inspection.sampled_at)
      INTO actual_station, actual_source, actual_quality, actual_observed_at
      FROM iot.inspection_records AS inspection
      JOIN iot.production_batches AS batch ON batch.batch_id = inspection.batch_id
      WHERE inspection.inspection_id = NEW.inspection_id
        AND inspection.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE');
      IF actual_station IS DISTINCT FROM advice_station
         OR actual_source IS DISTINCT FROM NEW.source_type
         OR actual_quality IS DISTINCT FROM NEW.quality
         OR actual_observed_at IS DISTINCT FROM NEW.observed_at THEN
        RAISE EXCEPTION 'typed inspection evidence does not match finalized fact';
      END IF;
    WHEN 'CALIBRATION' THEN
      SELECT gateway.station_id, calibration.source_type,
             'GOOD', calibration.calibrated_at
      INTO actual_station, actual_source, actual_quality, actual_observed_at
      FROM iot.sensor_calibrations AS calibration
      JOIN iot.sensors AS sensor ON sensor.sensor_id = calibration.sensor_id
      JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
      WHERE calibration.calibration_id = NEW.calibration_id
        AND calibration.revoked_at IS NULL;
      IF actual_source = 'LEGACY_IMPORT' THEN
        actual_source := 'MANUAL';
      END IF;
      IF actual_station IS DISTINCT FROM advice_station
         OR actual_source IS DISTINCT FROM NEW.source_type
         OR actual_quality IS DISTINCT FROM NEW.quality
         OR actual_observed_at IS DISTINCT FROM NEW.observed_at THEN
        RAISE EXCEPTION 'typed calibration evidence does not match calibration version';
      END IF;
      IF NOT EXISTS (
        SELECT 1
        FROM iot.sensor_calibrations AS calibration
        JOIN iot.sensors AS sensor ON sensor.sensor_id = calibration.sensor_id
        JOIN iot.decision_evidence_items AS observation_item
          ON observation_item.advice_id = NEW.advice_id
         AND observation_item.evidence_type = 'OBSERVATION'
        JOIN iot.observation_events AS event
          ON event.event_id = observation_item.observation_event_id
        JOIN iot.ingest_messages AS message
          ON message.message_id = event.ingest_message_id
        WHERE calibration.calibration_id = NEW.calibration_id
          AND sensor.gateway_id = message.gateway_id
          AND sensor.metric_code = event.metric_code
          AND calibration.valid_from <= event.observed_at
          AND (calibration.due_at IS NULL OR calibration.due_at > event.observed_at)
      ) THEN
        RAISE EXCEPTION 'calibration evidence must match the observation sensor gateway and metric';
      END IF;
    WHEN 'BATCH' THEN
      SELECT batch.station_id, 'MANUAL', 'GOOD', batch.created_at
      INTO actual_station, actual_source, actual_quality, actual_observed_at
      FROM iot.production_batches AS batch
      WHERE batch.batch_id = NEW.batch_id;
      IF actual_station IS DISTINCT FROM advice_station
         OR actual_source IS DISTINCT FROM NEW.source_type
         OR actual_quality IS DISTINCT FROM NEW.quality
         OR actual_observed_at IS DISTINCT FROM NEW.observed_at THEN
        RAISE EXCEPTION 'typed batch evidence does not match batch fact';
      END IF;
  END CASE;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS decision_evidence_items_guard ON iot.decision_evidence_items;
CREATE TRIGGER decision_evidence_items_guard
  BEFORE INSERT OR UPDATE OR DELETE ON iot.decision_evidence_items
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_decision_evidence_item();

DROP TRIGGER IF EXISTS legacy_decision_evidence_immutable ON iot.decision_evidence;
CREATE TRIGGER legacy_decision_evidence_immutable
  BEFORE UPDATE OR DELETE ON iot.decision_evidence
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_advice_feedback_event()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM iot.decision_advice AS advice
    WHERE advice.advice_id = NEW.advice_id
      AND advice.review_status IN ('APPROVED', 'REJECTED', 'EXPIRED')
  ) THEN
    RAISE EXCEPTION 'feedback may only append to reviewed advice';
  END IF;
  NEW.feedback_hash := encode(public.digest(jsonb_build_object(
    'advice_id', NEW.advice_id,
    'actor_user_id', NEW.actor_user_id,
    'feedback', NEW.feedback,
    'created_at', NEW.created_at
  )::text, 'sha256'), 'hex');
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS advice_feedback_events_insert_guard ON iot.advice_feedback_events;
CREATE TRIGGER advice_feedback_events_insert_guard
  BEFORE INSERT ON iot.advice_feedback_events
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_advice_feedback_event();
DROP TRIGGER IF EXISTS advice_feedback_events_append_only ON iot.advice_feedback_events;
CREATE TRIGGER advice_feedback_events_append_only
  BEFORE UPDATE OR DELETE ON iot.advice_feedback_events
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_advice_review_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  computed_evidence_hash CHAR(64);
  bound_review RECORD;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.review_status <> 'PENDING_REVIEW' THEN
      RAISE EXCEPTION 'decision advice initial status must be PENDING_REVIEW';
    END IF;
    IF NEW.action_status <> 'NONE' THEN
      RAISE EXCEPTION 'decision advice initial action status must be NONE';
    END IF;
    IF NEW.evidence_set_hash IS NOT NULL THEN
      RAISE EXCEPTION 'evidence_set_hash is frozen only at review';
    END IF;
    RETURN NEW;
  END IF;

  IF OLD.review_status <> 'PENDING_REVIEW' AND (
    NEW.station_id IS DISTINCT FROM OLD.station_id
    OR NEW.batch_id IS DISTINCT FROM OLD.batch_id
    OR NEW.advice_type IS DISTINCT FROM OLD.advice_type
    OR NEW.severity IS DISTINCT FROM OLD.severity
    OR NEW.title IS DISTINCT FROM OLD.title
    OR NEW.content IS DISTINCT FROM OLD.content
    OR NEW.confidence IS DISTINCT FROM OLD.confidence
    OR NEW.rule_version IS DISTINCT FROM OLD.rule_version
    OR NEW.model_name IS DISTINCT FROM OLD.model_name
    OR NEW.model_version IS DISTINCT FROM OLD.model_version
    OR NEW.config_hash IS DISTINCT FROM OLD.config_hash
    OR NEW.evidence_window IS DISTINCT FROM OLD.evidence_window
    OR NEW.snapshot_hash IS DISTINCT FROM OLD.snapshot_hash
    OR NEW.generated_by IS DISTINCT FROM OLD.generated_by
    OR NEW.generated_by_user_id IS DISTINCT FROM OLD.generated_by_user_id
    OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
    OR NEW.valid_until IS DISTINCT FROM OLD.valid_until
    OR NEW.generated_at IS DISTINCT FROM OLD.generated_at
    OR NEW.evidence_set_hash IS DISTINCT FROM OLD.evidence_set_hash
  ) THEN
    RAISE EXCEPTION 'reviewed advice content and evidence hash are immutable';
  END IF;
  IF NEW.feedback IS DISTINCT FROM OLD.feedback THEN
    RAISE EXCEPTION 'legacy advice feedback is immutable; append advice_feedback_events';
  END IF;

  IF NEW.review_status IS DISTINCT FROM OLD.review_status THEN
    IF NOT (
      (OLD.review_status = 'PENDING_REVIEW' AND NEW.review_status IN ('APPROVED', 'REJECTED', 'EXPIRED')) OR
      (OLD.review_status = 'APPROVED' AND NEW.review_status = 'EXPIRED')
    ) THEN
      RAISE EXCEPTION 'invalid advice review transition % -> %', OLD.review_status, NEW.review_status;
    END IF;
    IF NEW.review_status IN ('APPROVED', 'REJECTED') THEN
      SELECT review.* INTO bound_review
      FROM iot.advice_reviews AS review
      WHERE review.advice_id = NEW.advice_id
        AND review.decision = NEW.review_status
        AND review.reviewed_at >= NEW.generated_at
        AND review.reviewed_at <= now()
        AND (NEW.valid_until IS NULL OR review.reviewed_at <= NEW.valid_until)
        AND review.organization_id = (
          SELECT station.organization_id FROM iot.stations AS station
          WHERE station.station_id = NEW.station_id
        )
        AND review.station_id = NEW.station_id
        AND review.base_version = OLD.version;
      computed_evidence_hash := iot.compute_decision_evidence_set_hash(NEW.advice_id);
      IF bound_review.review_id IS NULL
         OR bound_review.reviewer_user_id IS NULL
         OR bound_review.change_request_id IS NULL
         OR bound_review.evidence_set_hash <> computed_evidence_hash
         OR NEW.evidence_set_hash IS NULL
         OR NEW.evidence_set_hash <> computed_evidence_hash THEN
        RAISE EXCEPTION 'approved/rejected advice requires exact IAM review, request, scope, version, and evidence binding';
      END IF;
    END IF;
    IF NEW.review_status = 'APPROVED' THEN
      IF NEW.valid_until IS NULL OR NEW.valid_until <= now() THEN
        RAISE EXCEPTION 'approved advice requires a future valid_until';
      END IF;
      IF NOT EXISTS (
        SELECT 1 FROM iot.decision_evidence_items
        WHERE advice_id = NEW.advice_id
      ) THEN
        RAISE EXCEPTION 'approved advice requires typed evidence items';
      END IF;
      IF EXISTS (
        SELECT 1 FROM iot.decision_evidence_items AS item
        WHERE item.advice_id = NEW.advice_id
          AND (item.source_type NOT IN ('DEVICE', 'MANUAL', 'LAB') OR item.quality <> 'GOOD')
      ) THEN
        RAISE EXCEPTION 'approved advice excludes test, derived, or non-GOOD evidence';
      END IF;
      IF NOT iot.advice_has_required_evidence(NEW.advice_id, NEW.advice_type) THEN
        RAISE EXCEPTION 'advice type lacks its required strong evidence classes';
      END IF;
      IF EXISTS (
        SELECT 1
        FROM iot.decision_evidence_items AS item
        JOIN iot.sensor_calibrations AS calibration
          ON calibration.calibration_id = item.calibration_id
        WHERE item.advice_id = NEW.advice_id
          AND (
            calibration.source_type = 'LEGACY_IMPORT'
            OR calibration.quality_status <> 'VERIFIED'
            OR calibration.due_at IS NULL
            OR calibration.due_at <= item.observed_at
          )
      ) THEN
        RAISE EXCEPTION 'LEGACY_IMPORT, unverified, or expired calibration cannot support approved advice';
      END IF;
      IF EXISTS (
        SELECT 1
        FROM iot.decision_evidence_items AS item
        JOIN iot.observation_events AS event
          ON event.event_id = item.observation_event_id
        JOIN iot.metric_definitions AS definition ON definition.code = event.metric_code
        WHERE item.advice_id = NEW.advice_id
          AND item.evidence_type = 'OBSERVATION'
          AND (
            event.source_type IN ('TEST_GENERATOR', 'AI_DERIVED')
            OR event.quality <> 'GOOD'
            OR (NEW.evidence_window IS NOT NULL AND NOT (NEW.evidence_window @> event.observed_at))
            OR (
              definition.recommended_interval_seconds IS NOT NULL
              AND event.observed_at < NEW.generated_at
                - make_interval(secs => definition.recommended_interval_seconds * 3)
            )
            OR iot.observation_has_blocking_correction(event.event_id)
            OR NOT EXISTS (
              SELECT 1
              FROM iot.sensors AS sensor
              JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
              JOIN iot.ingest_messages AS message
                ON message.message_id = event.ingest_message_id
              JOIN iot.sensor_calibrations AS calibration
                ON calibration.sensor_id = sensor.sensor_id
              WHERE gateway.station_id = event.station_id
                AND sensor.gateway_id = message.gateway_id
                AND sensor.metric_code = event.metric_code
                AND calibration.source_type <> 'LEGACY_IMPORT'
                AND calibration.calibration_purpose = 'SENSOR_MEASUREMENT'
                AND calibration.quality_status = 'VERIFIED'
                AND calibration.valid_from <= event.observed_at
                AND calibration.due_at > event.observed_at
                AND (calibration.revoked_at IS NULL OR calibration.revoked_at > event.observed_at)
            )
          )
      ) THEN
        RAISE EXCEPTION 'observation evidence fails source, quality, freshness, correction, or calibration gate';
      END IF;
    END IF;
    IF NEW.review_status IN ('APPROVED', 'REJECTED') THEN
      PERFORM iam.consume_applied_change_request(
        bound_review.change_request_id,
        'advice:review',
        'decision_advice',
        NEW.advice_id,
        bound_review.organization_id,
        bound_review.station_id,
        bound_review.base_version,
        bound_review.payload_hash,
        bound_review.scope_hash,
        bound_review.evidence_set_hash,
        bound_review.reviewer_user_id,
        bound_review.application_result_hash
      );
    END IF;
  END IF;

  IF NEW.action_status IS DISTINCT FROM OLD.action_status THEN
    IF NEW.review_status <> 'APPROVED' OR NOT (
      (OLD.action_status = 'NONE' AND NEW.action_status = 'PLANNED') OR
      (OLD.action_status = 'PLANNED' AND NEW.action_status IN ('DISPATCHED', 'FAILED')) OR
      (OLD.action_status = 'DISPATCHED' AND NEW.action_status IN ('COMPLETED', 'FAILED'))
    ) THEN
      RAISE EXCEPTION 'invalid advice action transition % -> %', OLD.action_status, NEW.action_status;
    END IF;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS decision_advice_review_guard ON iot.decision_advice;
CREATE TRIGGER decision_advice_review_guard
  BEFORE UPDATE ON iot.decision_advice
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_advice_review_transition();
DROP TRIGGER IF EXISTS decision_advice_insert_guard ON iot.decision_advice;
CREATE TRIGGER decision_advice_insert_guard
  BEFORE INSERT ON iot.decision_advice
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_advice_review_transition();

CREATE OR REPLACE FUNCTION iam.enforce_assignment_history()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'role and scope assignments are retained history';
  END IF;
  IF (to_jsonb(NEW) - 'valid_until') IS DISTINCT FROM
     (to_jsonb(OLD) - 'valid_until') THEN
    RAISE EXCEPTION 'only valid_until may close an assignment';
  END IF;
  IF OLD.valid_until IS NOT NULL AND NEW.valid_until IS DISTINCT FROM OLD.valid_until THEN
    RAISE EXCEPTION 'closed assignment cannot be reopened or rewritten';
  END IF;
  IF NEW.valid_until IS NULL OR NEW.valid_until <= now() THEN
    RAISE EXCEPTION 'assignment closure must use a future valid_until';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS user_roles_history_guard ON iam.user_roles;
CREATE TRIGGER user_roles_history_guard
  BEFORE UPDATE OR DELETE ON iam.user_roles
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_assignment_history();
DROP TRIGGER IF EXISTS user_organization_scopes_history_guard ON iam.user_organization_scopes;
CREATE TRIGGER user_organization_scopes_history_guard
  BEFORE UPDATE OR DELETE ON iam.user_organization_scopes
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_assignment_history();
DROP TRIGGER IF EXISTS user_station_scopes_history_guard ON iam.user_station_scopes;
CREATE TRIGGER user_station_scopes_history_guard
  BEFORE UPDATE OR DELETE ON iam.user_station_scopes
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_assignment_history();

CREATE OR REPLACE FUNCTION iam.enforce_idempotency_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.actor_id IS DISTINCT FROM OLD.actor_id
     OR NEW.route_key IS DISTINCT FROM OLD.route_key
     OR NEW.idempotency_key_hash IS DISTINCT FROM OLD.idempotency_key_hash
     OR NEW.request_hash IS DISTINCT FROM OLD.request_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
    RAISE EXCEPTION 'idempotency identity and request hash are immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'IN_PROGRESS' AND NEW.status IN ('SUCCEEDED', 'FAILED', 'EXPIRED'))
  ) THEN
    RAISE EXCEPTION 'invalid idempotency transition % -> %', OLD.status, NEW.status;
  END IF;
  IF OLD.status <> 'IN_PROGRESS' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'completed idempotency record is immutable';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS idempotency_requests_update_guard ON iam.idempotency_requests;
CREATE TRIGGER idempotency_requests_update_guard
  BEFORE UPDATE ON iam.idempotency_requests
  FOR EACH ROW EXECUTE FUNCTION iam.enforce_idempotency_update();

CREATE OR REPLACE FUNCTION iot.enforce_admin_job_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PENDING' OR NEW.attempts <> 0 THEN
      RAISE EXCEPTION 'admin job must start PENDING with zero attempts';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.job_type IS DISTINCT FROM OLD.job_type
     OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
     OR NEW.station_id IS DISTINCT FROM OLD.station_id
     OR NEW.input_hash IS DISTINCT FROM OLD.input_hash
     OR NEW.plan_hash IS DISTINCT FROM OLD.plan_hash
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'admin job identity and approved input are immutable';
  END IF;
  IF NEW.attempts < OLD.attempts THEN
    RAISE EXCEPTION 'admin job attempts cannot decrease';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'PENDING' AND NEW.status IN ('RUNNING', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'RUNNING' AND NEW.status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'))
  ) THEN
    RAISE EXCEPTION 'invalid admin job transition % -> %', OLD.status, NEW.status;
  END IF;
  IF OLD.status IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')
     AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal admin job is immutable';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS admin_jobs_state_guard ON iot.admin_jobs;
CREATE TRIGGER admin_jobs_state_guard
  BEFORE INSERT OR UPDATE ON iot.admin_jobs
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_admin_job_state();
DROP TRIGGER IF EXISTS admin_jobs_no_delete ON iot.admin_jobs;
CREATE TRIGGER admin_jobs_no_delete
  BEFORE DELETE ON iot.admin_jobs
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.feeding_scope_lock_key(
  target_station_id UUID,
  target_batch_id UUID
)
RETURNS BIGINT
LANGUAGE SQL
IMMUTABLE
SET search_path = pg_catalog
AS $$
  SELECT hashtextextended(
    'huahai-feeding:' || target_station_id::text || ':'
      || coalesce(target_batch_id::text, '*'),
    0
  )
$$;

CREATE OR REPLACE FUNCTION iot.lock_feeding_scope(
  target_station_id UUID,
  target_batch_id UUID
)
RETURNS VOID
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  -- Every operation takes the station lock first. A station-wide safety lock
  -- therefore serializes with every batch reservation/ledger/command action.
  PERFORM pg_advisory_xact_lock(
    iot.feeding_scope_lock_key(target_station_id, NULL)
  );
  IF target_batch_id IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(
      iot.feeding_scope_lock_key(target_station_id, target_batch_id)
    );
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION iot.enforce_feeding_ledger()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  PERFORM iot.lock_feeding_scope(NEW.station_id, NEW.batch_id);
  IF TG_OP = 'INSERT' THEN
    IF NEW.reserved_kg <> 0 OR NEW.executed_kg <> 0 THEN
      RAISE EXCEPTION 'feeding ledger must start with zero reserved and executed amounts';
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM iot.production_batches AS batch
      WHERE batch.batch_id = NEW.batch_id AND batch.station_id = NEW.station_id
    ) THEN
      RAISE EXCEPTION 'feeding ledger station must match batch station';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.station_id IS DISTINCT FROM OLD.station_id
     OR NEW.batch_id IS DISTINCT FROM OLD.batch_id
     OR NEW.ledger_date IS DISTINCT FROM OLD.ledger_date
     OR NEW.daily_limit_kg IS DISTINCT FROM OLD.daily_limit_kg
     OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding ledger identity, limit, and evidence are immutable';
  END IF;
  IF NEW.reserved_kg < 0 OR NEW.executed_kg < OLD.executed_kg
     OR NEW.reserved_kg + NEW.executed_kg > NEW.daily_limit_kg THEN
    RAISE EXCEPTION 'feeding ledger counters violate monotonic limit';
  END IF;
  IF NEW.version IS DISTINCT FROM OLD.version THEN
    RAISE EXCEPTION 'feeding ledger version is database managed';
  END IF;
  NEW.version := OLD.version + 1;
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_daily_ledgers_guard ON iot.feeding_daily_ledgers;
CREATE TRIGGER feeding_daily_ledgers_guard
  BEFORE INSERT OR UPDATE ON iot.feeding_daily_ledgers
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_ledger();
DROP TRIGGER IF EXISTS feeding_daily_ledgers_no_delete ON iot.feeding_daily_ledgers;
CREATE TRIGGER feeding_daily_ledgers_no_delete
  BEFORE DELETE ON iot.feeding_daily_ledgers
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_feeding_reservation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  ledger_row iot.feeding_daily_ledgers%ROWTYPE;
  plan_batch UUID;
  plan_target NUMERIC(14, 3);
  plan_status TEXT;
  plan_expires_at TIMESTAMPTZ;
  plan_station UUID;
BEGIN
  SELECT ledger.station_id, plan.batch_id, plan.target_kg,
         plan.status, plan.expires_at
  INTO plan_station, plan_batch, plan_target, plan_status, plan_expires_at
  FROM iot.feeding_daily_ledgers AS ledger
  JOIN iot.feeding_plans AS plan ON plan.plan_id = NEW.plan_id
  WHERE ledger.ledger_id = NEW.ledger_id;
  IF plan_station IS NULL THEN
    RAISE EXCEPTION 'reservation plan or ledger does not exist';
  END IF;
  PERFORM iot.lock_feeding_scope(plan_station, plan_batch);
  SELECT * INTO ledger_row
  FROM iot.feeding_daily_ledgers
  WHERE ledger_id = NEW.ledger_id
  FOR UPDATE;
  SELECT batch_id, target_kg, status, expires_at
  INTO plan_batch, plan_target, plan_status, plan_expires_at
  FROM iot.feeding_plans
  WHERE plan_id = NEW.plan_id
  FOR UPDATE;

  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'ACTIVE' OR plan_status <> 'APPROVED'
       OR plan_expires_at IS NULL OR plan_expires_at <= now()
       OR NEW.expires_at > plan_expires_at OR NEW.reserved_kg <> plan_target
       OR ledger_row.batch_id IS DISTINCT FROM plan_batch
       OR NEW.expires_at <= now() THEN
      RAISE EXCEPTION 'reservation must match current plan target, ledger batch, and future expiry';
    END IF;
    UPDATE iot.feeding_daily_ledgers
    SET reserved_kg = reserved_kg + NEW.reserved_kg
    WHERE ledger_id = NEW.ledger_id;
    RETURN NEW;
  END IF;

  IF NEW.plan_id IS DISTINCT FROM OLD.plan_id
     OR NEW.ledger_id IS DISTINCT FROM OLD.ledger_id
     OR NEW.reserved_kg IS DISTINCT FROM OLD.reserved_kg
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding reservation identity and amount are immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    OLD.status = 'ACTIVE' AND NEW.status IN ('CONSUMED', 'RELEASED', 'EXPIRED')
  ) THEN
    RAISE EXCEPTION 'invalid reservation transition % -> %', OLD.status, NEW.status;
  END IF;
  IF OLD.status <> 'ACTIVE' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal reservation is immutable';
  END IF;
  IF OLD.status = 'ACTIVE' AND NEW.status = 'CONSUMED' THEN
    UPDATE iot.feeding_daily_ledgers
    SET reserved_kg = reserved_kg - OLD.reserved_kg,
        executed_kg = executed_kg + OLD.reserved_kg
    WHERE ledger_id = OLD.ledger_id;
  ELSIF OLD.status = 'ACTIVE' AND NEW.status IN ('RELEASED', 'EXPIRED') THEN
    UPDATE iot.feeding_daily_ledgers
    SET reserved_kg = reserved_kg - OLD.reserved_kg
    WHERE ledger_id = OLD.ledger_id;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_reservations_guard ON iot.feeding_reservations;
CREATE TRIGGER feeding_reservations_guard
  BEFORE INSERT OR UPDATE ON iot.feeding_reservations
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_reservation();
DROP TRIGGER IF EXISTS feeding_reservations_no_delete ON iot.feeding_reservations;
CREATE TRIGGER feeding_reservations_no_delete
  BEFORE DELETE ON iot.feeding_reservations
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_feeder_safety_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE
  target_organization_id UUID;
  expected_payload_hash CHAR(64);
  expected_scope_hash CHAR(64);
  expected_result_hash CHAR(64);
BEGIN
  PERFORM iot.lock_feeding_scope(NEW.station_id, NEW.batch_id);
  IF TG_OP = 'INSERT' THEN
    IF NEW.state <> 'LOCKED' OR NEW.released_at IS NOT NULL THEN
      RAISE EXCEPTION 'feeder safety state must start LOCKED';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.station_id IS DISTINCT FROM OLD.station_id
     OR NEW.batch_id IS DISTINCT FROM OLD.batch_id
     OR NEW.reason IS DISTINCT FROM OLD.reason
     OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
     OR NEW.locked_by IS DISTINCT FROM OLD.locked_by
     OR NEW.locked_at IS DISTINCT FROM OLD.locked_at THEN
    RAISE EXCEPTION 'safety lock identity and evidence are immutable';
  END IF;
  IF OLD.state <> 'LOCKED' OR NEW.state <> 'RELEASED'
     OR NEW.released_by IS NULL OR NEW.released_by = OLD.locked_by
     OR NEW.release_change_request_id IS NULL THEN
    RAISE EXCEPTION 'safety lock release requires an independently applied change request';
  END IF;
  SELECT station.organization_id INTO target_organization_id
  FROM iot.stations AS station
  WHERE station.station_id = OLD.station_id;
  expected_payload_hash := encode(public.digest(jsonb_build_object(
    'safety_state_id', OLD.safety_state_id,
    'from_state', OLD.state,
    'to_state', NEW.state,
    'released_by', NEW.released_by
  )::text, 'sha256'), 'hex');
  expected_scope_hash := encode(public.digest(jsonb_build_object(
    'organization_id', target_organization_id,
    'station_id', OLD.station_id,
    'batch_id', OLD.batch_id
  )::text, 'sha256'), 'hex');
  expected_result_hash := encode(public.digest(jsonb_build_object(
    'safety_state_id', OLD.safety_state_id,
    'state', NEW.state,
    'released_by', NEW.released_by,
    'released_at', NEW.released_at
  )::text, 'sha256'), 'hex');
  PERFORM iam.consume_applied_change_request(
    NEW.release_change_request_id,
    'feeding:safety_release',
    'feeder_safety_state',
    OLD.safety_state_id::text,
    target_organization_id,
    OLD.station_id,
    NULL,
    expected_payload_hash,
    expected_scope_hash,
    OLD.evidence_hash,
    NEW.released_by,
    expected_result_hash
  );
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeder_safety_states_guard ON iot.feeder_safety_states;
CREATE TRIGGER feeder_safety_states_guard
  BEFORE INSERT OR UPDATE ON iot.feeder_safety_states
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeder_safety_state();
DROP TRIGGER IF EXISTS feeder_safety_states_no_delete ON iot.feeder_safety_states;
CREATE TRIGGER feeder_safety_states_no_delete
  BEFORE DELETE ON iot.feeder_safety_states
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

CREATE OR REPLACE FUNCTION iot.enforce_feeding_evidence_snapshot()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  plan_batch UUID;
  plan_station UUID;
  plan_status TEXT;
  actual_station UUID;
  actual_batch UUID;
  actual_source TEXT;
  actual_quality TEXT;
  actual_observed_at TIMESTAMPTZ;
  actual_metric INTEGER;
  actual_value_text TEXT;
  actual_unit TEXT;
BEGIN
  SELECT plan.batch_id, batch.station_id, plan.status
  INTO plan_batch, plan_station, plan_status
  FROM iot.feeding_plans AS plan
  JOIN iot.production_batches AS batch ON batch.batch_id = plan.batch_id
  WHERE plan.plan_id = NEW.plan_id
  FOR UPDATE OF plan;
  IF plan_status NOT IN ('DRAFT', 'PENDING_REVIEW') THEN
    RAISE EXCEPTION 'feeding evidence set is frozen once plan review finishes';
  END IF;

  IF NEW.evidence_type = 'CALIBRATION' THEN
    IF NEW.calibration_id IS NULL OR NEW.observation_event_id IS NOT NULL
       OR NEW.inspection_id IS NOT NULL OR NEW.batch_id IS NOT NULL THEN
      RAISE EXCEPTION 'CALIBRATION snapshot requires exactly a calibration reference';
    END IF;
    SELECT gateway.station_id, calibration.source_type, 'GOOD',
           calibration.calibrated_at,
           calibration.parameters ->> 'kg_per_second', 'kg/s'
    INTO actual_station, actual_source, actual_quality, actual_observed_at,
         actual_value_text, actual_unit
    FROM iot.sensor_calibrations AS calibration
    JOIN iot.sensors AS sensor ON sensor.sensor_id = calibration.sensor_id
    JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
    WHERE calibration.calibration_id = NEW.calibration_id
      AND calibration.revoked_at IS NULL
      AND calibration.source_type <> 'LEGACY_IMPORT'
      AND calibration.calibration_purpose = 'FEEDER_DURATION_TO_KG'
      AND calibration.quality_status = 'VERIFIED'
      AND calibration.valid_from <= NEW.observed_at
      AND calibration.due_at > NEW.observed_at;
  ELSE
    IF NEW.observation_event_id IS NULL OR NEW.inspection_id IS NOT NULL
       OR NEW.calibration_id IS NOT NULL OR NEW.batch_id IS NOT NULL THEN
      RAISE EXCEPTION 'feeding measurement snapshot requires exactly an observation reference';
    END IF;
    SELECT event.station_id, event.batch_id, event.source_type, event.quality,
           event.observed_at, event.metric_code, event.value_text, definition.unit
    INTO actual_station, actual_batch, actual_source, actual_quality,
         actual_observed_at, actual_metric, actual_value_text, actual_unit
    FROM iot.observation_events AS event
    JOIN iot.metric_definitions AS definition ON definition.code = event.metric_code
    WHERE event.event_id = NEW.observation_event_id;
    IF (NEW.evidence_type = 'FISH_QUANTITY'
          AND (actual_metric <> 42403 OR actual_batch IS DISTINCT FROM plan_batch))
       OR (NEW.evidence_type = 'FISH_WEIGHT'
          AND (actual_metric <> 42404 OR actual_batch IS DISTINCT FROM plan_batch))
       OR (NEW.evidence_type = 'AGE'
          AND (actual_metric <> 42402 OR actual_batch IS DISTINCT FROM plan_batch))
       OR (NEW.evidence_type = 'WATER_QUALITY'
          AND actual_metric NOT BETWEEN 41200 AND 41299)
       OR (NEW.evidence_type = 'CLIMATE'
          AND actual_metric NOT BETWEEN 41100 AND 41199) THEN
      RAISE EXCEPTION 'feeding evidence type does not match required metric and batch';
    END IF;
  END IF;

  IF actual_station IS DISTINCT FROM plan_station
     OR actual_source IS DISTINCT FROM NEW.source_type
     OR actual_quality IS DISTINCT FROM NEW.quality
     OR actual_observed_at IS DISTINCT FROM NEW.observed_at
     OR NEW.quality <> 'GOOD'
     OR NEW.value_numeric IS NULL
     OR actual_value_text::numeric IS DISTINCT FROM NEW.value_numeric
     OR actual_unit IS DISTINCT FROM NEW.unit THEN
    RAISE EXCEPTION 'feeding evidence snapshot does not match immutable source fact';
  END IF;
  NEW.snapshot_hash := encode(public.digest(jsonb_build_object(
    'plan_id', NEW.plan_id,
    'evidence_type', NEW.evidence_type,
    'observation_event_id', NEW.observation_event_id,
    'calibration_id', NEW.calibration_id,
    'value_numeric', NEW.value_numeric,
    'unit', NEW.unit,
    'source_type', NEW.source_type,
    'quality', NEW.quality,
    'observed_at', NEW.observed_at
  )::text, 'sha256'), 'hex');
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_evidence_snapshots_insert_guard ON iot.feeding_evidence_snapshots;
CREATE TRIGGER feeding_evidence_snapshots_insert_guard
  BEFORE INSERT ON iot.feeding_evidence_snapshots
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_evidence_snapshot();

CREATE OR REPLACE FUNCTION iot.compute_feeding_evidence_set_hash(target_plan_id VARCHAR)
RETURNS CHAR(64)
LANGUAGE SQL
STABLE
SET search_path = pg_catalog, iot
AS $$
  SELECT encode(public.digest(coalesce(string_agg(
    snapshot.snapshot_id::text || ':' || snapshot.snapshot_hash,
    '|' ORDER BY snapshot.snapshot_id
  ), ''), 'sha256'), 'hex')::char(64)
  FROM iot.feeding_evidence_snapshots AS snapshot
  WHERE snapshot.plan_id = target_plan_id
$$;

CREATE OR REPLACE FUNCTION iot.enforce_feeding_plan_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot, iam
AS $$
DECLARE
  required_evidence_count INTEGER;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'DRAFT' THEN
      RAISE EXCEPTION 'feeding plan initial status must be DRAFT';
    END IF;
    IF NEW.approved_by IS NOT NULL OR NEW.approved_at IS NOT NULL
       OR NEW.review_change_request_id IS NOT NULL OR NEW.evidence_set_hash IS NOT NULL THEN
      RAISE EXCEPTION 'DRAFT feeding plan cannot contain approval identity';
    END IF;
    RETURN NEW;
  END IF;

  IF NEW.batch_id IS DISTINCT FROM OLD.batch_id
     OR NEW.advice_id IS DISTINCT FROM OLD.advice_id
     OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
     OR NEW.target_kg IS DISTINCT FROM OLD.target_kg
     OR NEW.planned_windows IS DISTINCT FROM OLD.planned_windows
     OR NEW.factors IS DISTINCT FROM OLD.factors
     OR NEW.calibration_version IS DISTINCT FROM OLD.calibration_version
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding plan evidence and target are immutable';
  END IF;
  IF OLD.status <> 'PENDING_REVIEW' AND (
    NEW.approved_by IS DISTINCT FROM OLD.approved_by
    OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
    OR NEW.review_change_request_id IS DISTINCT FROM OLD.review_change_request_id
    OR NEW.evidence_set_hash IS DISTINCT FROM OLD.evidence_set_hash
  ) THEN
    RAISE EXCEPTION 'feeding plan approval identity is immutable outside approval';
  END IF;
  IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
    RETURN NEW;
  END IF;
  IF NOT (
    (OLD.status = 'DRAFT' AND NEW.status IN ('PENDING_REVIEW', 'CANCELLED')) OR
    (OLD.status = 'PENDING_REVIEW' AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'APPROVED' AND NEW.status IN ('CANCELLED', 'EXPIRED'))
  ) THEN
    RAISE EXCEPTION 'invalid feeding plan status transition % -> %', OLD.status, NEW.status;
  END IF;

  IF NEW.status = 'APPROVED' THEN
    IF NEW.expires_at IS NULL OR NEW.expires_at <= now()
       OR NEW.approved_at IS NULL OR NEW.approved_at > now()
       OR NEW.approved_by IS NULL OR NEW.approved_by = NEW.submitted_by
       OR NEW.calibration_version IS NULL
       OR NEW.review_change_request_id IS NULL
       OR NOT EXISTS (
         SELECT 1 FROM iam.change_requests AS request
         WHERE request.request_id = NEW.review_change_request_id
           AND request.status = 'APPLIED'
           AND request.action = 'feeding:review'
       ) THEN
      RAISE EXCEPTION 'approved feeding plan requires independent applied review, calibration, and future expiry';
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM iot.production_batches AS batch
      JOIN iot.stations AS station ON station.station_id = batch.station_id
      WHERE batch.batch_id = NEW.batch_id
        AND batch.status = 'ACTIVE' AND station.status = 'ACTIVE'
    ) THEN
      RAISE EXCEPTION 'approved feeding plan requires an active batch and station';
    END IF;
    SELECT count(DISTINCT evidence_type) INTO required_evidence_count
    FROM iot.feeding_evidence_snapshots
    WHERE plan_id = NEW.plan_id
      AND evidence_type IN (
        'FISH_QUANTITY', 'FISH_WEIGHT', 'AGE', 'WATER_QUALITY', 'CLIMATE', 'CALIBRATION'
      );
    IF required_evidence_count <> 6 OR EXISTS (
      SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
      WHERE snapshot.plan_id = NEW.plan_id
        AND (snapshot.source_type NOT IN ('DEVICE', 'MANUAL', 'LAB') OR snapshot.quality <> 'GOOD')
    ) THEN
      RAISE EXCEPTION 'feeding approval requires six GOOD typed evidence classes';
    END IF;
    IF NEW.evidence_set_hash IS NULL
       OR NEW.evidence_set_hash <> iot.compute_feeding_evidence_set_hash(NEW.plan_id) THEN
      RAISE EXCEPTION 'feeding evidence_set_hash does not match snapshots';
    END IF;
    IF EXISTS (
      SELECT 1
      FROM iot.feeding_evidence_snapshots AS snapshot
      JOIN iot.observation_events AS event
        ON event.event_id = snapshot.observation_event_id
      WHERE snapshot.plan_id = NEW.plan_id
        AND (
          event.source_type IN ('TEST_GENERATOR', 'AI_DERIVED') OR event.quality <> 'GOOD'
          OR iot.observation_has_blocking_correction(event.event_id)
        )
    ) THEN
      RAISE EXCEPTION 'feeding plan cannot use generated, invalidated, or poor-quality observations';
    END IF;
  END IF;

  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_plan_transition_guard ON iot.feeding_plans;
CREATE TRIGGER feeding_plan_transition_guard
  BEFORE UPDATE ON iot.feeding_plans
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_plan_transition();
DROP TRIGGER IF EXISTS feeding_plan_insert_guard ON iot.feeding_plans;
CREATE TRIGGER feeding_plan_insert_guard
  BEFORE INSERT ON iot.feeding_plans
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_plan_transition();

CREATE OR REPLACE FUNCTION iot.enforce_feeding_command_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  target_station UUID;
  target_batch UUID;
  target_kg NUMERIC(14, 3);
  plan_calibration VARCHAR(32);
BEGIN
  IF NEW.status <> 'PENDING' OR NEW.dispatched_at IS NOT NULL OR NEW.expires_at <= now() THEN
    RAISE EXCEPTION 'feeding command must start unexpired and PENDING';
  END IF;
  SELECT batch.station_id, batch.batch_id
  INTO target_station, target_batch
  FROM iot.feeding_plans AS plan
  JOIN iot.production_batches AS batch ON batch.batch_id = plan.batch_id
  WHERE plan.plan_id = NEW.plan_id;
  IF target_station IS NULL THEN
    RAISE EXCEPTION 'feeding command plan does not exist';
  END IF;
  PERFORM iot.lock_feeding_scope(target_station, target_batch);
  SELECT batch.station_id, batch.batch_id, plan.target_kg, plan.calibration_version
  INTO target_station, target_batch, target_kg, plan_calibration
  FROM iot.feeding_plans AS plan
  JOIN iot.production_batches AS batch ON batch.batch_id = plan.batch_id
  JOIN iot.stations AS station ON station.station_id = batch.station_id
  JOIN iot.gateways AS gateway ON gateway.station_id = batch.station_id
  WHERE plan.plan_id = NEW.plan_id
    AND plan.status = 'APPROVED'
    AND plan.expires_at IS NOT NULL AND plan.expires_at > now()
    AND NEW.expires_at <= plan.expires_at
    AND batch.status = 'ACTIVE' AND station.status = 'ACTIVE'
    AND gateway.node_id = NEW.node_id AND gateway.auth_status = 'ACTIVE'
  FOR UPDATE OF plan, batch, station, gateway;
  IF target_station IS NULL THEN
    RAISE EXCEPTION 'feeding command target must match active approved plan station';
  END IF;
  PERFORM 1 FROM iot.feeder_safety_states AS safety
    WHERE safety.station_id = target_station AND safety.state = 'LOCKED'
      AND (safety.batch_id IS NULL OR safety.batch_id = target_batch)
  FOR UPDATE;
  IF FOUND THEN
    RAISE EXCEPTION 'local feeder safety lock blocks command preparation';
  END IF;
  PERFORM 1
    FROM iot.feeding_reservations AS reservation
    JOIN iot.feeding_daily_ledgers AS ledger ON ledger.ledger_id = reservation.ledger_id
    WHERE reservation.plan_id = NEW.plan_id
      AND reservation.status = 'ACTIVE' AND reservation.expires_at > now()
      AND reservation.reserved_kg = target_kg
      AND ledger.station_id = target_station AND ledger.batch_id = target_batch
      AND ledger.ledger_date = current_date
      AND ledger.reserved_kg >= reservation.reserved_kg
  FOR UPDATE OF reservation, ledger;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'feeding command requires a locked current daily reservation';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.observation_events AS event
      ON event.event_id = snapshot.observation_event_id
    WHERE snapshot.plan_id = NEW.plan_id
      AND (
        event.source_type IN ('TEST_GENERATOR', 'AI_DERIVED')
        OR event.quality <> 'GOOD'
        OR iot.observation_has_blocking_correction(event.event_id)
      )
  ) THEN
    RAISE EXCEPTION 'feeding command evidence became invalid after plan approval';
  END IF;
  PERFORM 1
    FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.sensor_calibrations AS calibration
      ON calibration.calibration_id = snapshot.calibration_id
    WHERE snapshot.plan_id = NEW.plan_id
      AND snapshot.evidence_type = 'CALIBRATION'
      AND calibration.version_label = plan_calibration
      AND calibration.revoked_at IS NULL
      AND calibration.source_type <> 'LEGACY_IMPORT'
      AND calibration.calibration_purpose = 'FEEDER_DURATION_TO_KG'
      AND calibration.quality_status = 'VERIFIED'
      AND calibration.valid_from <= now()
      AND calibration.due_at > now()
  FOR UPDATE OF calibration;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'feeding command requires current approved feeder calibration';
  END IF;
  IF jsonb_typeof(NEW.payload) <> 'object'
     OR jsonb_typeof(NEW.payload -> 'code') <> 'number'
     OR NEW.payload ->> 'code' IS DISTINCT FROM '30212'
     OR jsonb_typeof(NEW.payload -> 'type') <> 'string'
     OR NEW.payload ->> 'type' IS DISTINCT FROM 'json'
     OR jsonb_typeof(NEW.payload -> 'data') <> 'object'
     OR jsonb_typeof(NEW.payload -> 'data' -> 'node_id') <> 'string'
     OR NEW.payload -> 'data' ->> 'node_id' IS DISTINCT FROM NEW.node_id
     OR jsonb_typeof(NEW.payload -> 'data' -> 'duration_sec') <> 'number'
     OR (NEW.payload -> 'data' ->> 'duration_sec')::double precision IS DISTINCT FROM NEW.duration_sec
     OR NEW.payload - 'code' - 'type' - 'data' <> '{}'::jsonb
     OR (NEW.payload -> 'data') - 'node_id' - 'duration_sec' <> '{}'::jsonb THEN
    RAISE EXCEPTION 'feeding command payload must exactly match v2.1 30212 envelope';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_command_insert_guard ON iot.feeding_commands;
CREATE TRIGGER feeding_command_insert_guard
  BEFORE INSERT ON iot.feeding_commands
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_command_insert();

CREATE OR REPLACE FUNCTION iot.enforce_feeding_command_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.plan_id IS DISTINCT FROM OLD.plan_id
     OR NEW.code IS DISTINCT FROM OLD.code
     OR NEW.node_id IS DISTINCT FROM OLD.node_id
     OR NEW.duration_sec IS DISTINCT FROM OLD.duration_sec
     OR NEW.payload IS DISTINCT FROM OLD.payload
     OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding command identity and payload are immutable';
  END IF;
  IF NEW.dispatched_at IS NOT NULL OR OLD.dispatched_at IS NOT NULL THEN
    RAISE EXCEPTION 'v1 forbids dispatch timestamps until a reviewed v2.2 migration';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    OLD.status = 'PENDING' AND NEW.status IN ('CANCELLED', 'EXPIRED')
  ) THEN
    RAISE EXCEPTION 'v1 forbids DISPATCHED/ACKNOWLEDGED/EXECUTING/SUCCEEDED transitions';
  END IF;
  IF OLD.status IN ('CANCELLED', 'EXPIRED') AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal prepared command is immutable';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_command_update_guard ON iot.feeding_commands;
CREATE TRIGGER feeding_command_update_guard
  BEFORE UPDATE ON iot.feeding_commands
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_command_update();

CREATE OR REPLACE FUNCTION iot.enforce_feeding_execution_update()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.command_id IS DISTINCT FROM OLD.command_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding execution identity is immutable';
  END IF;
  IF OLD.result <> 'PENDING' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal feeding execution facts are fully immutable';
  END IF;
  IF NEW.result = 'PENDING' AND (
    NEW.ended_at IS NOT NULL OR NEW.actual_kg IS NOT NULL
    OR NEW.failure_reason IS NOT NULL OR NEW.receipt_source IS NOT NULL
    OR NEW.receipt <> '{}'::jsonb
  ) THEN
    RAISE EXCEPTION 'PENDING execution cannot contain completion evidence';
  END IF;
  IF NEW.result IS DISTINCT FROM OLD.result
     AND NOT (OLD.result = 'PENDING'
       AND NEW.result IN ('SUCCEEDED', 'FAILED', 'PARTIAL', 'UNKNOWN')) THEN
    RAISE EXCEPTION 'invalid feeding execution result transition % -> %', OLD.result, NEW.result;
  END IF;
  IF NEW.result IN ('SUCCEEDED', 'PARTIAL') AND (
    NEW.started_at IS NULL OR NEW.ended_at IS NULL OR NEW.actual_kg IS NULL
    OR NEW.receipt = '{}'::jsonb OR NEW.receipt_source <> 'DEVICE_AND_MANUAL'
  ) THEN
    RAISE EXCEPTION '% execution requires timing, amount, and device/manual receipt', NEW.result;
  END IF;
  IF NEW.result IN ('FAILED', 'UNKNOWN') AND (
    NEW.ended_at IS NULL OR NEW.failure_reason IS NULL
    OR NEW.receipt_source IS NULL OR NEW.receipt = '{}'::jsonb
  ) THEN
    RAISE EXCEPTION '% execution requires terminal failure evidence', NEW.result;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_execution_update_guard ON iot.feeding_executions;
CREATE TRIGGER feeding_execution_update_guard
  BEFORE UPDATE ON iot.feeding_executions
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_feeding_execution_update();
DROP TRIGGER IF EXISTS feeding_executions_no_delete ON iot.feeding_executions;
CREATE TRIGGER feeding_executions_no_delete
  BEFORE DELETE ON iot.feeding_executions
  FOR EACH ROW EXECUTE FUNCTION iot.reject_fact_mutation();

-- -------------------------------------------------------------------------
-- Least privilege hardening
-- -------------------------------------------------------------------------

GRANT USAGE ON SCHEMA iam, iot, public TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION public.digest(TEXT, TEXT)
  TO huahai_admin_rpc_owner;
GRANT SELECT ON TABLE
  iam.admin_users, iam.admin_mfa_credentials, iam.roles, iam.user_roles,
  iam.user_organization_scopes, iam.user_station_scopes,
  iam.change_requests, iam.change_request_reviews,
  iot.organizations, iot.stations, iot.gateways, iot.gateway_credentials,
  iot.sensors, iot.sensor_calibrations, iot.metric_definitions,
  iot.metric_definition_versions, iot.production_batches,
  iot.ingest_messages, iot.observation_events, iot.inspection_records,
  iot.inspection_revisions, iot.telemetry_corrections,
  iot.decision_advice, iot.decision_evidence_items, iot.advice_reviews,
  iot.advice_feedback_events,
  iot.feeding_plans, iot.feeding_commands, iot.feeding_executions,
  iot.feeding_daily_ledgers, iot.feeding_reservations,
  iot.feeder_safety_states, iot.feeding_evidence_snapshots
TO huahai_admin_rpc_owner;
GRANT INSERT ON TABLE iam.change_request_applications TO huahai_admin_rpc_owner;
GRANT UPDATE (status) ON TABLE iam.change_requests TO huahai_admin_rpc_owner;
GRANT UPDATE (reserved_kg, executed_kg)
  ON TABLE iot.feeding_daily_ledgers TO huahai_admin_rpc_owner;
GRANT UPDATE (status) ON TABLE
  iot.stations, iot.production_batches, iot.feeding_plans,
  iot.feeding_reservations
TO huahai_admin_rpc_owner;
GRANT UPDATE (state) ON TABLE iot.feeder_safety_states
  TO huahai_admin_rpc_owner;
GRANT UPDATE (auth_status) ON TABLE iot.gateways TO huahai_admin_rpc_owner;
GRANT UPDATE (revoked_at) ON TABLE iot.sensor_calibrations
  TO huahai_admin_rpc_owner;
GRANT UPDATE (review_status, evidence_set_hash) ON TABLE iot.decision_advice
  TO huahai_admin_rpc_owner;
GRANT UPDATE (
  status, approved_by, approved_at, calibration_version,
  review_change_request_id, evidence_set_hash
) ON TABLE iot.feeding_plans TO huahai_admin_rpc_owner;
GRANT UPDATE (status) ON TABLE iot.telemetry_corrections
  TO huahai_admin_rpc_owner;

-- Cross-table guards run with a non-login owner because the service roles no
-- longer receive broad IAM/evidence reads or ledger UPDATE. Every function has
-- a fixed search_path and remains non-callable by PUBLIC/admin LOGIN.
DO $$
DECLARE
  function_row RECORD;
BEGIN
  FOR function_row IN
    SELECT namespace.nspname, procedure.proname,
           pg_get_function_identity_arguments(procedure.oid) AS identity_arguments
    FROM pg_proc AS procedure
    JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname IN ('iam', 'iot')
      AND procedure.proname = ANY (ARRAY[
        'consume_applied_change_request',
        'enforce_gateway_state', 'enforce_sensor_state', 'enforce_batch_state',
        'enforce_inspection_state', 'enforce_sensor_calibration_update',
        'enforce_inspection_revision_state', 'enforce_metric_current_version',
        'enforce_telemetry_correction_state', 'enforce_decision_evidence_item',
        'enforce_advice_review_insert', 'enforce_advice_feedback_event',
        'enforce_advice_review_transition', 'enforce_feeding_ledger',
        'enforce_feeding_reservation', 'enforce_feeder_safety_state',
        'enforce_feeding_evidence_snapshot', 'enforce_feeding_plan_transition',
        'enforce_feeding_command_insert'
      ])
  LOOP
    EXECUTE format(
      'ALTER FUNCTION %I.%I(%s) SECURITY DEFINER',
      function_row.nspname, function_row.proname, function_row.identity_arguments
    );
    EXECUTE format(
      'ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_rpc_owner',
      function_row.nspname, function_row.proname, function_row.identity_arguments
    );
  END LOOP;
END
$$;

GRANT EXECUTE ON FUNCTION iot.feeding_scope_lock_key(UUID, UUID),
  iot.lock_feeding_scope(UUID, UUID),
  iot.observation_has_blocking_correction(UUID),
  iot.advice_has_required_evidence(VARCHAR, VARCHAR),
  iot.compute_decision_evidence_set_hash(VARCHAR),
  iot.compute_advice_review_payload_hash(VARCHAR, VARCHAR, TEXT, UUID),
  iot.compute_advice_review_scope_hash(UUID, UUID),
  iot.compute_advice_review_result_hash(VARCHAR, VARCHAR, CHAR, UUID),
  iot.compute_feeding_evidence_set_hash(VARCHAR)
TO huahai_admin_rpc_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA iam FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA iot FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA iam REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA iam REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA iam REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA iot REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner IN SCHEMA iam
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner IN SCHEMA iot
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner IN SCHEMA iam
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner IN SCHEMA iot
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
-- Function EXECUTE is a global PostgreSQL default privilege. A per-schema
-- revoke alone cannot override the built-in PUBLIC default, so both function
-- owner roles also require this global default ACL.
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

-- Worker may advance the inbox state machine, but cannot rewrite raw identity
-- or provenance. Outbox updates are similarly limited to delivery state.
REVOKE UPDATE ON TABLE iot.ingest_messages FROM huahai_worker;
GRANT UPDATE (status, attempts, next_attempt_at, processed_at, last_error)
  ON TABLE iot.ingest_messages TO huahai_worker;
REVOKE UPDATE ON TABLE iot.integration_outbox FROM huahai_worker;
GRANT UPDATE (status, attempts, next_attempt_at, locked_at, published_at, last_error)
  ON TABLE iot.integration_outbox TO huahai_worker;

-- AI no longer receives raw_json or arbitrary legacy JSON-evidence writes.
REVOKE SELECT ON TABLE iot.ingest_messages FROM huahai_ai;
GRANT SELECT (
  message_id, trace_id, fingerprint, observation_key, gateway_id, node_id,
  metric_code, source_type, quality, time_source, status, attempts,
  received_at, next_attempt_at, processed_at
) ON TABLE iot.ingest_messages TO huahai_ai;
REVOKE SELECT ON TABLE iot.inspection_assets FROM huahai_ai;
GRANT SELECT (
  asset_id, inspection_id, sha256, content_type, version_id, size_bytes, created_at
) ON TABLE iot.inspection_assets TO huahai_ai;
REVOKE INSERT ON TABLE iot.decision_evidence FROM huahai_ai;
GRANT SELECT, INSERT ON TABLE iot.decision_evidence_items TO huahai_ai;
GRANT SELECT ON TABLE iot.sensor_calibrations, iot.telemetry_corrections TO huahai_ai;

-- Inspection can enrich PENDING records, while the trigger and column grant
-- together prevent a whole-row bypass after finalization.
REVOKE UPDATE ON TABLE iot.inspection_records FROM huahai_inspection;
GRANT UPDATE (
  result_status, result, laboratory, sample_chain_ref, sampled_at, reported_at,
  metadata, finalization_change_request_id, finalized_by
) ON TABLE iot.inspection_records TO huahai_inspection;
GRANT INSERT, SELECT ON TABLE iot.inspection_revisions TO huahai_inspection;

-- Control retains only state/evidence columns. Command identity and payload
-- remain immutable, and Phase 0 does not create any network dispatch RPC.
REVOKE UPDATE ON TABLE iot.decision_advice FROM huahai_control;
REVOKE INSERT ON TABLE iot.advice_reviews FROM huahai_control;
REVOKE UPDATE ON TABLE iot.alerts FROM huahai_control;
GRANT UPDATE (status, handled_at, handled_by) ON TABLE iot.alerts TO huahai_control;
REVOKE UPDATE ON TABLE iot.feeding_plans FROM huahai_control;
REVOKE UPDATE ON TABLE iot.feeding_commands FROM huahai_control;
REVOKE INSERT, UPDATE ON TABLE iot.feeding_executions FROM huahai_control;
GRANT SELECT, INSERT ON TABLE
  iot.feeding_daily_ledgers, iot.feeding_reservations,
  iot.feeder_safety_states, iot.feeding_evidence_snapshots
TO huahai_control;
GRANT UPDATE (status, consumed_at, released_at, release_reason)
  ON TABLE iot.feeding_reservations TO huahai_control;
GRANT UPDATE (state, released_by, released_at, release_change_request_id)
  ON TABLE iot.feeder_safety_states TO huahai_control;

-- Backup reads encrypted/hash evidence, never a plaintext credential because
-- no plaintext credential column exists.
GRANT USAGE ON SCHEMA iam TO huahai_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA iam TO huahai_backup;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA iam TO huahai_backup;
GRANT SELECT ON TABLE
  iot.gateway_credentials, iot.sensor_calibrations, iot.inspection_revisions,
  iot.metric_definition_versions, iot.telemetry_corrections,
  iot.decision_evidence_items, iot.advice_feedback_events,
  iot.admin_jobs, iot.feeding_daily_ledgers,
  iot.feeding_reservations, iot.feeder_safety_states,
  iot.feeding_evidence_snapshots
TO huahai_backup;
GRANT SELECT ON TABLE iam.change_request_applications TO huahai_backup;

COMMENT ON TABLE iam.admin_users IS 'Management identities; Argon2id hash only, default PENDING';
COMMENT ON TABLE iam.change_requests IS 'Maker-checker request; payload, scope, and hashes freeze at submission';
COMMENT ON TABLE iam.change_request_applications IS 'One-time APPLIED request consumption; Phase 1 RPC must bind every reviewed dimension';
COMMENT ON TABLE iam.security_audit_events IS 'Append-only failure/security audit stored outside rolled-back business transactions';
COMMENT ON TABLE iot.gateway_credentials IS 'Versioned gateway credential hashes; plaintext is never stored';
COMMENT ON TABLE iot.sensor_calibrations IS 'Append-versioned calibration facts; legacy imports are explicitly labelled';
COMMENT ON TABLE iot.telemetry_corrections IS 'Append-only correction chain; TDengine and observation originals are not overwritten';
COMMENT ON TABLE iot.decision_evidence_items IS 'Strongly typed AI evidence with real foreign keys and frozen source metadata';
COMMENT ON TABLE iot.advice_feedback_events IS 'Append-only Phase 1 feedback repository; legacy decision_advice.feedback is immutable';
COMMENT ON TABLE iot.feeder_safety_states IS 'Local command-preparation lock; not a remote emergency-stop receipt';
COMMENT ON TABLE iot.feeding_evidence_snapshots IS 'Immutable plan-time evidence; generated/test observations are not control evidence';
COMMENT ON ROLE huahai_admin_login IS 'Phase 1 repository must expose only reviewed scoped RPCs; direct table grants are forbidden';
COMMENT ON ROLE huahai_admin_rpc_owner IS 'NOLOGIN owner for narrow Phase 0 trigger functions; Phase 1 RPC additions require separate review';
COMMENT ON ROLE huahai_schema_owner IS 'NOLOGIN owner of iam/iot schemas; application and admin LOGIN must never own schemas';

DO $$
DECLARE
  missing_table TEXT;
  expected_default TEXT;
  role_contract_hash TEXT;
  permission_contract_hash TEXT;
  mapping_contract_hash TEXT;
BEGIN
  SELECT required.name INTO missing_table
  FROM (VALUES
    ('iam.admin_users'), ('iam.admin_mfa_credentials'),
    ('iam.admin_recovery_codes'), ('iam.roles'), ('iam.permissions'),
    ('iam.admin_sessions'), ('iam.change_requests'),
    ('iam.change_request_reviews'), ('iam.change_request_applications'),
    ('iam.idempotency_requests'),
    ('iam.security_audit_events'), ('iot.gateway_credentials'),
    ('iot.sensor_calibrations'), ('iot.inspection_revisions'),
    ('iot.metric_definition_versions'), ('iot.telemetry_corrections'),
    ('iot.decision_evidence_items'), ('iot.admin_jobs'),
    ('iot.advice_feedback_events'),
    ('iot.feeding_daily_ledgers'), ('iot.feeding_reservations'),
    ('iot.feeder_safety_states'), ('iot.feeding_evidence_snapshots')
  ) AS required(name)
  WHERE to_regclass(required.name) IS NULL
  LIMIT 1;
  IF missing_table IS NOT NULL THEN
    RAISE EXCEPTION 'Phase 0 contract incomplete; missing %', missing_table;
  END IF;

  IF (SELECT count(*) FROM iam.roles) <> 9 THEN
    RAISE EXCEPTION 'Phase 0 requires exactly nine fixed system roles';
  END IF;
  SELECT encode(public.digest(string_agg(
    role_code || ':' || name || ':' || status || ':' || is_system::text,
    '|' ORDER BY role_code
  ), 'sha256'), 'hex') INTO role_contract_hash
  FROM iam.roles;
  SELECT encode(public.digest(string_agg(
    permission_code || ':' || resource || ':' || action || ':'
      || risk_level || ':' || maker_checker_required::text,
    '|' ORDER BY permission_code
  ), 'sha256'), 'hex') INTO permission_contract_hash
  FROM iam.permissions;
  SELECT encode(public.digest(string_agg(
    role.role_code || ':' || permission.permission_code,
    '|' ORDER BY role.role_code, permission.permission_code
  ), 'sha256'), 'hex') INTO mapping_contract_hash
  FROM iam.role_permissions AS mapping
  JOIN iam.roles AS role ON role.role_id = mapping.role_id
  JOIN iam.permissions AS permission ON permission.permission_id = mapping.permission_id;
  IF role_contract_hash <> '98ce22affeb0219d50d2c83ac0da751190e656510aa9d9ba5b0b9be16f65ce79'
     OR permission_contract_hash <> 'cb440333a36b045f30fc917e97b70aa13c0e8cceec7b018f551f8a130d62364b'
     OR mapping_contract_hash <> '9174bd3aff4a9bae1fae9821f67f1d50d4f9b1f0ae5cd0b6cb1a3aae4fb2141e'
     OR (SELECT count(*) FROM iam.permissions) <> 40
     OR (SELECT count(*) FROM iam.role_permissions) <> 147 THEN
    RAISE EXCEPTION 'fixed role, permission, or mapping vocabulary differs from Phase 0 contract';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_roles
    WHERE rolname = 'huahai_admin_login'
      AND (NOT rolcanlogin OR rolinherit OR rolsuper OR rolcreaterole
        OR rolcreatedb OR rolbypassrls)
  ) THEN
    RAISE EXCEPTION 'admin LOGIN must remain unprivileged after Phase 0';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_roles
    WHERE rolname = ANY (ARRAY[
      'huahai_ingest', 'huahai_worker', 'huahai_api', 'huahai_ai',
      'huahai_inspection', 'huahai_control', 'huahai_backup'
    ])
      AND (rolcanlogin OR rolinherit OR rolbypassrls OR rolsuper
        OR rolcreaterole OR rolcreatedb)
  ) THEN
    RAISE EXCEPTION 'service roles must be NOLOGIN NOINHERIT NOBYPASSRLS';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM pg_auth_members AS membership
    JOIN pg_roles AS member ON member.oid = membership.member
    WHERE member.rolname = 'huahai_admin_login'
  ) THEN
    RAISE EXCEPTION 'admin LOGIN must not inherit or SET ROLE through membership';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM pg_auth_members AS membership
    JOIN pg_roles AS member ON member.oid = membership.member
    WHERE member.rolname = ANY (ARRAY[
      'huahai_ingest', 'huahai_worker', 'huahai_api', 'huahai_ai',
      'huahai_inspection', 'huahai_control', 'huahai_backup'
    ])
  ) THEN
    RAISE EXCEPTION 'service roles must not inherit any parent role';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM pg_auth_members AS membership
    JOIN pg_roles AS parent ON parent.oid = membership.roleid
    JOIN pg_roles AS member ON member.oid = membership.member
    WHERE parent.rolname = ANY (ARRAY[
      'huahai_ingest', 'huahai_worker', 'huahai_api', 'huahai_ai',
      'huahai_inspection', 'huahai_control', 'huahai_backup'
    ])
      AND NOT (
        member.rolname = 'huahai_runtime'
        AND parent.rolname IN ('huahai_ingest', 'huahai_worker', 'huahai_api')
      )
  ) THEN
    RAISE EXCEPTION 'service role has an unauthorized member';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM pg_namespace AS namespace
    JOIN pg_roles AS owner_role ON owner_role.oid = namespace.nspowner
    WHERE namespace.nspname IN ('iam', 'iot')
      AND (
        owner_role.rolname <> 'huahai_schema_owner'
        OR owner_role.rolcanlogin OR owner_role.rolinherit
        OR owner_role.rolbypassrls OR owner_role.rolsuper
      )
  ) OR has_schema_privilege('huahai_admin_login', 'iam', 'CREATE')
     OR has_schema_privilege('huahai_admin_login', 'iot', 'CREATE') THEN
    RAISE EXCEPTION 'iam/iot schema ownership must be controlled NOLOGIN and exclude admin LOGIN';
  END IF;
  IF has_table_privilege('huahai_admin_login', 'iot.stations', 'SELECT')
     OR has_table_privilege('huahai_admin_login', 'iam.admin_users', 'SELECT') THEN
    RAISE EXCEPTION 'admin LOGIN unexpectedly has direct table access';
  END IF;
  IF has_table_privilege('huahai_worker', 'iot.ingest_messages', 'UPDATE')
     OR has_column_privilege('huahai_worker', 'iot.ingest_messages', 'raw_json', 'UPDATE') THEN
    RAISE EXCEPTION 'worker retains broad inbox update privilege';
  END IF;
  IF has_column_privilege('huahai_ai', 'iot.ingest_messages', 'raw_json', 'SELECT') THEN
    RAISE EXCEPTION 'AI role retains raw_json read privilege';
  END IF;
  IF has_column_privilege('huahai_control', 'iot.decision_advice', 'review_status', 'UPDATE')
     OR has_column_privilege('huahai_control', 'iot.decision_advice', 'feedback', 'UPDATE')
     OR has_table_privilege('huahai_control', 'iot.advice_reviews', 'INSERT')
     OR has_column_privilege('huahai_control', 'iot.feeding_plans', 'evidence_set_hash', 'UPDATE')
     OR has_column_privilege('huahai_control', 'iot.feeding_commands', 'status', 'UPDATE')
     OR has_table_privilege('huahai_control', 'iot.feeding_executions', 'UPDATE') THEN
    RAISE EXCEPTION 'control role retains AI approval, evidence prefill, dispatch, feedback, or receipt bypass';
  END IF;
  IF NOT has_column_privilege(
    'huahai_admin_rpc_owner', 'iot.decision_advice', 'evidence_set_hash', 'UPDATE'
  ) OR NOT has_column_privilege(
    'huahai_admin_rpc_owner', 'iot.feeding_plans', 'evidence_set_hash', 'UPDATE'
  ) THEN
    RAISE EXCEPTION 'controlled RPC owner cannot atomically freeze evidence hashes';
  END IF;
  IF (
    SELECT count(*) FROM pg_constraint
    WHERE conrelid = ANY (ARRAY[
      'iot.organizations'::regclass, 'iot.stations'::regclass,
      'iot.gateways'::regclass, 'iot.sensors'::regclass,
      'iot.metric_definitions'::regclass, 'iot.production_batches'::regclass,
      'iot.inspection_records'::regclass, 'iot.alerts'::regclass,
      'iot.decision_advice'::regclass, 'iot.feeding_plans'::regclass
    ])
      AND conname LIKE 'phase0_%_version_positive_ck'
  ) <> 10 THEN
    RAISE EXCEPTION 'version-positive CHECK constraints are missing or search_path-dependent duplicates remain';
  END IF;

  SELECT pg_get_expr(attribute.adbin, attribute.adrelid)
  INTO expected_default
  FROM pg_attrdef AS attribute
  JOIN pg_attribute AS column_definition
    ON column_definition.attrelid = attribute.adrelid
   AND column_definition.attnum = attribute.adnum
  WHERE attribute.adrelid = 'iot.organizations'::regclass
    AND column_definition.attname = 'status';
  IF expected_default NOT LIKE '%INACTIVE%' THEN
    RAISE EXCEPTION 'organization default is not fail-closed INACTIVE';
  END IF;
END
$$;

INSERT INTO iam.schema_migrations (
  migration_key, contract_checksum, status, applied_at, last_verified_at, details
) VALUES (
  '004_admin_foundation',
  encode(public.digest('004_admin_foundation:v4:2026-09-02-default-privilege-remediation', 'sha256'), 'hex'),
  'APPLIED',
  now(),
  now(),
  jsonb_build_object(
    'evidence_preserving_rollback', true,
    'admin_login_direct_table_access', false,
    'real_control_dispatch_enabled', false
  )
)
ON CONFLICT (migration_key) DO UPDATE
SET status = 'APPLIED',
    last_verified_at = excluded.last_verified_at,
    details = excluded.details
WHERE iam.schema_migrations.contract_checksum = excluded.contract_checksum;

COMMIT;
