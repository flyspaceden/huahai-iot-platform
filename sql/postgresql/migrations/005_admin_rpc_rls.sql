\set ON_ERROR_STOP on

-- Phase 1/2 production administration RPC and row-security boundary.
--
-- The shared LOGIN receives EXECUTE on an explicit RPC allow-list only.  It
-- never receives table/sequence/DDL privileges and cannot SET ROLE.  Scoped
-- operations first create a capability bound to pg_backend_pid() and the
-- current transaction id.  RLS never trusts caller-controlled GUC values.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
DECLARE expected_foundation_checksum CONSTANT TEXT := encode(public.digest(
  '004_admin_foundation:v4:2026-09-02-default-privilege-remediation',
  'sha256'
), 'hex');
BEGIN
  IF to_regclass('iam.schema_migrations') IS NULL OR NOT EXISTS (
    SELECT 1 FROM iam.schema_migrations
    WHERE migration_key = '004_admin_foundation'
      AND status = 'APPLIED'
      AND contract_checksum = expected_foundation_checksum
  ) THEN
    RAISE EXCEPTION '005 requires exact APPLIED 004_admin_foundation v4 contract';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_data_rpc_owner') THEN
    CREATE ROLE huahai_admin_data_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END
$$;

ALTER ROLE huahai_admin_data_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

CREATE SCHEMA IF NOT EXISTS admin_rpc;
ALTER SCHEMA admin_rpc OWNER TO huahai_schema_owner;
REVOKE ALL ON SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON SCHEMA admin_rpc FROM huahai_admin_login;

-- Existing configuration rows predate management truth labels.  They remain
-- explicitly unverified instead of being promoted to field telemetry.
ALTER TABLE iot.organizations
  ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'ADMIN_MANAGED',
  ADD COLUMN IF NOT EXISTS data_truth TEXT NOT NULL DEFAULT 'FIELD_UNVERIFIED',
  ADD COLUMN IF NOT EXISTS truth_label TEXT NOT NULL DEFAULT '管理建档（现场遥测未验收）',
  ADD COLUMN IF NOT EXISTS field_telemetry_verified BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE iot.stations
  ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'ADMIN_MANAGED',
  ADD COLUMN IF NOT EXISTS data_truth TEXT NOT NULL DEFAULT 'FIELD_UNVERIFIED',
  ADD COLUMN IF NOT EXISTS truth_label TEXT NOT NULL DEFAULT '管理建档（现场遥测未验收）',
  ADD COLUMN IF NOT EXISTS field_telemetry_verified BOOLEAN NOT NULL DEFAULT false;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.organizations'::regclass
      AND conname = 'phase1_organizations_data_truth_ck'
  ) THEN
    ALTER TABLE iot.organizations ADD CONSTRAINT phase1_organizations_data_truth_ck
      CHECK (data_truth IN ('TEST_ONLY', 'FIELD_UNVERIFIED', 'FIELD_VERIFIED'));
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'iot.stations'::regclass
      AND conname = 'phase1_stations_data_truth_ck'
  ) THEN
    ALTER TABLE iot.stations ADD CONSTRAINT phase1_stations_data_truth_ck
      CHECK (data_truth IN ('TEST_ONLY', 'FIELD_UNVERIFIED', 'FIELD_VERIFIED'));
  END IF;
END
$$;

-- 004 intentionally makes the authentication evidence on admin_sessions
-- immutable.  Token rotation and CSRF bootstrap therefore use an append-only
-- token history while admin_sessions remains the logical session/family row.
ALTER TABLE iam.admin_sessions ADD COLUMN IF NOT EXISTS user_version BIGINT;
UPDATE iam.admin_sessions AS session
SET user_version = users.version
FROM iam.admin_users AS users
WHERE users.user_id = session.user_id AND session.user_version IS NULL;
ALTER TABLE iam.admin_sessions ALTER COLUMN user_version SET NOT NULL;
ALTER TABLE iam.admin_sessions ALTER COLUMN user_version SET DEFAULT 1;

CREATE TABLE IF NOT EXISTS iam.admin_session_tokens (
  token_hash CHAR(64) PRIMARY KEY CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  session_id UUID NOT NULL REFERENCES iam.admin_sessions(session_id),
  csrf_hash CHAR(64) NOT NULL CHECK (csrf_hash ~ '^[0-9a-f]{64}$'),
  issued_at TIMESTAMPTZ NOT NULL,
  rotated_from_hash CHAR(64) CHECK (
    rotated_from_hash IS NULL OR rotated_from_hash ~ '^[0-9a-f]{64}$'
  ),
  rotated_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (rotated_at IS NULL OR rotated_at >= issued_at),
  CHECK (revoked_at IS NULL OR revoked_at >= issued_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS admin_session_tokens_one_current_uq
  ON iam.admin_session_tokens(session_id)
  WHERE rotated_at IS NULL AND revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS admin_session_tokens_session_idx
  ON iam.admin_session_tokens(session_id, issued_at DESC);

INSERT INTO iam.admin_session_tokens (
  token_hash, session_id, csrf_hash, issued_at, rotated_from_hash, revoked_at
)
SELECT token_hash, session_id, csrf_hash, issued_at, rotated_from_hash, revoked_at
FROM iam.admin_sessions
ON CONFLICT (token_hash) DO NOTHING;

CREATE TABLE IF NOT EXISTS iam.auth_throttles (
  throttle_key_hash CHAR(64) PRIMARY KEY
    CHECK (throttle_key_hash ~ '^[0-9a-f]{64}$'),
  window_started_at TIMESTAMPTZ NOT NULL,
  failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
  locked_until TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iam.mfa_challenges (
  challenge_hash CHAR(64) PRIMARY KEY CHECK (challenge_hash ~ '^[0-9a-f]{64}$'),
  user_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
  consumed_at TIMESTAMPTZ,
  CHECK (expires_at > created_at),
  CHECK (consumed_at IS NULL OR consumed_at >= created_at)
);

CREATE TABLE IF NOT EXISTS iam.request_capabilities (
  backend_pid INTEGER NOT NULL,
  transaction_id BIGINT NOT NULL,
  action VARCHAR(128) NOT NULL,
  actor_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  session_id UUID NOT NULL REFERENCES iam.admin_sessions(session_id),
  organization_id UUID REFERENCES iot.organizations(organization_id),
  station_id UUID REFERENCES iot.stations(station_id),
  granted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (backend_pid, transaction_id, action),
  CHECK (station_id IS NULL OR organization_id IS NOT NULL)
);
COMMENT ON TABLE iam.request_capabilities IS
  'Protected transaction capability; keyed by backend pid and txid, never by a caller-controlled GUC';

ALTER TABLE iam.security_audit_events
  ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES iot.organizations(organization_id),
  ADD COLUMN IF NOT EXISTS station_id UUID REFERENCES iot.stations(station_id),
  ADD COLUMN IF NOT EXISTS user_agent_hash CHAR(64),
  ADD COLUMN IF NOT EXISTS original_result VARCHAR(32);

CREATE OR REPLACE FUNCTION iam.reject_session_token_identity_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF NEW.token_hash IS DISTINCT FROM OLD.token_hash
     OR NEW.session_id IS DISTINCT FROM OLD.session_id
     OR NEW.issued_at IS DISTINCT FROM OLD.issued_at
     OR NEW.rotated_from_hash IS DISTINCT FROM OLD.rotated_from_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'session token identity is immutable';
  END IF;
  IF OLD.rotated_at IS NOT NULL AND NEW.rotated_at IS DISTINCT FROM OLD.rotated_at THEN
    RAISE EXCEPTION 'rotated token evidence is immutable';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
    RAISE EXCEPTION 'revoked token cannot be restored';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS admin_session_tokens_update_guard ON iam.admin_session_tokens;
CREATE TRIGGER admin_session_tokens_update_guard
  BEFORE UPDATE ON iam.admin_session_tokens
  FOR EACH ROW EXECUTE FUNCTION iam.reject_session_token_identity_mutation();
DROP TRIGGER IF EXISTS admin_session_tokens_no_delete ON iam.admin_session_tokens;
CREATE TRIGGER admin_session_tokens_no_delete
  BEFORE DELETE ON iam.admin_session_tokens
  FOR EACH ROW EXECUTE FUNCTION iam.reject_append_only_mutation();

CREATE OR REPLACE FUNCTION iam.reject_request_capability_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION 'request capabilities are transaction evidence and cannot be changed';
END
$$;
DROP TRIGGER IF EXISTS request_capabilities_no_update_delete ON iam.request_capabilities;
CREATE TRIGGER request_capabilities_no_update_delete
  BEFORE UPDATE OR DELETE ON iam.request_capabilities
  FOR EACH ROW EXECUTE FUNCTION iam.reject_request_capability_mutation();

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
    ELSE NULL
  END
$$;

CREATE OR REPLACE FUNCTION iam.authorize_request(
  session_token_hash CHAR(64),
  target_action TEXT,
  target_organization_id UUID DEFAULT NULL,
  target_station_id UUID DEFAULT NULL
)
RETURNS UUID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam, iot
AS $$
DECLARE
  required_permission_code TEXT;
  session_row RECORD;
  is_global BOOLEAN;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  required_permission_code := iam.permission_for_admin_action(target_action);
  IF required_permission_code IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:ADMIN_CAPABILITY_DISABLED';
  END IF;

  SELECT session.session_id, session.user_id, session.user_version,
         session.idle_expires_at, session.absolute_expires_at,
         session.revoked_at, session.mfa_assurance
  INTO session_row
  FROM iam.admin_session_tokens AS token
  JOIN iam.admin_sessions AS session ON session.session_id = token.session_id
  JOIN iam.admin_users AS users ON users.user_id = session.user_id
  WHERE token.token_hash = session_token_hash
    AND token.rotated_at IS NULL AND token.revoked_at IS NULL
    AND session.revoked_at IS NULL
    AND session.idle_expires_at > now() AND session.absolute_expires_at > now()
    AND users.status = 'ACTIVE' AND users.version = session.user_version
  FOR UPDATE OF session;
  IF session_row.session_id IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID';
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM iam.user_roles AS binding
    JOIN iam.roles AS role ON role.role_id = binding.role_id
    JOIN iam.role_permissions AS mapping ON mapping.role_id = role.role_id
    JOIN iam.permissions AS permission ON permission.permission_id = mapping.permission_id
    WHERE binding.user_id = session_row.user_id
      AND binding.valid_from <= now()
      AND (binding.valid_until IS NULL OR binding.valid_until > now())
      AND role.status = 'ACTIVE'
      AND permission.permission_code = required_permission_code
      AND (
        role.role_code NOT IN (
          'PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER', 'CONTROL_OPERATOR'
        ) OR session_row.mfa_assurance IN ('TOTP', 'RECOVERY_CODE')
      )
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;

  SELECT EXISTS (
    SELECT 1
    FROM iam.user_roles AS binding
    JOIN iam.roles AS role ON role.role_id = binding.role_id
    WHERE binding.user_id = session_row.user_id
      AND binding.valid_from <= now()
      AND (binding.valid_until IS NULL OR binding.valid_until > now())
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'AUDITOR')
  ) INTO is_global;

  IF target_station_id IS NOT NULL THEN
    IF target_organization_id IS NULL OR NOT EXISTS (
      SELECT 1 FROM iot.stations
      WHERE station_id = target_station_id
        AND organization_id = target_organization_id
    ) THEN
      RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
    END IF;
  END IF;
  IF target_organization_id IS NOT NULL AND NOT is_global AND NOT EXISTS (
    SELECT 1 FROM iam.user_organization_scopes AS scope
    WHERE scope.user_id = session_row.user_id
      AND scope.organization_id = target_organization_id
      AND scope.valid_from <= now()
      AND (scope.valid_until IS NULL OR scope.valid_until > now())
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
  END IF;
  IF target_station_id IS NOT NULL AND NOT is_global
     AND EXISTS (
       SELECT 1 FROM iam.user_station_scopes AS any_scope
       WHERE any_scope.user_id = session_row.user_id
         AND any_scope.valid_from <= now()
         AND (any_scope.valid_until IS NULL OR any_scope.valid_until > now())
     ) AND NOT EXISTS (
       SELECT 1 FROM iam.user_station_scopes AS scope
       WHERE scope.user_id = session_row.user_id
         AND scope.station_id = target_station_id
         AND scope.valid_from <= now()
         AND (scope.valid_until IS NULL OR scope.valid_until > now())
     ) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
  END IF;

  INSERT INTO iam.request_capabilities (
    backend_pid, transaction_id, action, actor_id, session_id,
    organization_id, station_id
  ) VALUES (
    pg_backend_pid(), txid_current(), target_action, session_row.user_id,
    session_row.session_id, target_organization_id, target_station_id
  ) ON CONFLICT DO NOTHING;
  RETURN session_row.user_id;
END
$$;

CREATE OR REPLACE FUNCTION iam.require_capability(expected_action TEXT)
RETURNS UUID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE actor UUID;
BEGIN
  SELECT actor_id INTO actor
  FROM iam.request_capabilities
  WHERE backend_pid = pg_backend_pid()
    AND transaction_id = txid_current()
    AND action = expected_action;
  IF actor IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED';
  END IF;
  RETURN actor;
END
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows(
  row_organization_id UUID,
  row_station_id UUID DEFAULT NULL
)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM iam.request_capabilities AS capability
    WHERE capability.backend_pid = pg_backend_pid()
      AND capability.transaction_id = txid_current()
      AND (
        capability.organization_id IS NULL
        OR capability.organization_id = row_organization_id
      )
      AND (
        row_station_id IS NULL
        OR capability.station_id IS NULL
        OR capability.station_id = row_station_id
      )
      AND (
        EXISTS (
          SELECT 1
          FROM iam.user_roles AS binding
          JOIN iam.roles AS role ON role.role_id = binding.role_id
          WHERE binding.user_id = capability.actor_id
            AND binding.valid_from <= now()
            AND (binding.valid_until IS NULL OR binding.valid_until > now())
            AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'AUDITOR')
        )
        OR (
          EXISTS (
            SELECT 1 FROM iam.user_organization_scopes AS scope
            WHERE scope.user_id = capability.actor_id
              AND scope.organization_id = row_organization_id
              AND scope.valid_from <= now()
              AND (scope.valid_until IS NULL OR scope.valid_until > now())
          )
          AND (
            row_station_id IS NULL
            OR NOT EXISTS (
              SELECT 1 FROM iam.user_station_scopes AS any_scope
              WHERE any_scope.user_id = capability.actor_id
                AND any_scope.valid_from <= now()
                AND (any_scope.valid_until IS NULL OR any_scope.valid_until > now())
            )
            OR EXISTS (
              SELECT 1 FROM iam.user_station_scopes AS scope
              WHERE scope.user_id = capability.actor_id
                AND scope.station_id = row_station_id
                AND scope.valid_from <= now()
                AND (scope.valid_until IS NULL OR scope.valid_until > now())
            )
          )
        )
      )
  )
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows_station(target_station_id UUID)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam, iot
AS $$
  SELECT coalesce((
    SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.stations AS station
    WHERE station.station_id = target_station_id
  ), false)
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows_gateway(target_gateway_id UUID)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam, iot
AS $$
  SELECT coalesce((
    SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.gateways AS gateway
    JOIN iot.stations AS station ON station.station_id = gateway.station_id
    WHERE gateway.gateway_id = target_gateway_id
  ), false)
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows_sensor(target_sensor_id UUID)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam, iot
AS $$
  SELECT coalesce((
    SELECT iam.capability_allows(station.organization_id, station.station_id)
    FROM iot.sensors AS sensor
    JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
    JOIN iot.stations AS station ON station.station_id = gateway.station_id
    WHERE sensor.sensor_id = target_sensor_id
  ), false)
$$;

-- Scope tables are FORCE RLS.  Existing Phase 0 trigger owner is allowed so
-- ingestion/state triggers keep their reviewed cross-table checks; the data
-- RPC owner must present the protected transaction capability.
ALTER TABLE iot.organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.organizations FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.stations ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.stations FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.gateways ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateways FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.sensors ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensors FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_credentials ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_credentials FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_calibrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_calibrations FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS admin_organizations_scope ON iot.organizations;
DROP POLICY IF EXISTS service_organizations_access ON iot.organizations;
CREATE POLICY service_organizations_access ON iot.organizations
  USING (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_api', 'huahai_backup', 'huahai_runtime'
    )
  )
  WITH CHECK (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_api', 'huahai_backup', 'huahai_runtime'
    )
  );
CREATE POLICY admin_organizations_scope ON iot.organizations
  USING (
    iam.capability_allows(organization_id, NULL)
  )
  WITH CHECK (
    iam.capability_allows(organization_id, NULL)
    OR EXISTS (
      SELECT 1 FROM iam.request_capabilities AS capability
      WHERE capability.backend_pid = pg_backend_pid()
        AND capability.transaction_id = txid_current()
        AND capability.action = 'organization.create'
        AND EXISTS (
          SELECT 1 FROM iam.user_roles AS binding
          JOIN iam.roles AS role ON role.role_id = binding.role_id
          WHERE binding.user_id = capability.actor_id
            AND role.role_code = 'PLATFORM_SUPER_ADMIN'
            AND binding.valid_from <= now()
            AND (binding.valid_until IS NULL OR binding.valid_until > now())
        )
    )
  );

DROP POLICY IF EXISTS admin_stations_scope ON iot.stations;
DROP POLICY IF EXISTS service_stations_access ON iot.stations;
CREATE POLICY service_stations_access ON iot.stations
  USING (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_ingest', 'huahai_worker',
      'huahai_api', 'huahai_ai', 'huahai_inspection', 'huahai_control',
      'huahai_backup', 'huahai_runtime'
    )
  )
  WITH CHECK (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_ingest', 'huahai_worker',
      'huahai_api', 'huahai_ai', 'huahai_inspection', 'huahai_control',
      'huahai_backup', 'huahai_runtime'
    )
  );
CREATE POLICY admin_stations_scope ON iot.stations
  USING (
    iam.capability_allows(organization_id, station_id)
  )
  WITH CHECK (
    iam.capability_allows(organization_id, station_id)
    OR iam.capability_allows(organization_id, NULL)
  );

DROP POLICY IF EXISTS admin_gateways_scope ON iot.gateways;
DROP POLICY IF EXISTS service_gateways_access ON iot.gateways;
CREATE POLICY service_gateways_access ON iot.gateways
  USING (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_ingest', 'huahai_worker',
      'huahai_api', 'huahai_control', 'huahai_backup', 'huahai_runtime'
    )
  )
  WITH CHECK (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_ingest', 'huahai_worker',
      'huahai_api', 'huahai_control', 'huahai_backup', 'huahai_runtime'
    )
  );
CREATE POLICY admin_gateways_scope ON iot.gateways
  USING (iam.capability_allows_station(station_id))
  WITH CHECK (iam.capability_allows_station(station_id));

DROP POLICY IF EXISTS admin_sensors_scope ON iot.sensors;
DROP POLICY IF EXISTS service_sensors_access ON iot.sensors;
CREATE POLICY service_sensors_access ON iot.sensors
  USING (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_ingest', 'huahai_worker',
      'huahai_api', 'huahai_ai', 'huahai_backup', 'huahai_runtime'
    )
  )
  WITH CHECK (
    current_user IN (
      'huahai_admin_rpc_owner', 'huahai_ingest', 'huahai_worker',
      'huahai_api', 'huahai_ai', 'huahai_backup', 'huahai_runtime'
    )
  );
CREATE POLICY admin_sensors_scope ON iot.sensors
  USING (iam.capability_allows_gateway(gateway_id))
  WITH CHECK (iam.capability_allows_gateway(gateway_id));

DROP POLICY IF EXISTS admin_gateway_credentials_scope ON iot.gateway_credentials;
DROP POLICY IF EXISTS service_gateway_credentials_access ON iot.gateway_credentials;
CREATE POLICY service_gateway_credentials_access ON iot.gateway_credentials
  USING (current_user IN ('huahai_admin_rpc_owner', 'huahai_backup'))
  WITH CHECK (current_user IN ('huahai_admin_rpc_owner', 'huahai_backup'));
CREATE POLICY admin_gateway_credentials_scope ON iot.gateway_credentials
  USING (iam.capability_allows_gateway(gateway_id))
  WITH CHECK (iam.capability_allows_gateway(gateway_id));

DROP POLICY IF EXISTS admin_sensor_calibrations_scope ON iot.sensor_calibrations;
DROP POLICY IF EXISTS service_sensor_calibrations_access ON iot.sensor_calibrations;
CREATE POLICY service_sensor_calibrations_access ON iot.sensor_calibrations
  USING (current_user IN ('huahai_admin_rpc_owner', 'huahai_ai', 'huahai_backup'))
  WITH CHECK (current_user IN ('huahai_admin_rpc_owner', 'huahai_ai', 'huahai_backup'));
CREATE POLICY admin_sensor_calibrations_scope ON iot.sensor_calibrations
  USING (iam.capability_allows_sensor(sensor_id))
  WITH CHECK (iam.capability_allows_sensor(sensor_id));

-- IAM/session RPCs -------------------------------------------------------

CREATE OR REPLACE FUNCTION admin_rpc.user_json(target_user_id UUID)
RETURNS JSONB
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
  SELECT jsonb_build_object(
    'user_id', users.user_id,
    'login_name', users.login_name,
    'display_name', users.display_name,
    'password_hash', users.password_hash,
    'status', users.status,
    'mfa_status', users.mfa_status,
    'version', users.version,
    'roles', coalesce((
      SELECT jsonb_agg(role.role_code ORDER BY role.role_code)
      FROM iam.user_roles AS binding
      JOIN iam.roles AS role ON role.role_id = binding.role_id
      WHERE binding.user_id = users.user_id
        AND binding.valid_from <= now()
        AND (binding.valid_until IS NULL OR binding.valid_until > now())
    ), '[]'::jsonb),
    'organization_scopes', coalesce((
      SELECT jsonb_agg(scope.organization_id::text ORDER BY scope.organization_id::text)
      FROM iam.user_organization_scopes AS scope
      WHERE scope.user_id = users.user_id
        AND scope.valid_from <= now()
        AND (scope.valid_until IS NULL OR scope.valid_until > now())
    ), '[]'::jsonb),
    'station_scopes', coalesce((
      SELECT jsonb_agg(scope.station_id::text ORDER BY scope.station_id::text)
      FROM iam.user_station_scopes AS scope
      WHERE scope.user_id = users.user_id
        AND scope.valid_from <= now()
        AND (scope.valid_until IS NULL OR scope.valid_until > now())
    ), '[]'::jsonb),
    'totp_ciphertext_hex', (
      SELECT encode(credential.secret_ciphertext, 'hex')
      FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id = users.user_id
        AND credential.confirmed_at IS NOT NULL AND credential.revoked_at IS NULL
      ORDER BY credential.confirmed_at DESC LIMIT 1
    ),
    'totp_key_version', (
      SELECT credential.key_version
      FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id = users.user_id
        AND credential.confirmed_at IS NOT NULL AND credential.revoked_at IS NULL
      ORDER BY credential.confirmed_at DESC LIMIT 1
    ),
    'last_accepted_totp_counter', coalesce((
      SELECT credential.last_accepted_counter
      FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id = users.user_id
        AND credential.confirmed_at IS NOT NULL AND credential.revoked_at IS NULL
      ORDER BY credential.confirmed_at DESC LIMIT 1
    ), -1)
  )
  FROM iam.admin_users AS users
  WHERE users.user_id = target_user_id
$$;

CREATE OR REPLACE FUNCTION admin_rpc.find_user_by_login(target_login_name TEXT)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam
AS $$
DECLARE target_user_id UUID;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  SELECT user_id INTO target_user_id FROM iam.admin_users
  WHERE lower(login_name) = lower(btrim(target_login_name));
  RETURN admin_rpc.user_json(target_user_id);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_user(target_user_id UUID)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc
AS $$
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  RETURN admin_rpc.user_json(target_user_id);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.is_login_throttled(
  target_key_hash CHAR(64), checked_at TIMESTAMPTZ
)
RETURNS BOOLEAN
LANGUAGE SQL
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
  SELECT coalesce((
    SELECT locked_until > checked_at FROM iam.auth_throttles
    WHERE throttle_key_hash = target_key_hash
  ), false)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.record_login_failure(
  target_key_hash CHAR(64), occurred_at TIMESTAMPTZ,
  window_seconds INTEGER, threshold INTEGER, lock_seconds INTEGER
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE result_row iam.auth_throttles%ROWTYPE;
BEGIN
  IF least(window_seconds, threshold, lock_seconds) <= 0 THEN
    RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
  END IF;
  INSERT INTO iam.auth_throttles (
    throttle_key_hash, window_started_at, failed_attempts, locked_until, updated_at
  ) VALUES (target_key_hash, occurred_at, 1, NULL, occurred_at)
  ON CONFLICT (throttle_key_hash) DO UPDATE SET
    window_started_at = CASE
      WHEN iam.auth_throttles.window_started_at
        < occurred_at - make_interval(secs => window_seconds)
      THEN occurred_at ELSE iam.auth_throttles.window_started_at END,
    failed_attempts = CASE
      WHEN iam.auth_throttles.window_started_at
        < occurred_at - make_interval(secs => window_seconds)
      THEN 1 ELSE iam.auth_throttles.failed_attempts + 1 END,
    locked_until = CASE
      WHEN (CASE
        WHEN iam.auth_throttles.window_started_at
          < occurred_at - make_interval(secs => window_seconds)
        THEN 1 ELSE iam.auth_throttles.failed_attempts + 1 END) >= threshold
      THEN greatest(
        coalesce(iam.auth_throttles.locked_until, occurred_at),
        occurred_at + make_interval(secs => lock_seconds)
      ) ELSE iam.auth_throttles.locked_until END,
    updated_at = occurred_at
  RETURNING * INTO result_row;
  RETURN result_row.locked_until IS NOT NULL AND result_row.locked_until > occurred_at;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.clear_login_failures(target_key_hash CHAR(64))
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
BEGIN
  UPDATE iam.auth_throttles
  SET failed_attempts = 0, locked_until = NULL,
      window_started_at = clock_timestamp(), updated_at = clock_timestamp()
  WHERE throttle_key_hash = target_key_hash;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.save_mfa_challenge(challenge JSONB)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
BEGIN
  INSERT INTO iam.mfa_challenges (
    challenge_hash, user_id, created_at, expires_at, failed_attempts, consumed_at
  ) VALUES (
    challenge ->> 'challenge_hash', (challenge ->> 'user_id')::uuid,
    (challenge ->> 'created_at')::timestamptz,
    (challenge ->> 'expires_at')::timestamptz,
    coalesce((challenge ->> 'failed_attempts')::integer, 0),
    (challenge ->> 'consumed_at')::timestamptz
  );
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_mfa_challenge(target_hash CHAR(64))
RETURNS JSONB
LANGUAGE SQL
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
  SELECT to_jsonb(challenge) FROM iam.mfa_challenges AS challenge
  WHERE challenge.challenge_hash = target_hash
$$;

CREATE OR REPLACE FUNCTION admin_rpc.record_mfa_failure(
  target_hash CHAR(64), occurred_at TIMESTAMPTZ, max_attempts INTEGER
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE challenge iam.mfa_challenges%ROWTYPE;
BEGIN
  SELECT * INTO challenge FROM iam.mfa_challenges
  WHERE challenge_hash = target_hash FOR UPDATE;
  IF challenge.challenge_hash IS NULL OR challenge.consumed_at IS NOT NULL
     OR challenge.expires_at <= occurred_at THEN
    RETURN 'INVALID';
  END IF;
  UPDATE iam.mfa_challenges
  SET failed_attempts = failed_attempts + 1,
      consumed_at = CASE WHEN failed_attempts + 1 >= max_attempts
        THEN occurred_at ELSE NULL END
  WHERE challenge_hash = target_hash
  RETURNING * INTO challenge;
  RETURN CASE WHEN challenge.consumed_at IS NULL THEN 'RETRY' ELSE 'LOCKED' END;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.complete_mfa_challenge(
  target_hash CHAR(64), accepted_counter BIGINT, occurred_at TIMESTAMPTZ
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam
AS $$
DECLARE challenge iam.mfa_challenges%ROWTYPE;
DECLARE credential iam.admin_mfa_credentials%ROWTYPE;
BEGIN
  SELECT * INTO challenge FROM iam.mfa_challenges
  WHERE challenge_hash = target_hash FOR UPDATE;
  IF challenge.challenge_hash IS NULL OR challenge.consumed_at IS NOT NULL
     OR challenge.expires_at <= occurred_at OR NOT EXISTS (
       SELECT 1 FROM iam.admin_users
       WHERE user_id = challenge.user_id AND status = 'ACTIVE'
     ) THEN
    RETURN jsonb_build_object('result', 'INVALID', 'user', NULL);
  END IF;
  SELECT * INTO credential FROM iam.admin_mfa_credentials
  WHERE user_id = challenge.user_id
    AND confirmed_at IS NOT NULL AND revoked_at IS NULL
  ORDER BY confirmed_at DESC LIMIT 1 FOR UPDATE;
  IF credential.credential_id IS NULL THEN
    RETURN jsonb_build_object('result', 'INVALID', 'user', NULL);
  END IF;
  IF credential.last_accepted_counter IS NOT NULL
     AND accepted_counter <= credential.last_accepted_counter THEN
    RETURN jsonb_build_object(
      'result', 'REPLAYED', 'user', admin_rpc.user_json(challenge.user_id)
    );
  END IF;
  UPDATE iam.admin_mfa_credentials
  SET last_accepted_counter = accepted_counter
  WHERE credential_id = credential.credential_id;
  UPDATE iam.mfa_challenges SET consumed_at = occurred_at
  WHERE challenge_hash = target_hash;
  RETURN jsonb_build_object(
    'result', 'ACCEPTED', 'user', admin_rpc.user_json(challenge.user_id)
  );
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_session(session_value JSONB)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE assurance TEXT;
BEGIN
  assurance := CASE WHEN (session_value ->> 'mfa_assurance')::boolean
    THEN 'TOTP' ELSE 'NONE' END;
  INSERT INTO iam.admin_sessions (
    session_id, session_family_id, user_id, user_version,
    token_hash, csrf_hash, issued_at, last_seen_at, idle_expires_at,
    absolute_expires_at, auth_time, mfa_assurance, rotated_from_hash,
    revoked_at, reuse_detected_at
  ) VALUES (
    (session_value ->> 'session_id')::uuid,
    (session_value ->> 'family_id')::uuid,
    (session_value ->> 'user_id')::uuid,
    (session_value ->> 'user_version')::bigint,
    session_value ->> 'token_hash', session_value ->> 'csrf_hash',
    (session_value ->> 'issued_at')::timestamptz,
    (session_value ->> 'last_seen_at')::timestamptz,
    (session_value ->> 'idle_expires_at')::timestamptz,
    (session_value ->> 'absolute_expires_at')::timestamptz,
    (session_value ->> 'auth_time')::timestamptz,
    assurance, session_value ->> 'rotated_from_hash',
    (session_value ->> 'revoked_at')::timestamptz,
    (session_value ->> 'reuse_detected_at')::timestamptz
  );
  INSERT INTO iam.admin_session_tokens (
    token_hash, session_id, csrf_hash, issued_at, rotated_from_hash, revoked_at
  ) VALUES (
    session_value ->> 'token_hash', (session_value ->> 'session_id')::uuid,
    session_value ->> 'csrf_hash', (session_value ->> 'issued_at')::timestamptz,
    session_value ->> 'rotated_from_hash', (session_value ->> 'revoked_at')::timestamptz
  );
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.resolve_session(
  target_token_hash CHAR(64), checked_at TIMESTAMPTZ
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam
AS $$
DECLARE token_row iam.admin_session_tokens%ROWTYPE;
DECLARE session_row iam.admin_sessions%ROWTYPE;
DECLARE user_row iam.admin_users%ROWTYPE;
DECLARE event_at TIMESTAMPTZ;
BEGIN
  SELECT * INTO token_row FROM iam.admin_session_tokens
  WHERE token_hash = target_token_hash FOR UPDATE;
  IF token_row.token_hash IS NULL THEN
    RETURN jsonb_build_object('state', 'UNKNOWN');
  END IF;
  SELECT * INTO session_row FROM iam.admin_sessions
  WHERE session_id = token_row.session_id FOR UPDATE;
  IF token_row.rotated_at IS NOT NULL THEN
    SELECT greatest(checked_at, clock_timestamp(), coalesce(max(token.issued_at), checked_at))
    INTO event_at
    FROM iam.admin_session_tokens AS token
    JOIN iam.admin_sessions AS family ON family.session_id = token.session_id
    WHERE family.session_family_id = session_row.session_family_id;
    UPDATE iam.admin_sessions
    SET revoked_at = coalesce(revoked_at, event_at),
        reuse_detected_at = coalesce(reuse_detected_at, event_at),
        revoke_reason = coalesce(revoke_reason, 'TOKEN_REUSE')
    WHERE session_family_id = session_row.session_family_id;
    UPDATE iam.admin_session_tokens AS token
    SET revoked_at = coalesce(token.revoked_at, event_at)
    FROM iam.admin_sessions AS family
    WHERE family.session_id = token.session_id
      AND family.session_family_id = session_row.session_family_id;
    RETURN jsonb_build_object('state', 'REUSED');
  END IF;
  IF token_row.revoked_at IS NOT NULL OR session_row.revoked_at IS NOT NULL THEN
    RETURN jsonb_build_object('state', 'REVOKED', 'session',
      admin_rpc.session_json(session_row.session_id, target_token_hash));
  END IF;
  IF session_row.idle_expires_at <= checked_at
     OR session_row.absolute_expires_at <= checked_at THEN
    UPDATE iam.admin_sessions SET revoked_at = checked_at,
      revoke_reason = 'EXPIRED' WHERE session_id = session_row.session_id;
    UPDATE iam.admin_session_tokens SET revoked_at = checked_at
      WHERE session_id = session_row.session_id AND revoked_at IS NULL;
    RETURN jsonb_build_object('state', 'EXPIRED', 'session',
      admin_rpc.session_json(session_row.session_id, target_token_hash));
  END IF;
  SELECT * INTO user_row FROM iam.admin_users
  WHERE user_id = session_row.user_id;
  IF user_row.user_id IS NULL OR user_row.status <> 'ACTIVE'
     OR user_row.version <> session_row.user_version THEN
    UPDATE iam.admin_sessions SET revoked_at = coalesce(revoked_at, checked_at),
      revoke_reason = coalesce(revoke_reason, 'USER_CHANGED')
    WHERE session_family_id = session_row.session_family_id;
    RETURN jsonb_build_object('state', 'REVOKED', 'session',
      admin_rpc.session_json(session_row.session_id, target_token_hash));
  END IF;
  RETURN jsonb_build_object(
    'state', 'ACTIVE',
    'session', admin_rpc.session_json(session_row.session_id, target_token_hash),
    'user', admin_rpc.user_json(session_row.user_id)
  );
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.session_json(
  target_session_id UUID, current_token_hash CHAR(64)
)
RETURNS JSONB
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
  SELECT jsonb_build_object(
    'session_id', session.session_id,
    'family_id', session.session_family_id,
    'user_id', session.user_id,
    'user_version', session.user_version,
    'token_hash', token.token_hash,
    'csrf_hash', token.csrf_hash,
    'issued_at', token.issued_at,
    'last_seen_at', session.last_seen_at,
    'idle_expires_at', session.idle_expires_at,
    'absolute_expires_at', session.absolute_expires_at,
    'auth_time', session.auth_time,
    'mfa_assurance', session.mfa_assurance <> 'NONE',
    'rotated_from_hash', token.rotated_from_hash,
    'revoked_at', session.revoked_at,
    'reuse_detected_at', session.reuse_detected_at
  )
  FROM iam.admin_sessions AS session
  JOIN iam.admin_session_tokens AS token ON token.session_id = session.session_id
  WHERE session.session_id = target_session_id
    AND token.token_hash = current_token_hash
$$;

CREATE OR REPLACE FUNCTION admin_rpc.touch_session(
  target_session_id UUID, checked_at TIMESTAMPTZ, target_idle_expires_at TIMESTAMPTZ
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam
AS $$
DECLARE token_hash_value CHAR(64);
BEGIN
  UPDATE iam.admin_sessions
  SET last_seen_at = greatest(last_seen_at, checked_at),
      idle_expires_at = least(target_idle_expires_at, absolute_expires_at)
  WHERE session_id = target_session_id AND revoked_at IS NULL
    AND absolute_expires_at > checked_at;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT token_hash INTO token_hash_value FROM iam.admin_session_tokens
  WHERE session_id = target_session_id AND rotated_at IS NULL AND revoked_at IS NULL;
  RETURN admin_rpc.session_json(target_session_id, token_hash_value);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.replace_session_csrf(
  target_session_id UUID, current_token_hash CHAR(64), new_csrf_hash CHAR(64),
  checked_at TIMESTAMPTZ
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam
AS $$
BEGIN
  UPDATE iam.admin_session_tokens
  SET csrf_hash = new_csrf_hash
  WHERE session_id = target_session_id AND token_hash = current_token_hash
    AND rotated_at IS NULL AND revoked_at IS NULL;
  IF NOT FOUND THEN RETURN NULL; END IF;
  UPDATE iam.admin_sessions SET last_seen_at = greatest(last_seen_at, checked_at)
  WHERE session_id = target_session_id AND revoked_at IS NULL;
  RETURN admin_rpc.session_json(target_session_id, current_token_hash);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.rotate_session(
  old_token_hash CHAR(64), replacement JSONB, checked_at TIMESTAMPTZ
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE old_token iam.admin_session_tokens%ROWTYPE;
DECLARE session_row iam.admin_sessions%ROWTYPE;
DECLARE event_at TIMESTAMPTZ;
BEGIN
  SELECT * INTO old_token FROM iam.admin_session_tokens
  WHERE token_hash = old_token_hash FOR UPDATE;
  IF old_token.token_hash IS NULL THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO session_row FROM iam.admin_sessions
  WHERE session_id = old_token.session_id FOR UPDATE;
  IF old_token.rotated_at IS NOT NULL THEN
    SELECT greatest(checked_at, clock_timestamp(), coalesce(max(token.issued_at), checked_at))
    INTO event_at
    FROM iam.admin_session_tokens AS token
    JOIN iam.admin_sessions AS family ON family.session_id = token.session_id
    WHERE family.session_family_id = session_row.session_family_id;
    UPDATE iam.admin_sessions SET revoked_at = coalesce(revoked_at, event_at),
      reuse_detected_at = coalesce(reuse_detected_at, event_at),
      revoke_reason = coalesce(revoke_reason, 'TOKEN_REUSE')
    WHERE session_family_id = session_row.session_family_id;
    UPDATE iam.admin_session_tokens AS token
    SET revoked_at = coalesce(token.revoked_at, event_at)
    FROM iam.admin_sessions AS family
    WHERE family.session_id = token.session_id
      AND family.session_family_id = session_row.session_family_id;
    RETURN 'REUSED';
  END IF;
  IF old_token.revoked_at IS NOT NULL OR session_row.revoked_at IS NOT NULL
     OR (replacement ->> 'session_id')::uuid <> session_row.session_id
     OR (replacement ->> 'family_id')::uuid <> session_row.session_family_id
     OR (replacement ->> 'user_id')::uuid <> session_row.user_id
     OR (replacement ->> 'user_version')::bigint <> session_row.user_version
     OR replacement ->> 'rotated_from_hash' <> old_token_hash THEN
    RETURN 'CONFLICT';
  END IF;
  UPDATE iam.admin_session_tokens SET rotated_at = checked_at
  WHERE token_hash = old_token_hash;
  INSERT INTO iam.admin_session_tokens (
    token_hash, session_id, csrf_hash, issued_at, rotated_from_hash
  ) VALUES (
    replacement ->> 'token_hash', session_row.session_id,
    replacement ->> 'csrf_hash', checked_at, old_token_hash
  );
  UPDATE iam.admin_sessions
  SET last_seen_at = checked_at,
      idle_expires_at = least(
        (replacement ->> 'idle_expires_at')::timestamptz,
        absolute_expires_at
      )
  WHERE session_id = session_row.session_id;
  RETURN 'ROTATED';
EXCEPTION WHEN unique_violation THEN
  RETURN 'CONFLICT';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.revoke_session(
  target_token_hash CHAR(64), checked_at TIMESTAMPTZ
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE token_row iam.admin_session_tokens%ROWTYPE;
DECLARE family_id UUID;
DECLARE event_at TIMESTAMPTZ;
BEGIN
  SELECT * INTO token_row FROM iam.admin_session_tokens
  WHERE token_hash = target_token_hash FOR UPDATE;
  IF token_row.token_hash IS NULL THEN RETURN false; END IF;
  SELECT session_family_id INTO family_id FROM iam.admin_sessions
  WHERE session_id = token_row.session_id FOR UPDATE;
  SELECT greatest(checked_at, clock_timestamp(), coalesce(max(token.issued_at), checked_at))
  INTO event_at
  FROM iam.admin_session_tokens AS token
  JOIN iam.admin_sessions AS session ON session.session_id = token.session_id
  WHERE session.session_family_id = family_id;
  IF token_row.rotated_at IS NOT NULL THEN
    UPDATE iam.admin_sessions SET revoked_at = coalesce(revoked_at, event_at),
      revoke_reason = coalesce(revoke_reason, 'TOKEN_REUSE_LOGOUT')
    WHERE session_family_id = family_id;
  ELSE
    UPDATE iam.admin_sessions SET revoked_at = coalesce(revoked_at, event_at),
      revoke_reason = coalesce(revoke_reason, 'LOGOUT')
    WHERE session_id = token_row.session_id;
  END IF;
  UPDATE iam.admin_session_tokens AS token
  SET revoked_at = coalesce(token.revoked_at, event_at)
  FROM iam.admin_sessions AS session
  WHERE session.session_id = token.session_id
    AND (session.session_id = token_row.session_id OR session.session_family_id = family_id);
  RETURN true;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.revoke_user_sessions(
  target_user_id UUID, checked_at TIMESTAMPTZ
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE affected INTEGER;
BEGIN
  UPDATE iam.admin_sessions
  SET revoked_at = checked_at, revoke_reason = 'REVOKE_ALL'
  WHERE user_id = target_user_id AND revoked_at IS NULL;
  GET DIAGNOSTICS affected = ROW_COUNT;
  UPDATE iam.admin_session_tokens AS token SET revoked_at = checked_at
  FROM iam.admin_sessions AS session
  WHERE session.session_id = token.session_id
    AND session.user_id = target_user_id AND token.revoked_at IS NULL;
  RETURN affected;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.try_inet(value TEXT)
RETURNS INET
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
BEGIN
  RETURN value::inet;
EXCEPTION WHEN invalid_text_representation THEN
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.record_security_event(event_value JSONB)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
DECLARE normalized_result TEXT;
BEGIN
  normalized_result := CASE event_value ->> 'result'
    WHEN 'DENIED' THEN 'DENIED'
    WHEN 'FAILED' THEN 'FAILED'
    WHEN 'CONFLICT' THEN 'CONFLICT'
    WHEN 'RATE_LIMITED' THEN 'RATE_LIMITED'
    ELSE 'RECORDED' END;
  INSERT INTO iam.security_audit_events (
    trace_id, actor_hint, session_hash, action, target_hint, result,
    original_result, reason_code, remote_address, organization_id, station_id,
    user_agent_hash, occurred_at
  ) VALUES (
    nullif(event_value ->> 'trace_id', '')::uuid,
    left(event_value ->> 'actor_hint', 256), NULL,
    left(event_value ->> 'action', 128), left(event_value ->> 'target_hint', 512),
    normalized_result, left(event_value ->> 'result', 32),
    left(event_value ->> 'reason_code', 96),
    admin_rpc.try_inet(nullif(event_value ->> 'remote_address', '')),
    nullif(event_value ->> 'organization_id', '')::uuid,
    nullif(event_value ->> 'station_id', '')::uuid,
    nullif(event_value ->> 'user_agent_hash', '')::char(64),
    (event_value ->> 'occurred_at')::timestamptz
  );
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.contract_status()
RETURNS JSONB
LANGUAGE SQL
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, iam
AS $$
  SELECT jsonb_build_object(
    'foundation_status', (SELECT status FROM iam.schema_migrations
      WHERE migration_key = '004_admin_foundation'),
    'foundation_checksum', (SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key = '004_admin_foundation'),
    'adapter_status', (SELECT status FROM iam.schema_migrations
      WHERE migration_key = '005_admin_rpc_rls'),
    'adapter_checksum', (SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key = '005_admin_rpc_rls'),
    'role_attributes_secure', coalesce((
      SELECT role_value.rolcanlogin
        AND NOT role_value.rolinherit
        AND NOT role_value.rolsuper
        AND NOT role_value.rolcreatedb
        AND NOT role_value.rolcreaterole
        AND NOT role_value.rolreplication
        AND NOT role_value.rolbypassrls
      FROM pg_catalog.pg_roles AS role_value
      WHERE role_value.rolname = 'huahai_admin_login'
    ), false),
    'parent_role_membership_count', (
      SELECT count(*) FROM pg_catalog.pg_auth_members AS membership
      JOIN pg_catalog.pg_roles AS member_role ON member_role.oid = membership.member
      WHERE member_role.rolname = 'huahai_admin_login'
    ),
    'login_role_grantee_count', (
      SELECT count(*) FROM pg_catalog.pg_auth_members AS membership
      JOIN pg_catalog.pg_roles AS parent_role ON parent_role.oid = membership.roleid
      WHERE parent_role.rolname = 'huahai_admin_login'
    ),
    'direct_table_access', EXISTS (
      SELECT 1 FROM pg_catalog.pg_class AS relation
      JOIN pg_catalog.pg_namespace AS namespace
        ON namespace.oid = relation.relnamespace
      WHERE namespace.nspname IN ('iam', 'iot')
        AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
        AND has_table_privilege(
          'huahai_admin_login', relation.oid,
          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'
        )
    ),
    'direct_sequence_access', EXISTS (
      SELECT 1 FROM pg_catalog.pg_sequence AS sequence_value
      JOIN pg_catalog.pg_class AS relation
        ON relation.oid = sequence_value.seqrelid
      JOIN pg_catalog.pg_namespace AS namespace
        ON namespace.oid = relation.relnamespace
      WHERE namespace.nspname IN ('iam', 'iot')
        AND has_sequence_privilege(
          'huahai_admin_login', sequence_value.seqrelid, 'USAGE,SELECT,UPDATE'
        )
    ),
    'schema_create_access', EXISTS (
      SELECT 1 FROM pg_catalog.pg_namespace AS namespace
      WHERE namespace.nspname IN ('iam', 'iot', 'admin_rpc', 'public')
        AND has_schema_privilege('huahai_admin_login', namespace.oid, 'CREATE')
    ),
    'unexpected_schema_usage', EXISTS (
      SELECT 1 FROM pg_catalog.pg_namespace AS namespace
      WHERE namespace.nspname IN ('iot', 'public')
        AND has_schema_privilege('huahai_admin_login', namespace.oid, 'USAGE')
    ),
    'database_create_access', has_database_privilege(
      'huahai_admin_login', current_database(), 'CREATE'
    ),
    'owner_global_function_defaults_secure', NOT EXISTS (
      SELECT 1 FROM pg_catalog.pg_roles AS owner_role
      WHERE owner_role.rolname IN (
        'huahai_schema_owner', 'huahai_admin_rpc_owner',
        'huahai_admin_data_rpc_owner'
      ) AND (
        NOT EXISTS (
          SELECT 1 FROM pg_catalog.pg_default_acl AS defaults
          WHERE defaults.defaclrole = owner_role.oid
            AND defaults.defaclnamespace = 0
            AND defaults.defaclobjtype = 'f'
        ) OR EXISTS (
          SELECT 1 FROM pg_catalog.pg_default_acl AS defaults,
            LATERAL aclexplode(defaults.defaclacl) AS privilege
          WHERE defaults.defaclrole = owner_role.oid
            AND defaults.defaclnamespace = 0
            AND defaults.defaclobjtype = 'f'
            AND privilege.grantee = 0
            AND privilege.privilege_type = 'EXECUTE'
        )
      )
    ),
    'transaction_capability_context', true,
    'phase1', true,
    'phase2_metadata_core', true,
    'phase2_calibration_write', false,
    'phase3_to_phase5', false
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.decrypt_totp_envelope(
  ciphertext BYTEA, envelope_key TEXT
)
RETURNS TEXT
LANGUAGE SQL
STRICT
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
  SELECT public.pgp_sym_decrypt(ciphertext, envelope_key)
$$;

-- Metadata JSON helpers and transaction/audit/idempotency helpers --------

CREATE OR REPLACE FUNCTION admin_rpc.organization_json(row_value iot.organizations)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'organization_id', row_value.organization_id, 'name', row_value.name,
    'credit_subject_ref', row_value.credit_subject_ref, 'status', row_value.status,
    'source_type', row_value.source_type, 'data_truth', row_value.data_truth,
    'truth_label', row_value.truth_label,
    'field_telemetry_verified', row_value.field_telemetry_verified,
    'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.station_json(row_value iot.stations)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, iot AS $$
  SELECT jsonb_build_object(
    'station_id', row_value.station_id, 'organization_id', row_value.organization_id,
    'station_code', row_value.station_code, 'name', row_value.name,
    'station_type', row_value.station_type, 'subtype', row_value.subtype,
    'province', row_value.province, 'city', row_value.city, 'district', row_value.district,
    'latitude', row_value.latitude, 'longitude', row_value.longitude,
    'status', row_value.status, 'source_type', row_value.source_type,
    'data_truth', row_value.data_truth, 'truth_label', row_value.truth_label,
    'field_telemetry_verified', row_value.field_telemetry_verified,
    'gateway_count', (SELECT count(*) FROM iot.gateways WHERE station_id = row_value.station_id),
    'sensor_count', (SELECT count(*) FROM iot.sensors AS sensor
      JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
      WHERE gateway.station_id = row_value.station_id),
    'batch_count', (SELECT count(*) FROM iot.production_batches
      WHERE station_id = row_value.station_id),
    'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.gateway_json(row_value iot.gateways)
RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'gateway_id', row_value.gateway_id, 'station_id', row_value.station_id,
    'gateway_code', row_value.gateway_code, 'node_id', row_value.node_id,
    'serial_no', row_value.serial_no, 'firmware_version', row_value.firmware_version,
    'auth_status', row_value.auth_status, 'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_json(row_value iot.sensors)
RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'sensor_id', row_value.sensor_id, 'gateway_id', row_value.gateway_id,
    'sensor_code', row_value.sensor_code, 'metric_code', row_value.metric_code,
    'modbus_address', row_value.modbus_address,
    'install_position', row_value.install_position, 'status', row_value.status,
    'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.credential_json(row_value iot.gateway_credentials)
RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'credential_id', row_value.credential_id, 'gateway_id', row_value.gateway_id,
    'version_no', row_value.version_no, 'credential_hash', row_value.credential_hash,
    'hash_key_version', row_value.hash_key_version, 'valid_from', row_value.valid_from,
    'valid_until', row_value.valid_until, 'created_by', row_value.created_by,
    'revoked_at', row_value.revoked_at
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_json(row_value iot.sensor_calibrations)
RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT jsonb_build_object(
    'calibration_id', row_value.calibration_id, 'sensor_id', row_value.sensor_id,
    'version_no', row_value.version_no, 'version_label', row_value.version_label,
    'parameters', row_value.parameters, 'calibrated_by', row_value.calibrated_by,
    'calibrated_at', row_value.calibrated_at, 'valid_from', row_value.valid_from,
    'due_at', row_value.due_at, 'source_type', row_value.source_type,
    'calibration_purpose', row_value.calibration_purpose,
    'quality_status', row_value.quality_status, 'evidence_hash', row_value.evidence_hash,
    'created_by', row_value.created_by, 'revoked_at', row_value.revoked_at
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.change_request_json(target_request_id UUID)
RETURNS JSONB
LANGUAGE SQL
STABLE
SET search_path = pg_catalog, iam
AS $$
  SELECT jsonb_build_object(
    'request_id', request.request_id, 'action', request.action,
    'object_type', request.object_type, 'object_id', request.object_id,
    'organization_id', request.organization_id, 'station_id', request.station_id,
    'payload', request.payload, 'payload_hash', request.payload_hash,
    'scope_hash', request.scope_hash, 'object_hash', request.evidence_hash,
    'base_version', request.base_version, 'status', request.status,
    'created_by', request.created_by, 'expires_at', request.expires_at,
    'submitted_at', request.submitted_at, 'applied_at', request.applied_at,
    'applied_by', request.applied_by, 'version', request.version,
    'reviews', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'review_id', review.review_id, 'reviewer_id', review.reviewer_id,
        'decision', review.decision, 'action', review.action,
        'object_type', review.object_type, 'object_id', review.object_id,
        'base_version', review.base_version, 'payload_hash', review.payload_hash,
        'scope_hash', review.scope_hash, 'object_hash', review.evidence_hash,
        'reviewed_at', review.reviewed_at
      ) ORDER BY review.sequence_no)
      FROM iam.change_request_reviews AS review
      WHERE review.request_id = request.request_id
    ), '[]'::jsonb)
  )
  FROM iam.change_requests AS request WHERE request.request_id = target_request_id
$$;

CREATE OR REPLACE FUNCTION admin_rpc.begin_idempotent_write(
  actor UUID, route_value TEXT, key_hash CHAR(64), request_hash_value CHAR(64)
)
RETURNS JSONB
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE existing iam.idempotency_requests%ROWTYPE;
BEGIN
  IF key_hash IS NULL THEN RETURN NULL; END IF;
  INSERT INTO iam.idempotency_requests (
    actor_id, route_key, idempotency_key_hash, request_hash, expires_at
  ) VALUES (actor, route_value, key_hash, request_hash_value, now() + interval '24 hours')
  ON CONFLICT DO NOTHING;
  IF FOUND THEN RETURN NULL; END IF;
  SELECT * INTO existing FROM iam.idempotency_requests
  WHERE actor_id = actor AND route_key = route_value
    AND idempotency_key_hash = key_hash FOR UPDATE;
  IF existing.request_hash <> request_hash_value THEN
    RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED';
  END IF;
  IF existing.status = 'SUCCEEDED' THEN
    RETURN existing.response_ref::jsonb;
  END IF;
  RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_REQUEST_IN_PROGRESS';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.finish_idempotent_write(
  actor UUID, route_value TEXT, key_hash CHAR(64), response_value JSONB
)
RETURNS VOID
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
BEGIN
  IF key_hash IS NULL THEN RETURN; END IF;
  UPDATE iam.idempotency_requests
  SET status = 'SUCCEEDED', response_ref = response_value::text,
      completed_at = clock_timestamp()
  WHERE actor_id = actor AND route_key = route_value
    AND idempotency_key_hash = key_hash AND status = 'IN_PROGRESS';
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_STATE_INVALID'; END IF;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.write_success_audit(
  actor UUID, command_value JSONB, object_type_value TEXT, object_id_value TEXT,
  before_value JSONB, after_value JSONB
)
RETURNS VOID
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  INSERT INTO iot.audit_logs (
    trace_id, actor_type, actor_id, action, object_type, object_id,
    before_hash, after_hash, context, occurred_at
  ) VALUES (
    (command_value #>> '{audit_event,trace_id}')::uuid, 'ADMIN', actor::text,
    command_value ->> 'route_key', object_type_value, object_id_value,
    CASE WHEN before_value IS NULL THEN NULL
      ELSE encode(public.digest(before_value::text, 'sha256'), 'hex') END,
    CASE WHEN after_value IS NULL THEN NULL
      ELSE encode(public.digest(after_value::text, 'sha256'), 'hex') END,
    jsonb_build_object(
      'organization_id', command_value #>> '{audit_event,organization_id}',
      'station_id', command_value #>> '{audit_event,station_id}',
      'reason_code', command_value #>> '{audit_event,reason_code}',
      'remote_address', command_value #>> '{audit_event,remote_address}',
      'user_agent_hash', command_value #>> '{audit_event,user_agent_hash}',
      'idempotency_key_hash', command_value ->> 'idempotency_key_hash'
    ),
    (command_value #>> '{audit_event,occurred_at}')::timestamptz
  );
END
$$;

-- Read RPCs -------------------------------------------------------------

CREATE OR REPLACE FUNCTION admin_rpc.list_organizations()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('organization.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.organization_json(item)
    ORDER BY item.organization_id) FROM iot.organizations AS item), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_organization(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.organizations%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('organization.read');
  SELECT * INTO item FROM iot.organizations WHERE organization_id = identifier;
  IF item.organization_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.organization_json(item);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_stations()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('station.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.station_json(item)
    ORDER BY item.station_id) FROM iot.stations AS item), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_station(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.stations%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('station.read');
  SELECT * INTO item FROM iot.stations
  WHERE station_id::text = identifier OR station_code = identifier LIMIT 1;
  IF item.station_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.station_json(item);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_gateways()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('gateway.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.gateway_json(item)
    ORDER BY item.gateway_code) FROM iot.gateways AS item), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_gateway(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.gateways%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  SELECT * INTO item FROM iot.gateways
  WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1;
  IF item.gateway_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.gateway_json(item);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_sensors()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('sensor.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.sensor_json(item)
    ORDER BY item.sensor_code) FROM iot.sensors AS item), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_sensor(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.sensors%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('sensor.read');
  SELECT * INTO item FROM iot.sensors
  WHERE sensor_id::text = identifier OR sensor_code = identifier LIMIT 1;
  IF item.sensor_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.sensor_json(item);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_metrics()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('metric.read');
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object(
    'code', code, 'name', name, 'unit', unit, 'value_type', value_type,
    'registry_status', registry_status) ORDER BY code)
    FROM iot.metric_definitions), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_gateway_credentials(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('gateway.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.credential_json(item)
    ORDER BY item.version_no) FROM iot.gateway_credentials AS item
    WHERE item.gateway_id = identifier), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_sensor_calibrations(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('sensor.read');
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.calibration_json(item)
    ORDER BY item.version_no) FROM iot.sensor_calibrations AS item
    WHERE item.sensor_id = identifier), '[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_change_request(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam AS $$
DECLARE request_value iam.change_requests%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier;
  IF request_value.request_id IS NULL THEN RETURN NULL; END IF;
  IF NOT iam.capability_allows(request_value.organization_id, request_value.station_id) THEN
    RETURN NULL;
  END IF;
  RETURN admin_rpc.change_request_json(identifier);
END
$$;

-- Write RPCs ------------------------------------------------------------

CREATE OR REPLACE FUNCTION admin_rpc.create_organization(
  name_value TEXT, credit_ref_value TEXT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE item iot.organizations%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('organization.create');
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  INSERT INTO iot.organizations (
    name, credit_subject_ref, status, source_type, data_truth,
    truth_label, field_telemetry_verified
  ) VALUES (
    name_value, credit_ref_value, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false
  ) RETURNING * INTO item;
  result := admin_rpc.organization_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'organization',
    item.organization_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.update_organization(
  identifier UUID, expected_version BIGINT, changes JSONB, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.organizations%ROWTYPE;
DECLARE item iot.organizations%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('organization.update');
  SELECT * INTO before_item FROM iot.organizations WHERE organization_id = identifier FOR UPDATE;
  IF before_item.organization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  UPDATE iot.organizations SET
    name = CASE WHEN changes ? 'name' THEN changes ->> 'name' ELSE name END,
    credit_subject_ref = CASE WHEN changes ? 'credit_subject_ref'
      THEN changes ->> 'credit_subject_ref' ELSE credit_subject_ref END
  WHERE organization_id = identifier RETURNING * INTO item;
  result := admin_rpc.organization_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'organization',
    identifier::text, admin_rpc.organization_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.transition_organization(
  identifier UUID, expected_version BIGINT, target_status TEXT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.organizations%ROWTYPE;
DECLARE item iot.organizations%ROWTYPE; DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  actor := iam.require_capability('organization.transition');
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO before_item FROM iot.organizations WHERE organization_id = identifier FOR UPDATE;
  IF before_item.organization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF target_status <> 'ACTIVE' AND EXISTS (
    SELECT 1 FROM iot.stations WHERE organization_id = identifier AND status = 'ACTIVE'
  ) THEN RAISE EXCEPTION 'HUAI_REASON:ORGANIZATION_ACTIVE_STATIONS_PRESENT'; END IF;
  UPDATE iot.organizations SET status = target_status
  WHERE organization_id = identifier RETURNING * INTO item;
  result := admin_rpc.organization_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'organization',
    identifier::text, admin_rpc.organization_json(before_item), result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_station(
  organization_id_value UUID, station_code_value TEXT, name_value TEXT,
  station_type_value TEXT, subtype_value TEXT, province_value TEXT,
  city_value TEXT, district_value TEXT, latitude_value DOUBLE PRECISION,
  longitude_value DOUBLE PRECISION, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE item iot.stations%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('station.create');
  IF NOT EXISTS (
    SELECT 1 FROM iam.user_roles AS binding
    JOIN iam.roles AS role ON role.role_id = binding.role_id
    WHERE binding.user_id = actor
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN')
      AND binding.valid_from <= now()
      AND (binding.valid_until IS NULL OR binding.valid_until > now())
  ) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.organizations WHERE organization_id = organization_id_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  INSERT INTO iot.stations (
    organization_id, station_code, name, station_type, subtype, province,
    city, district, latitude, longitude, status, source_type, data_truth,
    truth_label, field_telemetry_verified
  ) VALUES (
    organization_id_value, station_code_value, name_value, station_type_value,
    subtype_value, province_value, city_value, district_value, latitude_value,
    longitude_value, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false
  ) RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:STATION_CODE_CONFLICT';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.update_station(
  identifier TEXT, expected_version BIGINT, changes JSONB, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.stations%ROWTYPE;
DECLARE item iot.stations%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('station.update');
  SELECT * INTO before_item FROM iot.stations
  WHERE station_id::text = identifier OR station_code = identifier LIMIT 1 FOR UPDATE;
  IF before_item.station_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  UPDATE iot.stations SET
    name = CASE WHEN changes ? 'name' THEN changes ->> 'name' ELSE name END,
    station_type = CASE WHEN changes ? 'station_type' THEN changes ->> 'station_type' ELSE station_type END,
    subtype = CASE WHEN changes ? 'subtype' THEN changes ->> 'subtype' ELSE subtype END,
    province = CASE WHEN changes ? 'province' THEN changes ->> 'province' ELSE province END,
    city = CASE WHEN changes ? 'city' THEN changes ->> 'city' ELSE city END,
    district = CASE WHEN changes ? 'district' THEN changes ->> 'district' ELSE district END,
    latitude = CASE WHEN changes ? 'latitude' THEN (changes ->> 'latitude')::numeric ELSE latitude END,
    longitude = CASE WHEN changes ? 'longitude' THEN (changes ->> 'longitude')::numeric ELSE longitude END
  WHERE station_id = before_item.station_id RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, admin_rpc.station_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.transition_station(
  identifier TEXT, expected_version BIGINT, target_status TEXT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.stations%ROWTYPE;
DECLARE item iot.stations%ROWTYPE; DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  actor := iam.require_capability('station.transition');
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO before_item FROM iot.stations
  WHERE station_id::text = identifier OR station_code = identifier LIMIT 1 FOR UPDATE;
  IF before_item.station_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF target_status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.organizations
    WHERE organization_id = before_item.organization_id AND status = 'ACTIVE'
  ) THEN RAISE EXCEPTION 'HUAI_REASON:STATION_ACTIVE_ORGANIZATION_REQUIRED'; END IF;
  IF target_status <> 'ACTIVE' AND EXISTS (
    SELECT 1 FROM iot.gateways WHERE station_id = before_item.station_id AND auth_status = 'ACTIVE'
  ) THEN RAISE EXCEPTION 'HUAI_REASON:STATION_ACTIVE_GATEWAYS_PRESENT'; END IF;
  IF target_status <> 'ACTIVE' AND EXISTS (
    SELECT 1 FROM iot.sensors AS sensor JOIN iot.gateways AS gateway
      ON gateway.gateway_id = sensor.gateway_id
    WHERE gateway.station_id = before_item.station_id AND sensor.status = 'ACTIVE'
  ) THEN RAISE EXCEPTION 'HUAI_REASON:STATION_ACTIVE_SENSORS_PRESENT'; END IF;
  UPDATE iot.stations SET status = target_status
  WHERE station_id = before_item.station_id RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, admin_rpc.station_json(before_item), result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_gateway(
  station_id_value TEXT, gateway_code_value TEXT, node_id_value TEXT,
  serial_no_value TEXT, firmware_version_value TEXT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE station_value iot.stations%ROWTYPE;
DECLARE item iot.gateways%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('gateway.create');
  SELECT * INTO station_value FROM iot.stations
  WHERE station_id::text = station_id_value OR station_code = station_id_value LIMIT 1;
  IF station_value.station_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  INSERT INTO iot.gateways (
    station_id, gateway_code, node_id, serial_no, firmware_version, auth_status
  ) VALUES (
    station_value.station_id, gateway_code_value, node_id_value,
    serial_no_value, firmware_version_value, 'PENDING'
  ) RETURNING * INTO item;
  result := admin_rpc.gateway_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'gateway',
    item.gateway_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN
  IF EXISTS (SELECT 1 FROM iot.gateways WHERE gateway_code = gateway_code_value) THEN
    RAISE EXCEPTION 'HUAI_REASON:GATEWAY_CODE_CONFLICT';
  ELSIF EXISTS (SELECT 1 FROM iot.gateways WHERE node_id = node_id_value) THEN
    RAISE EXCEPTION 'HUAI_REASON:GATEWAY_NODE_ID_CONFLICT';
  ELSE RAISE EXCEPTION 'HUAI_REASON:GATEWAY_SERIAL_CONFLICT'; END IF;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.update_gateway(
  identifier TEXT, expected_version BIGINT, changes JSONB, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.gateways%ROWTYPE;
DECLARE item iot.gateways%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('gateway.update');
  SELECT * INTO before_item FROM iot.gateways
  WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1 FOR UPDATE;
  IF before_item.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF before_item.auth_status = 'REVOKED' THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_REVOKED_IMMUTABLE'; END IF;
  UPDATE iot.gateways SET
    serial_no = CASE WHEN changes ? 'serial_no' THEN changes ->> 'serial_no' ELSE serial_no END,
    firmware_version = CASE WHEN changes ? 'firmware_version'
      THEN changes ->> 'firmware_version' ELSE firmware_version END
  WHERE gateway_id = before_item.gateway_id RETURNING * INTO item;
  result := admin_rpc.gateway_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'gateway',
    item.gateway_id::text, admin_rpc.gateway_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_SERIAL_CONFLICT';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.quarantine_gateway(
  identifier TEXT, expected_version BIGINT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.gateways%ROWTYPE;
DECLARE item iot.gateways%ROWTYPE; DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  actor := iam.require_capability('gateway.quarantine');
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO before_item FROM iot.gateways
  WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1 FOR UPDATE;
  IF before_item.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF before_item.auth_status NOT IN ('PENDING', 'ACTIVE')
    THEN RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;
  IF EXISTS (SELECT 1 FROM iot.sensors
    WHERE gateway_id = before_item.gateway_id AND status = 'ACTIVE')
    THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_ACTIVE_SENSORS_PRESENT'; END IF;
  UPDATE iot.gateways SET auth_status = 'QUARANTINED'
  WHERE gateway_id = before_item.gateway_id RETURNING * INTO item;
  result := admin_rpc.gateway_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'gateway',
    item.gateway_id::text, admin_rpc.gateway_json(before_item), result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_gateway_credential(
  identifier TEXT, credential_hash_value CHAR(64), key_version_value TEXT,
  valid_from_value TIMESTAMPTZ, valid_until_value TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE gateway_value iot.gateways%ROWTYPE;
DECLARE item iot.gateway_credentials%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('gateway.credential.register_hash');
  SELECT * INTO gateway_value FROM iot.gateways
  WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1 FOR UPDATE;
  IF gateway_value.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF gateway_value.auth_status = 'REVOKED' THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_REVOKED_IMMUTABLE'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF EXISTS (SELECT 1 FROM iot.gateway_credentials
    WHERE gateway_id = gateway_value.gateway_id AND revoked_at IS NULL)
    THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_CREDENTIAL_CURRENT_EXISTS'; END IF;
  IF valid_until_value IS NOT NULL AND valid_until_value <= valid_from_value
    THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_CREDENTIAL_VALIDITY_INVALID'; END IF;
  INSERT INTO iot.gateway_credentials (
    gateway_id, version_no, credential_hash, hash_key_version,
    valid_from, valid_until, created_by
  ) VALUES (
    gateway_value.gateway_id,
    coalesce((SELECT max(version_no) FROM iot.gateway_credentials
      WHERE gateway_id = gateway_value.gateway_id), 0) + 1,
    credential_hash_value, key_version_value, valid_from_value,
    valid_until_value, actor
  ) RETURNING * INTO item;
  result := admin_rpc.credential_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'gateway_credential',
    item.credential_id::text, NULL, result - 'credential_hash');
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.create_sensor(
  gateway_id_value TEXT, sensor_code_value TEXT, metric_code_value INTEGER,
  modbus_address_value INTEGER, install_position_value TEXT, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE gateway_value iot.gateways%ROWTYPE;
DECLARE item iot.sensors%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('sensor.create');
  SELECT * INTO gateway_value FROM iot.gateways
  WHERE gateway_id::text = gateway_id_value OR gateway_code = gateway_id_value LIMIT 1;
  IF gateway_value.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.metric_definitions
    WHERE code = metric_code_value AND registry_status = 'ACTIVE')
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_NOT_ACTIVE'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  INSERT INTO iot.sensors (
    gateway_id, sensor_code, metric_code, modbus_address, install_position, status
  ) VALUES (
    gateway_value.gateway_id, sensor_code_value, metric_code_value,
    modbus_address_value, install_position_value, 'INACTIVE'
  ) RETURNING * INTO item;
  result := admin_rpc.sensor_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'sensor',
    item.sensor_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN
  IF EXISTS (SELECT 1 FROM iot.sensors WHERE sensor_code = sensor_code_value) THEN
    RAISE EXCEPTION 'HUAI_REASON:SENSOR_CODE_CONFLICT';
  ELSE RAISE EXCEPTION 'HUAI_REASON:SENSOR_ADDRESS_CONFLICT'; END IF;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.update_sensor(
  identifier TEXT, expected_version BIGINT, changes JSONB, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.sensors%ROWTYPE;
DECLARE item iot.sensors%ROWTYPE; DECLARE result JSONB;
DECLARE target_gateway UUID; DECLARE target_metric INTEGER;
BEGIN
  actor := iam.require_capability('sensor.update');
  SELECT * INTO before_item FROM iot.sensors
  WHERE sensor_id::text = identifier OR sensor_code = identifier LIMIT 1 FOR UPDATE;
  IF before_item.sensor_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  target_gateway := before_item.gateway_id;
  IF changes ? 'gateway_id' THEN
    SELECT gateway_id INTO target_gateway FROM iot.gateways
    WHERE gateway_id::text = changes ->> 'gateway_id'
       OR gateway_code = changes ->> 'gateway_id' LIMIT 1;
    IF target_gateway IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  END IF;
  target_metric := coalesce((changes ->> 'metric_code')::integer, before_item.metric_code);
  IF NOT EXISTS (SELECT 1 FROM iot.metric_definitions
    WHERE code = target_metric AND registry_status = 'ACTIVE')
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_NOT_ACTIVE'; END IF;
  IF (target_gateway <> before_item.gateway_id OR target_metric <> before_item.metric_code)
     AND before_item.status <> 'INACTIVE'
    THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_INACTIVE_REQUIRED'; END IF;
  UPDATE iot.sensors SET gateway_id = target_gateway, metric_code = target_metric,
    modbus_address = CASE WHEN changes ? 'modbus_address'
      THEN (changes ->> 'modbus_address')::smallint ELSE modbus_address END,
    install_position = CASE WHEN changes ? 'install_position'
      THEN changes ->> 'install_position' ELSE install_position END
  WHERE sensor_id = before_item.sensor_id RETURNING * INTO item;
  result := admin_rpc.sensor_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'sensor',
    item.sensor_id::text, admin_rpc.sensor_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_ADDRESS_CONFLICT';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.transition_sensor(
  identifier TEXT, expected_version BIGINT, target_status TEXT,
  checked_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE before_item iot.sensors%ROWTYPE;
DECLARE item iot.sensors%ROWTYPE; DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  actor := iam.require_capability('sensor.transition');
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO before_item FROM iot.sensors
  WHERE sensor_id::text = identifier OR sensor_code = identifier LIMIT 1 FOR UPDATE;
  IF before_item.sensor_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF target_status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.gateways AS gateway
    JOIN iot.stations AS station ON station.station_id = gateway.station_id
    WHERE gateway.gateway_id = before_item.gateway_id
      AND gateway.auth_status = 'ACTIVE' AND station.status = 'ACTIVE'
  ) THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_ACTIVE_GATEWAY_REQUIRED'; END IF;
  IF target_status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.sensor_calibrations AS calibration
    WHERE calibration.sensor_id = before_item.sensor_id
      AND calibration.revoked_at IS NULL
      AND calibration.source_type <> 'LEGACY_IMPORT'
      AND calibration.calibration_purpose = 'SENSOR_MEASUREMENT'
      AND calibration.quality_status = 'VERIFIED'
      AND calibration.valid_from <= checked_at AND calibration.due_at > checked_at
  ) THEN RAISE EXCEPTION 'HUAI_REASON:SENSOR_VALID_CALIBRATION_REQUIRED'; END IF;
  UPDATE iot.sensors SET status = target_status
  WHERE sensor_id = before_item.sensor_id RETURNING * INTO item;
  result := admin_rpc.sensor_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'sensor',
    item.sensor_id::text, admin_rpc.sensor_json(before_item), result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- Maker-checker for gateway activation/revocation.  The existing API contract
-- does not carry an intended checker, so creation deterministically binds the
-- first currently eligible scoped checker.  If none exists, creation fails.
CREATE OR REPLACE FUNCTION admin_rpc.create_gateway_change_request(
  action_value TEXT, identifier TEXT, base_version_value BIGINT,
  payload_value JSONB, expires_at_value TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE gateway_value iot.gateways%ROWTYPE;
DECLARE station_value iot.stations%ROWTYPE; DECLARE checker UUID;
DECLARE effective_payload JSONB; DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE object_hash_value CHAR(64);
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability(action_value);
  IF action_value NOT IN ('gateway.activate', 'gateway.revoke')
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_UNSUPPORTED'; END IF;
  SELECT * INTO gateway_value FROM iot.gateways
  WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1 FOR UPDATE;
  IF gateway_value.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF gateway_value.version <> base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id = gateway_value.station_id;
  IF expires_at_value <= now() THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRY_INVALID'; END IF;
  IF payload_value ->> 'target_status' <> (CASE action_value
    WHEN 'gateway.activate' THEN 'ACTIVE' ELSE 'REVOKED' END)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_PAYLOAD_INVALID'; END IF;
  IF action_value = 'gateway.revoke' AND btrim(coalesce(payload_value ->> 'reason', '')) = ''
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REASON_REQUIRED'; END IF;
  IF payload_value - 'target_status' - 'reason' <> '{}'::jsonb
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_PAYLOAD_INVALID'; END IF;

  effective_payload := payload_value;
  IF action_value = 'gateway.activate' THEN
    SELECT effective_payload || jsonb_build_object(
      'credential_version_no', credential.version_no,
      'credential_binding_hash', encode(public.digest(jsonb_build_object(
        'credential_id', credential.credential_id,
        'gateway_id', credential.gateway_id,
        'version_no', credential.version_no,
        'credential_hash', credential.credential_hash,
        'hash_key_version', credential.hash_key_version,
        'valid_from', credential.valid_from,
        'valid_until', credential.valid_until,
        'revoked_at', credential.revoked_at
      )::text, 'sha256'), 'hex'),
      'credential_set_hash', (
        SELECT encode(public.digest(coalesce(string_agg(
          credential_all.credential_id::text || ':' || credential_all.credential_hash,
          '|' ORDER BY credential_all.version_no
        ), ''), 'sha256'), 'hex')
        FROM iot.gateway_credentials AS credential_all
        WHERE credential_all.gateway_id = gateway_value.gateway_id
      )
    ) INTO effective_payload
    FROM iot.gateway_credentials AS credential
    WHERE credential.gateway_id = gateway_value.gateway_id
      AND credential.revoked_at IS NULL
      AND credential.valid_from <= now()
      AND (credential.valid_until IS NULL OR credential.valid_until > now())
    ORDER BY credential.version_no DESC LIMIT 1;
    IF effective_payload IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_VALID_CREDENTIAL_REQUIRED'; END IF;
  END IF;

  SELECT binding.user_id INTO checker
  FROM iam.user_roles AS binding
  JOIN iam.roles AS role ON role.role_id = binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id = role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id = mapping.permission_id
  JOIN iam.admin_users AS users ON users.user_id = binding.user_id
  WHERE binding.user_id <> actor AND users.status = 'ACTIVE'
    AND binding.valid_from <= now()
    AND (binding.valid_until IS NULL OR binding.valid_until > now())
    AND permission.permission_code = iam.permission_for_admin_action(action_value)
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id = binding.user_id
          AND scope.organization_id = station_value.organization_id
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id = binding.user_id
          AND any_scope.valid_from <= now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until > now()))
      OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
        WHERE scope.user_id = binding.user_id AND scope.station_id = station_value.station_id
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
  ORDER BY binding.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;

  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  payload_hash_value := encode(public.digest(effective_payload::text, 'sha256'), 'hex');
  scope_hash_value := encode(public.digest(jsonb_build_object(
    'organization_id', station_value.organization_id,
    'station_id', station_value.station_id
  )::text, 'sha256'), 'hex');
  object_hash_value := encode(public.digest(admin_rpc.gateway_json(gateway_value)::text, 'sha256'), 'hex');
  INSERT INTO iam.change_requests (
    action, object_type, object_id, organization_id, station_id,
    payload, payload_hash, base_version, scope_hash, evidence_hash,
    approval_policy, expires_at, created_by, intended_applier_id
  ) VALUES (
    action_value, 'gateway', gateway_value.gateway_code,
    station_value.organization_id, station_value.station_id, effective_payload,
    payload_hash_value, base_version_value, scope_hash_value, object_hash_value,
    '{"required_approvals":1}'::jsonb, expires_at_value, actor, checker
  ) RETURNING * INTO request_value;
  result := admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    request_value.request_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.submit_change_request(
  identifier UUID, actor_value UUID, occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  SELECT action INTO request_value.action FROM iam.change_requests WHERE request_id = identifier;
  actor := iam.require_capability(request_value.action);
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.created_by <> actor THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_MAKER_REQUIRED'; END IF;
  IF request_value.expires_at <= occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.status <> 'DRAFT' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  UPDATE iam.change_requests SET status = 'PENDING_REVIEW',
    submitted_by = actor, submitted_at = occurred_at
  WHERE request_id = identifier;
  result := admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    identifier::text, admin_rpc.change_request_json(identifier), result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.review_change_request(
  identifier UUID, reviewer_value UUID, decision_value TEXT,
  supplied_payload_hash CHAR(64), occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF request_value.status <> 'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.created_by = actor THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN'; END IF;
  IF request_value.intended_applier_id <> actor THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  INSERT INTO iam.change_request_reviews (
    request_id, reviewer_id, sequence_no, decision, action, object_type,
    object_id, organization_id, station_id, base_version, payload_hash,
    scope_hash, evidence_hash, plan_hash, intended_applier_id, reviewed_at
  ) VALUES (
    identifier, actor, 1, decision_value, request_value.action,
    request_value.object_type, request_value.object_id,
    request_value.organization_id, request_value.station_id,
    request_value.base_version, request_value.payload_hash,
    request_value.scope_hash, request_value.evidence_hash,
    request_value.plan_hash, request_value.intended_applier_id, occurred_at
  );
  UPDATE iam.change_requests SET status = CASE decision_value
    WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END
  WHERE request_id = identifier;
  result := admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    identifier::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED';
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.apply_gateway_change_request(
  identifier UUID, actor_value UUID, supplied_payload_hash CHAR(64),
  expected_action_value TEXT, expected_object_id_value TEXT,
  occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE gateway_value iot.gateways%ROWTYPE; DECLARE before_gateway JSONB;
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
  IF request_value.status = 'APPLIED' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status <> 'APPROVED' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.intended_applier_id <> actor OR request_value.created_by = actor
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF expected_action_value IS NOT NULL AND request_value.action <> expected_action_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  IF expected_object_id_value IS NOT NULL AND request_value.object_id <> expected_object_id_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_MISMATCH'; END IF;
  SELECT * INTO gateway_value FROM iot.gateways
  WHERE gateway_code = request_value.object_id FOR UPDATE;
  IF gateway_value.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF gateway_value.version <> request_value.base_version
     OR encode(public.digest(admin_rpc.gateway_json(gateway_value)::text, 'sha256'), 'hex')
       <> request_value.evidence_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED'; END IF;
  before_gateway := admin_rpc.gateway_json(gateway_value);
  result_hash := encode(public.digest(jsonb_build_object(
    'request_id', identifier, 'gateway_id', gateway_value.gateway_id,
    'target_status', request_value.payload ->> 'target_status',
    'applied_by', actor
  )::text, 'sha256'), 'hex');
  UPDATE iam.change_requests SET status = 'APPLIED', applied_by = actor,
    applied_at = occurred_at, application_result_hash = result_hash,
    apply_result_ref = gateway_value.gateway_id::text
  WHERE request_id = identifier;
  UPDATE iot.gateways SET auth_status = request_value.payload ->> 'target_status'
  WHERE gateway_id = gateway_value.gateway_id RETURNING * INTO gateway_value;
  PERFORM iam.consume_applied_change_request(
    identifier, request_value.action, request_value.object_type,
    request_value.object_id, request_value.organization_id,
    request_value.station_id, request_value.base_version,
    request_value.payload_hash, request_value.scope_hash,
    request_value.evidence_hash, actor, result_hash
  );
  result := jsonb_build_object(
    'change_request', admin_rpc.change_request_json(identifier),
    'gateway', admin_rpc.gateway_json(gateway_value)
  );
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'gateway',
    gateway_value.gateway_id::text, before_gateway, admin_rpc.gateway_json(gateway_value));
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.list_audit_events()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iam AS $$
BEGIN
  PERFORM iam.require_capability('audit.read');
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object(
    'event_id', event.event_id::text, 'trace_id', event.trace_id::text,
    'actor_hint', event.actor_hint, 'action', event.action,
    'target_hint', event.target_hint, 'result', event.original_result,
    'reason_code', event.reason_code, 'occurred_at', event.occurred_at,
    'organization_id', event.organization_id, 'station_id', event.station_id,
    'remote_address', event.remote_address::text,
    'user_agent_hash', event.user_agent_hash
  ) ORDER BY event.occurred_at DESC, event.event_id DESC)
  FROM iam.security_audit_events AS event), '[]'::jsonb);
END
$$;

-- Ownership and least privilege ----------------------------------------

GRANT USAGE ON SCHEMA iam, iot, public, admin_rpc TO huahai_admin_rpc_owner;
GRANT USAGE ON SCHEMA iam, iot, public, admin_rpc TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT, UPDATE ON TABLE
  iam.admin_sessions, iam.admin_session_tokens, iam.auth_throttles,
  iam.mfa_challenges, iam.security_audit_events
TO huahai_admin_rpc_owner;
GRANT SELECT ON TABLE iam.schema_migrations TO huahai_admin_rpc_owner;
GRANT SELECT ON TABLE iam.permissions, iam.role_permissions
TO huahai_admin_rpc_owner;
GRANT UPDATE (last_accepted_counter) ON TABLE iam.admin_mfa_credentials
TO huahai_admin_rpc_owner;
GRANT SELECT, INSERT ON TABLE iam.request_capabilities
TO huahai_admin_rpc_owner;
GRANT USAGE, SELECT ON SEQUENCE iam.security_audit_events_event_id_seq
TO huahai_admin_rpc_owner;
GRANT SELECT ON TABLE iam.request_capabilities TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iam.security_audit_events TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT, UPDATE ON TABLE iam.idempotency_requests,
  iam.change_requests TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON TABLE iam.change_request_reviews,
  iam.change_request_applications TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iam.admin_users, iam.admin_mfa_credentials,
  iam.roles, iam.permissions, iam.user_roles, iam.role_permissions,
  iam.user_organization_scopes, iam.user_station_scopes
TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT, UPDATE ON TABLE iot.organizations, iot.stations,
  iot.gateways, iot.sensors TO huahai_admin_data_rpc_owner;
GRANT SELECT, INSERT ON TABLE iot.gateway_credentials TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iot.sensor_calibrations, iot.metric_definitions,
  iot.production_batches TO huahai_admin_data_rpc_owner;
GRANT INSERT ON TABLE iot.audit_logs TO huahai_admin_data_rpc_owner;
GRANT USAGE, SELECT ON SEQUENCE iot.audit_logs_audit_id_seq
TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION public.digest(TEXT, TEXT) TO huahai_admin_data_rpc_owner;

DO $$
DECLARE function_row RECORD;
BEGIN
  FOR function_row IN
    SELECT namespace.nspname, procedure.proname,
           pg_get_function_identity_arguments(procedure.oid) AS args
    FROM pg_proc AS procedure
    JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'admin_rpc'
      AND procedure.proname NOT IN (
        'find_user_by_login', 'get_user', 'is_login_throttled',
        'record_login_failure', 'clear_login_failures', 'save_mfa_challenge',
        'get_mfa_challenge', 'record_mfa_failure', 'complete_mfa_challenge',
        'create_session', 'resolve_session', 'touch_session',
        'replace_session_csrf', 'rotate_session', 'revoke_session',
        'revoke_user_sessions', 'record_security_event', 'contract_status',
        'decrypt_totp_envelope', 'try_inet'
      )
  LOOP
    EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_data_rpc_owner',
      function_row.nspname, function_row.proname, function_row.args);
  END LOOP;
  FOR function_row IN
    SELECT namespace.nspname, procedure.proname,
           pg_get_function_identity_arguments(procedure.oid) AS args
    FROM pg_proc AS procedure
    JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'admin_rpc'
      AND procedure.proname IN (
        'find_user_by_login', 'get_user', 'is_login_throttled',
        'record_login_failure', 'clear_login_failures', 'save_mfa_challenge',
        'get_mfa_challenge', 'record_mfa_failure', 'complete_mfa_challenge',
        'create_session', 'resolve_session', 'touch_session',
        'replace_session_csrf', 'rotate_session', 'revoke_session',
        'revoke_user_sessions', 'record_security_event', 'contract_status',
        'decrypt_totp_envelope', 'try_inet',
        'user_json', 'session_json'
      )
  LOOP
    EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_rpc_owner',
      function_row.nspname, function_row.proname, function_row.args);
  END LOOP;
END
$$;

ALTER FUNCTION iam.authorize_request(CHAR, TEXT, UUID, UUID)
  OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.require_capability(TEXT) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows(UUID, UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_station(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_gateway(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.capability_allows_sensor(UUID) OWNER TO huahai_admin_rpc_owner;

REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM huahai_admin_login;
REVOKE ALL ON FUNCTION iam.authorize_request(CHAR, TEXT, UUID, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION iam.require_capability(TEXT) FROM PUBLIC, huahai_admin_login;
REVOKE ALL ON FUNCTION iam.capability_allows(UUID, UUID) FROM PUBLIC, huahai_admin_login;
REVOKE ALL ON FUNCTION iam.capability_allows_station(UUID)
  FROM PUBLIC, huahai_admin_login;
REVOKE ALL ON FUNCTION iam.capability_allows_gateway(UUID)
  FROM PUBLIC, huahai_admin_login;
REVOKE ALL ON FUNCTION iam.capability_allows_sensor(UUID)
  FROM PUBLIC, huahai_admin_login;

GRANT EXECUTE ON FUNCTION iam.require_capability(TEXT),
  iam.capability_allows(UUID, UUID),
  iam.capability_allows_station(UUID),
  iam.capability_allows_gateway(UUID),
  iam.capability_allows_sensor(UUID),
  iam.consume_applied_change_request(
    UUID, TEXT, TEXT, TEXT, UUID, UUID, BIGINT, CHAR, CHAR, CHAR, UUID, CHAR
  )
TO huahai_admin_data_rpc_owner;
GRANT USAGE ON SCHEMA iam TO huahai_ingest, huahai_worker, huahai_api,
  huahai_ai, huahai_inspection, huahai_control, huahai_backup;
GRANT EXECUTE ON FUNCTION iam.capability_allows(UUID, UUID),
  iam.capability_allows_station(UUID),
  iam.capability_allows_gateway(UUID),
  iam.capability_allows_sensor(UUID)
TO huahai_ingest, huahai_worker, huahai_api, huahai_ai,
  huahai_inspection, huahai_control, huahai_backup;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_runtime') THEN
    GRANT USAGE ON SCHEMA iam TO huahai_runtime;
    GRANT EXECUTE ON FUNCTION iam.capability_allows(UUID, UUID),
      iam.capability_allows_station(UUID),
      iam.capability_allows_gateway(UUID),
      iam.capability_allows_sensor(UUID)
      TO huahai_runtime;
  END IF;
END
$$;

GRANT USAGE ON SCHEMA iam, admin_rpc TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.authorize_request(CHAR, TEXT, UUID, UUID)
  TO huahai_admin_login;

-- Explicit public adapter allow-list. Helper functions remain non-callable.
GRANT EXECUTE ON FUNCTION
  admin_rpc.find_user_by_login(TEXT), admin_rpc.get_user(UUID),
  admin_rpc.is_login_throttled(CHAR, TIMESTAMPTZ),
  admin_rpc.record_login_failure(CHAR, TIMESTAMPTZ, INTEGER, INTEGER, INTEGER),
  admin_rpc.clear_login_failures(CHAR), admin_rpc.save_mfa_challenge(JSONB),
  admin_rpc.get_mfa_challenge(CHAR),
  admin_rpc.record_mfa_failure(CHAR, TIMESTAMPTZ, INTEGER),
  admin_rpc.complete_mfa_challenge(CHAR, BIGINT, TIMESTAMPTZ),
  admin_rpc.create_session(JSONB),
  admin_rpc.resolve_session(CHAR, TIMESTAMPTZ),
  admin_rpc.touch_session(UUID, TIMESTAMPTZ, TIMESTAMPTZ),
  admin_rpc.replace_session_csrf(UUID, CHAR, CHAR, TIMESTAMPTZ),
  admin_rpc.rotate_session(CHAR, JSONB, TIMESTAMPTZ),
  admin_rpc.revoke_session(CHAR, TIMESTAMPTZ),
  admin_rpc.revoke_user_sessions(UUID, TIMESTAMPTZ),
  admin_rpc.record_security_event(JSONB), admin_rpc.contract_status(),
  admin_rpc.decrypt_totp_envelope(BYTEA, TEXT),
  admin_rpc.list_organizations(), admin_rpc.get_organization(UUID),
  admin_rpc.list_stations(), admin_rpc.get_station(TEXT),
  admin_rpc.list_gateways(), admin_rpc.get_gateway(TEXT),
  admin_rpc.list_sensors(), admin_rpc.get_sensor(TEXT),
  admin_rpc.list_metrics(), admin_rpc.list_gateway_credentials(UUID),
  admin_rpc.list_sensor_calibrations(UUID), admin_rpc.get_change_request(UUID),
  admin_rpc.create_organization(TEXT, TEXT, JSONB),
  admin_rpc.update_organization(UUID, BIGINT, JSONB, JSONB),
  admin_rpc.transition_organization(UUID, BIGINT, TEXT, JSONB),
  admin_rpc.create_station(UUID, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT,
    DOUBLE PRECISION, DOUBLE PRECISION, JSONB),
  admin_rpc.update_station(TEXT, BIGINT, JSONB, JSONB),
  admin_rpc.transition_station(TEXT, BIGINT, TEXT, JSONB),
  admin_rpc.create_gateway(TEXT, TEXT, TEXT, TEXT, TEXT, JSONB),
  admin_rpc.update_gateway(TEXT, BIGINT, JSONB, JSONB),
  admin_rpc.quarantine_gateway(TEXT, BIGINT, JSONB),
  admin_rpc.create_gateway_credential(TEXT, CHAR, TEXT, TIMESTAMPTZ, TIMESTAMPTZ, JSONB),
  admin_rpc.create_sensor(TEXT, TEXT, INTEGER, INTEGER, TEXT, JSONB),
  admin_rpc.update_sensor(TEXT, BIGINT, JSONB, JSONB),
  admin_rpc.transition_sensor(TEXT, BIGINT, TEXT, TIMESTAMPTZ, JSONB),
  admin_rpc.create_gateway_change_request(TEXT, TEXT, BIGINT, JSONB, TIMESTAMPTZ, JSONB),
  admin_rpc.submit_change_request(UUID, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.review_change_request(UUID, UUID, TEXT, CHAR, TIMESTAMPTZ, JSONB),
  admin_rpc.apply_gateway_change_request(UUID, UUID, CHAR, TEXT, TEXT, TIMESTAMPTZ, JSONB),
  admin_rpc.list_audit_events()
TO huahai_admin_login;

ALTER DEFAULT PRIVILEGES IN SCHEMA admin_rpc REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner IN SCHEMA admin_rpc
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner IN SCHEMA admin_rpc
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
-- Function EXECUTE defaults are global ACLs.  Schema-scoped ALTER DEFAULT
-- PRIVILEGES alone does not override PostgreSQL's global PUBLIC default.
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

DO $$
DECLARE expected_checksum CONSTANT TEXT := encode(public.digest(
  '005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation', 'sha256'), 'hex');
DECLARE installed_checksum TEXT;
BEGIN
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
  WHERE migration_key = '005_admin_rpc_rls';
  IF installed_checksum IS NOT NULL AND installed_checksum <> expected_checksum THEN
    RAISE EXCEPTION '005_admin_rpc_rls checksum mismatch';
  END IF;
  IF has_table_privilege('huahai_admin_login', 'iot.organizations', 'SELECT')
     OR has_table_privilege('huahai_admin_login', 'iam.admin_users', 'SELECT')
     OR has_schema_privilege('huahai_admin_login', 'admin_rpc', 'CREATE') THEN
    RAISE EXCEPTION 'admin LOGIN received forbidden direct access';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_roles AS role_value
    WHERE role_value.rolname = 'huahai_admin_login'
      AND role_value.rolcanlogin
      AND NOT role_value.rolinherit
      AND NOT role_value.rolsuper
      AND NOT role_value.rolcreatedb
      AND NOT role_value.rolcreaterole
      AND NOT role_value.rolreplication
      AND NOT role_value.rolbypassrls
  ) THEN
    RAISE EXCEPTION 'admin LOGIN role attributes violate the least-privilege contract';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_auth_members AS membership
    JOIN pg_roles AS member_role ON member_role.oid = membership.member
    JOIN pg_roles AS parent_role ON parent_role.oid = membership.roleid
    WHERE member_role.rolname = 'huahai_admin_login'
       OR parent_role.rolname = 'huahai_admin_login'
  ) THEN
    RAISE EXCEPTION 'admin LOGIN must have no role-membership graph edges';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_class AS relation
    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname IN ('iam', 'iot')
      AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND has_table_privilege(
        'huahai_admin_login', relation.oid,
        'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'
      )
  ) OR EXISTS (
    SELECT 1 FROM pg_sequence AS sequence_value
    JOIN pg_class AS relation ON relation.oid = sequence_value.seqrelid
    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
    WHERE namespace.nspname IN ('iam', 'iot')
      AND has_sequence_privilege(
        'huahai_admin_login', sequence_value.seqrelid, 'USAGE,SELECT,UPDATE'
      )
  ) OR EXISTS (
    SELECT 1 FROM pg_namespace AS namespace
    WHERE namespace.nspname IN ('iam', 'iot', 'admin_rpc', 'public')
      AND has_schema_privilege('huahai_admin_login', namespace.oid, 'CREATE')
  ) OR EXISTS (
    SELECT 1 FROM pg_namespace AS namespace
    WHERE namespace.nspname IN ('iot', 'public')
      AND has_schema_privilege('huahai_admin_login', namespace.oid, 'USAGE')
  ) OR has_database_privilege('huahai_admin_login', current_database(), 'CREATE') THEN
    RAISE EXCEPTION 'admin LOGIN has forbidden schema, table, sequence, or DDL access';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_roles AS owner_role
    WHERE owner_role.rolname IN (
      'huahai_schema_owner', 'huahai_admin_rpc_owner',
      'huahai_admin_data_rpc_owner'
    ) AND (
      NOT EXISTS (
        SELECT 1 FROM pg_default_acl AS defaults
        WHERE defaults.defaclrole = owner_role.oid
          AND defaults.defaclnamespace = 0
          AND defaults.defaclobjtype = 'f'
      ) OR EXISTS (
        SELECT 1 FROM pg_default_acl AS defaults,
          LATERAL aclexplode(defaults.defaclacl) AS privilege
        WHERE defaults.defaclrole = owner_role.oid
          AND defaults.defaclnamespace = 0
          AND defaults.defaclobjtype = 'f'
          AND privilege.grantee = 0
          AND privilege.privilege_type = 'EXECUTE'
      )
    )
  ) THEN
    RAISE EXCEPTION 'function owners must globally revoke default PUBLIC EXECUTE';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_class AS table_value
    JOIN pg_namespace AS namespace ON namespace.oid = table_value.relnamespace
    WHERE namespace.nspname = 'iot'
      AND table_value.relname IN (
        'organizations', 'stations', 'gateways', 'sensors',
        'gateway_credentials', 'sensor_calibrations'
      )
      AND table_value.relrowsecurity AND table_value.relforcerowsecurity
    GROUP BY namespace.nspname HAVING count(*) = 6
  ) THEN RAISE EXCEPTION 'Phase 1 scoped tables must use FORCE RLS'; END IF;
  IF EXISTS (
    SELECT 1 FROM pg_proc AS procedure
    JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname IN ('iam', 'admin_rpc')
      AND procedure.prosecdef
      AND position('search_path=' IN replace(array_to_string(procedure.proconfig, ','), ' ', '')) = 0
  ) THEN RAISE EXCEPTION 'SECURITY DEFINER function lacks fixed search_path'; END IF;
END
$$;

INSERT INTO iam.schema_migrations (
  migration_key, contract_checksum, status, applied_at, last_verified_at, details
) VALUES (
  '005_admin_rpc_rls',
  encode(public.digest(
    '005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation',
    'sha256'
  ), 'hex'),
  'APPLIED', now(), now(), jsonb_build_object(
    'direct_table_access', false,
    'transaction_capability_context', true,
    'force_rls', true,
    'phase1_iam_sessions', true,
    'phase2_metadata_core', true,
    'phase2_calibration_write', false,
    'phase3_to_phase5', false
  )
)
ON CONFLICT (migration_key) DO UPDATE SET status = 'APPLIED',
  last_verified_at = excluded.last_verified_at, details = excluded.details
WHERE iam.schema_migrations.contract_checksum = excluded.contract_checksum;

COMMIT;
