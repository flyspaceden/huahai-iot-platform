\set ON_ERROR_STOP on

-- Completes the Phase 1 IAM management surface without custom roles.
-- All browser-facing operations remain RPC-only; the LOGIN receives no table DML.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
DECLARE required_key TEXT; DECLARE required_checksum TEXT;
BEGIN
  FOR required_key, required_checksum IN VALUES
    ('004_admin_foundation',encode(public.digest(
      '004_admin_foundation:v4:2026-09-02-default-privilege-remediation','sha256'),'hex')),
    ('005_admin_rpc_rls',encode(public.digest(
      '005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation','sha256'),'hex')),
    ('006_admin_phase3_rpc',encode(public.digest(
      '006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment','sha256'),'hex')),
    ('007_admin_phase4_rpc',encode(public.digest(
      '007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination','sha256'),'hex')),
    ('008_admin_phase5_rpc',encode(public.digest(
      '008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export','sha256'),'hex'))
  LOOP
    IF NOT EXISTS (SELECT 1 FROM iam.schema_migrations
      WHERE migration_key=required_key AND status='APPLIED'
        AND contract_checksum=required_checksum) THEN
      RAISE EXCEPTION '009 requires exact APPLIED migration %',required_key;
    END IF;
  END LOOP;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Repeat the frozen Phase 0 IAM vocabulary as an explicit 009 precondition.
-- ON CONFLICT does not permit custom roles; the table CHECK remains closed.
INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required)
VALUES
  ('iam:user:read','iam_user','read','SENSITIVE',false),
  ('iam:user:create','iam_user','create','HIGH',true),
  ('iam:user:update','iam_user','update','HIGH',true),
  ('iam:role:read','iam_role','read','SENSITIVE',false),
  ('iam:role:assign','iam_role','assign','HIGH',true),
  ('iam:scope:assign','iam_scope','assign','HIGH',true),
  ('iam:mfa:enroll','iam_mfa','enroll','SENSITIVE',false),
  ('change_request:read','change_request','read','SENSITIVE',false)
ON CONFLICT(permission_code) DO NOTHING;
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT role.role_id,permission.permission_id FROM iam.roles role CROSS JOIN iam.permissions permission
WHERE role.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')
  AND permission.permission_code IN ('iam:user:read','iam:user:create','iam:user:update',
    'iam:role:read','iam:role:assign','iam:scope:assign')
ON CONFLICT DO NOTHING;
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT role.role_id,permission.permission_id FROM iam.roles role CROSS JOIN iam.permissions permission
WHERE permission.permission_code='iam:mfa:enroll'
ON CONFLICT DO NOTHING;
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT role.role_id,permission.permission_id FROM iam.roles role CROSS JOIN iam.permissions permission
WHERE permission.permission_code='change_request:read'
ON CONFLICT DO NOTHING;

-- Preserve the complete action map while enabling only reviewed IAM verbs.
CREATE OR REPLACE FUNCTION iam.permission_for_admin_action(target_action TEXT)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT CASE target_action
    WHEN 'iam.user.read' THEN 'iam:user:read'
    WHEN 'iam.user.create' THEN 'iam:user:create'
    WHEN 'iam.user.update' THEN 'iam:user:update'
    WHEN 'iam.role.read' THEN 'iam:role:read'
    WHEN 'iam.role.assign' THEN 'iam:role:assign'
    WHEN 'iam.scope.assign' THEN 'iam:scope:assign'
    WHEN 'iam.mfa.enroll' THEN 'iam:mfa:enroll'
    WHEN 'change_request.read' THEN 'change_request:read'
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

CREATE OR REPLACE FUNCTION iam.iam_actor_can_manage(
  actor UUID,target UUID,checked_at TIMESTAMPTZ
) RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS(SELECT 1 FROM iam.admin_users actor_user
    WHERE actor_user.user_id=actor AND actor_user.status='ACTIVE'
      AND actor_user.mfa_status='ENROLLED'
      AND (EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
          ON role.role_id=binding.role_id WHERE binding.user_id=actor
          AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=checked_at
          AND (binding.valid_until IS NULL OR binding.valid_until>checked_at))
        OR (EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
            ON role.role_id=binding.role_id WHERE binding.user_id=actor
            AND role.role_code='ORG_ADMIN' AND binding.valid_from<=checked_at
            AND (binding.valid_until IS NULL OR binding.valid_until>checked_at))
          AND NOT EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
            ON role.role_id=binding.role_id WHERE binding.user_id=target
            AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=checked_at
            AND (binding.valid_until IS NULL OR binding.valid_until>checked_at))
          AND EXISTS(SELECT 1 FROM iam.user_organization_scopes actor_scope
            JOIN iam.user_organization_scopes target_scope USING(organization_id)
            WHERE actor_scope.user_id=actor AND target_scope.user_id=target
              AND actor_scope.valid_from<=checked_at AND target_scope.valid_from<=checked_at
              AND (actor_scope.valid_until IS NULL OR actor_scope.valid_until>checked_at)
              AND (target_scope.valid_until IS NULL OR target_scope.valid_until>checked_at)))))
$$;

CREATE OR REPLACE FUNCTION iam.iam_actor_can_delegate(
  actor UUID,role_code_value TEXT,organization_ids UUID[],station_ids UUID[],
  requested_valid_until TIMESTAMPTZ,checked_at TIMESTAMPTZ
) RETURNS BOOLEAN LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
DECLARE is_platform BOOLEAN; DECLARE is_org_admin BOOLEAN;
BEGIN
  IF organization_ids IS NULL OR station_ids IS NULL OR cardinality(organization_ids)>200
    OR cardinality(station_ids)>200 OR EXISTS(SELECT 1 FROM unnest(organization_ids) value
      GROUP BY value HAVING count(*)>1) OR EXISTS(SELECT 1 FROM unnest(station_ids) value
      GROUP BY value HAVING count(*)>1) THEN RETURN false; END IF;
  IF requested_valid_until IS NOT NULL AND requested_valid_until<=checked_at THEN RETURN false; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=actor AND status='ACTIVE'
    AND mfa_status='ENROLLED') THEN RETURN false; END IF;
  SELECT EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
    ON role.role_id=binding.role_id WHERE binding.user_id=actor
    AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=checked_at
    AND (binding.valid_until IS NULL OR binding.valid_until>checked_at)
    AND (binding.valid_until IS NULL OR (requested_valid_until IS NOT NULL
      AND requested_valid_until<=binding.valid_until))) INTO is_platform;
  IF is_platform THEN RETURN true; END IF;
  IF role_code_value='PLATFORM_SUPER_ADMIN' OR cardinality(organization_ids)=0 THEN RETURN false; END IF;
  SELECT EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
    ON role.role_id=binding.role_id WHERE binding.user_id=actor AND role.role_code='ORG_ADMIN'
    AND binding.valid_from<=checked_at AND (binding.valid_until IS NULL OR binding.valid_until>checked_at)
    AND (binding.valid_until IS NULL OR (requested_valid_until IS NOT NULL
      AND requested_valid_until<=binding.valid_until))) INTO is_org_admin;
  IF NOT is_org_admin THEN RETURN false; END IF;
  IF EXISTS(SELECT 1 FROM unnest(organization_ids) requested
    WHERE NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
      WHERE scope.user_id=actor AND scope.organization_id=requested
        AND scope.valid_from<=checked_at AND (scope.valid_until IS NULL OR scope.valid_until>checked_at)
        AND (scope.valid_until IS NULL OR (requested_valid_until IS NOT NULL
          AND requested_valid_until<=scope.valid_until)))) THEN RETURN false; END IF;
  IF EXISTS(SELECT 1 FROM unnest(station_ids) requested
    WHERE NOT EXISTS(SELECT 1 FROM iot.stations station
      WHERE station.station_id=requested AND station.organization_id=ANY(organization_ids)))
    THEN RETURN false; END IF;
  IF EXISTS(SELECT 1 FROM iam.user_station_scopes scope WHERE scope.user_id=actor
    AND scope.valid_from<=checked_at AND (scope.valid_until IS NULL OR scope.valid_until>checked_at))
    AND (cardinality(station_ids)=0 OR EXISTS(SELECT 1 FROM unnest(station_ids) requested
      WHERE NOT EXISTS(SELECT 1 FROM iam.user_station_scopes scope WHERE scope.user_id=actor
        AND scope.station_id=requested AND scope.valid_from<=checked_at
        AND (scope.valid_until IS NULL OR scope.valid_until>checked_at)
        AND (scope.valid_until IS NULL OR (requested_valid_until IS NOT NULL
          AND requested_valid_until<=scope.valid_until))))) THEN RETURN false; END IF;
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION iam.iam_capability_allows_user(target UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS(SELECT 1 FROM iam.request_capabilities capability
    WHERE capability.backend_pid=pg_backend_pid()
      AND capability.transaction_id=txid_current()
      AND capability.action IN ('iam.user.read','iam.user.create','iam.user.update',
        'iam.role.assign','iam.mfa.enroll')
      AND (capability.action='iam.user.create'
        OR (capability.action='iam.mfa.enroll' AND capability.actor_id=target)
        OR iam.iam_actor_can_manage(capability.actor_id,target,now())))
$$;

CREATE OR REPLACE FUNCTION iam.enforce_mfa_credential_update()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
  IF NEW.user_id IS DISTINCT FROM OLD.user_id
    OR NEW.secret_ciphertext IS DISTINCT FROM OLD.secret_ciphertext
    OR NEW.key_version IS DISTINCT FROM OLD.key_version
    OR NEW.enrolled_at IS DISTINCT FROM OLD.enrolled_at
    OR (OLD.confirmed_at IS NOT NULL AND NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at)
    OR (OLD.confirmed_at IS NULL AND NEW.confirmed_at IS NOT NULL
      AND NEW.confirmed_at<OLD.enrolled_at) THEN
    RAISE EXCEPTION 'MFA credential identity and confirmed evidence are immutable'; END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW IS DISTINCT FROM OLD
    THEN RAISE EXCEPTION 'revoked MFA credential is immutable'; END IF;
  IF NEW.last_accepted_counter IS NOT NULL AND OLD.last_accepted_counter IS NOT NULL
    AND NEW.last_accepted_counter<=OLD.last_accepted_counter
    THEN RAISE EXCEPTION 'TOTP counter must increase to prevent replay'; END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION iam.change_request_visible(request_id_value UUID)
RETURNS BOOLEAN LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE actor UUID;
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=request_id_value;
  SELECT capability.actor_id INTO actor FROM iam.request_capabilities capability
    WHERE capability.backend_pid=pg_backend_pid() AND capability.transaction_id=txid_current()
      AND capability.action='change_request.read';
  IF request_value.request_id IS NULL OR actor IS NULL THEN RETURN false; END IF;
  IF EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=actor AND role.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR')
      AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    THEN RETURN true; END IF;
  IF request_value.action='iam.role.assign' THEN
    orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(
      request_value.payload->'organization_ids') value ORDER BY value::uuid);
    stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(
      request_value.payload->'station_ids') value ORDER BY value::uuid);
    valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
    RETURN iam.iam_actor_can_manage(actor,request_value.object_id::uuid,now())
      AND iam.iam_actor_can_delegate(actor,request_value.payload->>'role_code',
        orgs,stations,valid_until_value,now());
  END IF;
  RETURN request_value.organization_id IS NOT NULL
    AND iam.capability_allows(request_value.organization_id,request_value.station_id);
END $$;

-- Authentication RPCs run as the narrow auth owner; management RPCs must
-- present a transaction capability. FORCE RLS protects accidental table reads.
ALTER FUNCTION admin_rpc.user_json(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION admin_rpc.find_user_by_login(TEXT) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION admin_rpc.get_user(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.admin_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.admin_users FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS iam_admin_users_auth_service ON iam.admin_users;
DROP POLICY IF EXISTS iam_admin_users_management_scope ON iam.admin_users;
CREATE POLICY iam_admin_users_auth_service ON iam.admin_users
  USING(current_user IN ('huahai_admin_rpc_owner','huahai_backup'))
  WITH CHECK(current_user IN ('huahai_admin_rpc_owner','huahai_backup'));
CREATE POLICY iam_admin_users_management_scope ON iam.admin_users
  USING(current_user='huahai_admin_data_rpc_owner' AND iam.iam_capability_allows_user(user_id))
  WITH CHECK(current_user='huahai_admin_data_rpc_owner' AND iam.iam_capability_allows_user(user_id));

CREATE OR REPLACE FUNCTION admin_rpc.managed_user_json(target UUID)
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT jsonb_build_object('user_id',users.user_id,'login_name',users.login_name,
    'display_name',users.display_name,'status',users.status,'mfa_status',users.mfa_status,
    'version',users.version,'roles',coalesce((SELECT jsonb_agg(role.role_code ORDER BY role.role_code)
      FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
      WHERE binding.user_id=users.user_id AND binding.valid_from<=now()
        AND (binding.valid_until IS NULL OR binding.valid_until>now())),'[]'::jsonb),
    'organization_scopes',coalesce((SELECT jsonb_agg(scope.organization_id::text
      ORDER BY scope.organization_id::text) FROM iam.user_organization_scopes scope
      WHERE scope.user_id=users.user_id AND scope.valid_from<=now()
        AND (scope.valid_until IS NULL OR scope.valid_until>now())),'[]'::jsonb),
    'station_scopes',coalesce((SELECT jsonb_agg(scope.station_id::text
      ORDER BY scope.station_id::text) FROM iam.user_station_scopes scope
      WHERE scope.user_id=users.user_id AND scope.valid_from<=now()
        AND (scope.valid_until IS NULL OR scope.valid_until>now())),'[]'::jsonb))
  FROM iam.admin_users users WHERE users.user_id=target
$$;

CREATE OR REPLACE FUNCTION admin_rpc.iam_user_snapshot(target UUID)
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
  SELECT admin_rpc.managed_user_json(target)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_admin_users(
  after_user_id TEXT,page_size INTEGER,organization_filter UUID,status_filter TEXT
) RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('iam.user.read');
  IF page_size<1 OR page_size>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF status_filter IS NOT NULL AND status_filter NOT IN ('PENDING','ACTIVE','LOCKED','DISABLED')
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  WITH visible AS MATERIALIZED (SELECT users.user_id FROM iam.admin_users users
      WHERE (after_user_id IS NULL OR users.user_id::text>after_user_id)
        AND (status_filter IS NULL OR users.status=status_filter)
        AND (organization_filter IS NULL OR EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
          WHERE scope.user_id=users.user_id AND scope.organization_id=organization_filter
            AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))
      ORDER BY users.user_id LIMIT page_size+1),
    page AS (SELECT user_id FROM visible ORDER BY user_id LIMIT page_size)
  SELECT jsonb_build_object('items',coalesce((SELECT jsonb_agg(
      admin_rpc.managed_user_json(user_id) ORDER BY user_id) FROM page),'[]'::jsonb),
    'next_cursor',CASE WHEN (SELECT count(*) FROM visible)>page_size
      THEN (SELECT user_id::text FROM page ORDER BY user_id DESC LIMIT 1) END) INTO result;
  RETURN result;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.get_managed_user(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
BEGIN PERFORM iam.require_capability('iam.user.read');
  RETURN admin_rpc.managed_user_json(identifier); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.encrypt_totp_envelope(plaintext TEXT,envelope_key TEXT)
RETURNS BYTEA LANGUAGE SQL STRICT SECURITY DEFINER SET search_path=pg_catalog AS $$
  SELECT public.pgp_sym_encrypt(plaintext,envelope_key,'cipher-algo=aes256,compress-algo=0')
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_pending_mfa_envelope(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor UUID;
BEGIN
  actor:=iam.require_capability('iam.mfa.enroll');
  IF actor<>identifier THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  RETURN (SELECT jsonb_build_object('ciphertext_hex',encode(secret_ciphertext,'hex'),
    'key_version',key_version) FROM iam.admin_mfa_credentials
    WHERE user_id=identifier AND confirmed_at IS NULL AND revoked_at IS NULL
    ORDER BY enrolled_at DESC LIMIT 1);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.start_mfa_enrollment(
  identifier UUID,ciphertext BYTEA,key_version_value TEXT,occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE result JSONB; DECLARE existing iam.admin_mfa_credentials%ROWTYPE;
BEGIN actor:=iam.require_capability('iam.mfa.enroll');
  IF actor<>identifier THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF octet_length(ciphertext)<32 OR btrim(key_version_value)=''
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=actor AND status='ACTIVE')
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  SELECT * INTO existing FROM iam.admin_mfa_credentials WHERE user_id=actor
    AND revoked_at IS NULL ORDER BY enrolled_at DESC LIMIT 1 FOR UPDATE;
  IF existing.credential_id IS NOT NULL AND existing.confirmed_at IS NOT NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:MFA_ENROLLMENT_EXISTS'; END IF;
  IF existing.credential_id IS NOT NULL THEN
    UPDATE iam.admin_mfa_credentials SET revoked_at=occurred_at
      WHERE credential_id=existing.credential_id;
  END IF;
  INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at)
    VALUES(actor,ciphertext,key_version_value,occurred_at);
  result:=admin_rpc.managed_user_json(actor);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',actor::text,NULL,result);
  RETURN jsonb_build_object('value',result,'replayed',false); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.consume_recovery_code(
  challenge_hash_value CHAR(64),recovery_hash_value CHAR(64),session_value JSONB,
  occurred_at TIMESTAMPTZ
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE challenge iam.mfa_challenges%ROWTYPE; DECLARE recovery iam.admin_recovery_codes%ROWTYPE;
BEGIN
  IF session_user<>'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN'; END IF;
  SELECT * INTO challenge FROM iam.mfa_challenges WHERE challenge_hash=challenge_hash_value
    AND consumed_at IS NULL AND expires_at>occurred_at FOR UPDATE;
  IF challenge.challenge_hash IS NULL THEN
    RETURN jsonb_build_object('result','INVALID'); END IF;
  SELECT * INTO recovery FROM iam.admin_recovery_codes
    WHERE user_id=challenge.user_id AND code_hash=recovery_hash_value
      AND used_at IS NULL AND revoked_at IS NULL AND issued_at<=occurred_at
      AND expires_at>occurred_at
    ORDER BY issued_at DESC LIMIT 1 FOR UPDATE;
  IF recovery.recovery_code_id IS NULL THEN
    RETURN jsonb_build_object('result','INVALID'); END IF;
  IF (session_value->>'user_id')::uuid<>challenge.user_id
    OR NOT (session_value->>'mfa_assurance')::boolean
    OR (session_value->>'user_version')::bigint<>(SELECT version FROM iam.admin_users
      WHERE user_id=challenge.user_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  PERFORM admin_rpc.create_session(session_value);
  UPDATE iam.admin_recovery_codes SET used_at=occurred_at
    WHERE recovery_code_id=recovery.recovery_code_id;
  UPDATE iam.mfa_challenges SET consumed_at=occurred_at
    WHERE challenge_hash=challenge_hash_value;
  RETURN jsonb_build_object('result','ACCEPTED','user',admin_rpc.user_json(challenge.user_id));
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.confirm_mfa_enrollment(
  identifier UUID,accepted_counter BIGINT,recovery_hashes TEXT[],occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE credential iam.admin_mfa_credentials%ROWTYPE; DECLARE result JSONB;
BEGIN actor:=iam.require_capability('iam.mfa.enroll');
  IF actor<>identifier OR accepted_counter<0 OR cardinality(recovery_hashes)<>8
    OR EXISTS(SELECT 1 FROM unnest(recovery_hashes) hash_value
      WHERE hash_value!~'^[0-9a-f]{64}$')
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  SELECT * INTO credential FROM iam.admin_mfa_credentials WHERE user_id=actor
    AND confirmed_at IS NULL AND revoked_at IS NULL ORDER BY enrolled_at DESC LIMIT 1 FOR UPDATE;
  IF credential.credential_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:MFA_ENROLLMENT_NOT_PENDING'; END IF;
  UPDATE iam.admin_mfa_credentials SET confirmed_at=occurred_at,
    last_accepted_counter=accepted_counter WHERE credential_id=credential.credential_id;
  INSERT INTO iam.admin_recovery_codes(user_id,code_hash,issued_at,expires_at)
    SELECT actor,hash_value,occurred_at,occurred_at+interval '90 days'
    FROM unnest(recovery_hashes) hash_value;
  UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=actor;
  PERFORM admin_rpc.revoke_user_sessions(actor,occurred_at);
  result:=admin_rpc.managed_user_json(actor);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',actor::text,NULL,result);
  RETURN jsonb_build_object('value',result,'replayed',false); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.page_change_requests(
  after_request_id TEXT,page_size INTEGER,status_filter TEXT,
  organization_filter UUID,station_filter UUID
) RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE result JSONB;
BEGIN
  PERFORM iam.require_capability('change_request.read');
  IF page_size<1 OR page_size>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF status_filter IS NOT NULL AND status_filter NOT IN ('DRAFT','PENDING_REVIEW','APPROVED',
    'REJECTED','EXPIRED','CANCELLED','APPLIED','FAILED')
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF station_filter IS NOT NULL AND organization_filter IS NOT NULL AND NOT EXISTS(
    SELECT 1 FROM iot.stations station WHERE station.station_id=station_filter
      AND station.organization_id=organization_filter)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FILTER_INVALID'; END IF;
  WITH visible AS MATERIALIZED (SELECT request.request_id FROM iam.change_requests request
      WHERE (after_request_id IS NULL OR request.request_id::text>after_request_id)
        AND (status_filter IS NULL OR request.status=status_filter)
        AND (organization_filter IS NULL OR request.organization_id=organization_filter)
        AND (station_filter IS NULL OR request.station_id=station_filter)
        AND iam.change_request_visible(request.request_id)
      ORDER BY request.request_id LIMIT page_size+1),
    page AS (SELECT request_id FROM visible ORDER BY request_id LIMIT page_size)
  SELECT jsonb_build_object('items',coalesce((SELECT jsonb_agg(
      admin_rpc.change_request_json(request_id) ORDER BY request_id) FROM page),'[]'::jsonb),
    'next_cursor',CASE WHEN (SELECT count(*) FROM visible)>page_size
      THEN (SELECT request_id::text FROM page ORDER BY request_id DESC LIMIT 1) END) INTO result;
  RETURN result;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.list_fixed_roles()
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
BEGIN PERFORM iam.require_capability('iam.role.read');
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object('role_code',role.role_code,
    'name',role.name,'status',role.status,'is_system',role.is_system,'mutable',false,
    'permissions',coalesce((SELECT jsonb_agg(permission.permission_code
      ORDER BY permission.permission_code) FROM iam.role_permissions mapping
      JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
      WHERE mapping.role_id=role.role_id),'[]'::jsonb)) ORDER BY role.role_code)
    FROM iam.roles role),'[]'::jsonb); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.list_permissions()
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
BEGIN PERFORM iam.require_capability('iam.role.read');
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object(
    'permission_code',permission_code,'resource',resource,'action',action,
    'risk_level',risk_level,'maker_checker_required',maker_checker_required,
    'mutable',false) ORDER BY permission_code) FROM iam.permissions),'[]'::jsonb); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.create_admin_user(
  login_value TEXT,display_value TEXT,password_hash_value TEXT,
  organization_ids UUID[],station_ids UUID[],command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE item iam.admin_users%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('iam.user.create');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),
    (command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF login_value!~'^[A-Za-z0-9][A-Za-z0-9_.@-]{2,127}$' OR btrim(display_value)=''
    OR length(display_value)>128 OR password_hash_value NOT LIKE '$argon2id$%'
    OR cardinality(organization_ids)>200 OR cardinality(station_ids)>200
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
      ON role.role_id=binding.role_id WHERE binding.user_id=actor
      AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    AND (cardinality(organization_ids)=0 OR EXISTS(SELECT 1 FROM unnest(organization_ids) requested
      WHERE NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
        WHERE scope.user_id=actor AND scope.organization_id=requested
          AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))))
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF EXISTS(SELECT 1 FROM unnest(organization_ids) requested WHERE NOT EXISTS(
      SELECT 1 FROM iot.organizations WHERE organization_id=requested))
    OR EXISTS(SELECT 1 FROM unnest(station_ids) requested WHERE NOT EXISTS(
      SELECT 1 FROM iot.stations WHERE station_id=requested AND organization_id=ANY(organization_ids)))
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_SCOPE_INVALID'; END IF;
  INSERT INTO iam.admin_users(login_name,display_name,password_hash,status)
    VALUES(btrim(login_value),btrim(display_value),password_hash_value,'PENDING') RETURNING * INTO item;
  INSERT INTO iam.user_organization_scopes(user_id,organization_id,granted_by)
    SELECT item.user_id,value,actor FROM unnest(organization_ids) value;
  INSERT INTO iam.user_station_scopes(user_id,station_id,granted_by)
    SELECT item.user_id,value,actor FROM unnest(station_ids) value;
  result:=admin_rpc.managed_user_json(item.user_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',item.user_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:USER_LOGIN_CONFLICT';
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.update_admin_user(
  identifier UUID,expected_version BIGINT,display_value TEXT,status_value TEXT,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE before_item iam.admin_users%ROWTYPE; DECLARE item iam.admin_users%ROWTYPE;
DECLARE before_value JSONB; DECLARE result JSONB; DECLARE remaining INTEGER;
BEGIN
  actor:=iam.require_capability('iam.user.update');
  -- One deterministic lock order prevents two administrators from locking
  -- each other's rows before evaluating the final-platform-admin invariant.
  PERFORM pg_advisory_xact_lock(hashtext('iam:admin-user-update'));
  SELECT * INTO before_item FROM iam.admin_users WHERE user_id=identifier FOR UPDATE;
  IF before_item.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF NOT iam.iam_actor_can_manage(actor,identifier,now()) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF before_item.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF display_value IS NULL AND status_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:PATCH_EMPTY'; END IF;
  IF display_value IS NOT NULL AND (btrim(display_value)='' OR length(display_value)>128)
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF status_value IS NOT NULL AND NOT ((before_item.status='PENDING' AND status_value IN ('ACTIVE','DISABLED'))
    OR (before_item.status='ACTIVE' AND status_value IN ('LOCKED','DISABLED'))
    OR (before_item.status='LOCKED' AND status_value IN ('ACTIVE','DISABLED'))
    OR (before_item.status='DISABLED' AND status_value='ACTIVE'))
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_STATE_TRANSITION_INVALID'; END IF;
  IF actor=identifier AND status_value IS NOT NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_SELF_STATUS_CHANGE_FORBIDDEN'; END IF;
  IF status_value='ACTIVE' AND before_item.mfa_status<>'ENROLLED' AND EXISTS(
    SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=identifier AND role.role_code IN (
      'PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR')
      AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_MFA_REQUIRED'; END IF;
  IF status_value IN ('LOCKED','DISABLED') AND EXISTS(SELECT 1 FROM iam.user_roles binding
    JOIN iam.roles role ON role.role_id=binding.role_id WHERE binding.user_id=identifier
    AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=now()
    AND (binding.valid_until IS NULL OR binding.valid_until>now())) THEN
    SELECT count(*) INTO remaining FROM iam.admin_users users WHERE users.user_id<>identifier
      AND users.status='ACTIVE' AND users.mfa_status='ENROLLED' AND EXISTS(
        SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
        WHERE binding.user_id=users.user_id AND role.role_code='PLATFORM_SUPER_ADMIN'
          AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()));
    IF remaining<1 THEN RAISE EXCEPTION 'HUAI_REASON:LAST_PLATFORM_ADMIN_REQUIRED'; END IF;
  END IF;
  before_value:=admin_rpc.managed_user_json(identifier);
  UPDATE iam.admin_users SET display_name=coalesce(btrim(display_value),display_name),
    status=coalesce(status_value,status) WHERE user_id=identifier RETURNING * INTO item;
  PERFORM admin_rpc.revoke_user_sessions(identifier,now());
  result:=admin_rpc.managed_user_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',identifier::text,before_value,result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.revoke_managed_user_sessions(
  identifier UUID,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE affected INTEGER;
BEGIN actor:=iam.require_capability('iam.user.update');
  IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=identifier)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF NOT iam.iam_actor_can_manage(actor,identifier,occurred_at)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  affected:=admin_rpc.revoke_user_sessions(identifier,occurred_at);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',identifier::text,NULL,
    jsonb_build_object('user_id',identifier,'revoked_sessions',affected));
  RETURN jsonb_build_object('value',affected,'replayed',false); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.create_user_role_change_request(
  identifier UUID,role_code_value TEXT,organization_ids UUID[],station_ids UUID[],
  valid_until_value TIMESTAMPTZ,reason_value TEXT,base_version_value BIGINT,
  expires_at_value TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE checker UUID; DECLARE target iam.admin_users%ROWTYPE;
DECLARE payload_value JSONB; DECLARE scope_value JSONB; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE normalized_orgs UUID[]; DECLARE normalized_stations UUID[];
BEGIN
  actor:=iam.require_capability('iam.role.assign');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') INTO normalized_orgs FROM unnest(organization_ids) value;
  SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') INTO normalized_stations FROM unnest(station_ids) value;
  IF normalized_orgs<>organization_ids OR normalized_stations<>station_ids OR btrim(reason_value)=''
    OR length(reason_value)>1024 OR expires_at_value<=now() THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  SELECT * INTO target FROM iam.admin_users WHERE user_id=identifier FOR UPDATE;
  IF target.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor=identifier THEN RAISE EXCEPTION 'HUAI_REASON:USER_SELF_ELEVATION_FORBIDDEN'; END IF;
  IF target.version<>base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF NOT iam.iam_actor_can_manage(actor,identifier,now())
    OR NOT iam.iam_actor_can_delegate(actor,role_code_value,organization_ids,station_ids,
      valid_until_value,now()) THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.roles WHERE role_code=role_code_value AND status='ACTIVE' AND is_system)
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  IF EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=identifier AND role.role_code=role_code_value
      AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_BINDING_EXISTS'; END IF;
  SELECT users.user_id INTO checker FROM iam.admin_users users WHERE users.user_id<>actor
    AND iam.iam_actor_can_manage(users.user_id,identifier,now())
    AND iam.iam_actor_can_delegate(users.user_id,role_code_value,organization_ids,station_ids,
      valid_until_value,now()) ORDER BY users.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  payload_value:=jsonb_build_object('role_code',role_code_value,'organization_ids',organization_ids,
    'station_ids',station_ids,'valid_until',valid_until_value,'reason',btrim(reason_value));
  scope_value:=jsonb_build_object('organization_ids',organization_ids,'station_ids',station_ids);
  INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,payload,payload_hash,
    base_version,scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
  VALUES('iam.role.assign','admin_user',identifier::text,organization_ids[1],payload_value,
    encode(public.digest(payload_value::text,'sha256'),'hex'),base_version_value,
    encode(public.digest(scope_value::text,'sha256'),'hex'),
    encode(public.digest(admin_rpc.iam_user_snapshot(identifier)::text,'sha256'),'hex'),
    '{"required_approvals":1}'::jsonb,expires_at_value,actor,checker) RETURNING * INTO request_value;
  result:=admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',request_value.request_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.assert_iam_role_request(request_value iam.change_requests,checked_at TIMESTAMPTZ)
RETURNS VOID LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
BEGIN
  IF request_value.action<>'iam.role.assign' OR request_value.object_type<>'admin_user'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  IF encode(public.digest(request_value.payload::text,'sha256'),'hex')<>request_value.payload_hash
    OR encode(public.digest(jsonb_build_object('organization_ids',orgs,'station_ids',stations)::text,'sha256'),'hex')<>request_value.scope_hash
    OR encode(public.digest(admin_rpc.iam_user_snapshot(request_value.object_id::uuid)::text,'sha256'),'hex')<>request_value.evidence_hash
    OR (SELECT version FROM iam.admin_users WHERE user_id=request_value.object_id::uuid)<>request_value.base_version
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF NOT iam.iam_actor_can_manage(request_value.created_by,request_value.object_id::uuid,checked_at)
    OR NOT iam.iam_actor_can_delegate(request_value.created_by,request_value.payload->>'role_code',
      orgs,stations,valid_until_value,checked_at)
    OR NOT iam.iam_actor_can_manage(request_value.intended_applier_id,request_value.object_id::uuid,checked_at)
    OR NOT iam.iam_actor_can_delegate(request_value.intended_applier_id,request_value.payload->>'role_code',
      orgs,stations,valid_until_value,checked_at)
    THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.submit_user_role_change_request(
  identifier UUID,actor_value UUID,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE result JSONB;
BEGIN actor:=iam.require_capability('iam.role.assign');
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor<>actor_value OR actor<>request_value.created_by THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_MAKER_REQUIRED'; END IF;
  IF request_value.status<>'DRAFT' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=actor,submitted_at=occurred_at
    WHERE request_id=identifier;
  result:=admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',identifier::text,NULL,result);
  RETURN jsonb_build_object('value',result,'replayed',false); END $$;

CREATE OR REPLACE FUNCTION admin_rpc.review_user_role_change_request(
  identifier UUID,reviewer_value UUID,decision_value TEXT,supplied_payload_hash CHAR(64),
  occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE result JSONB;
BEGIN actor:=iam.require_capability('iam.role.assign');
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor<>reviewer_value OR actor=request_value.created_by OR actor<>request_value.intended_applier_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVE','REJECT') OR request_value.status<>'PENDING_REVIEW'
    OR request_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.payload_hash<>supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(identifier,actor,1,decision_value,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,request_value.plan_hash,request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=CASE decision_value WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END
    WHERE request_id=identifier;
  result:=admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',identifier::text,NULL,result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED'; END $$;

CREATE OR REPLACE FUNCTION admin_rpc.apply_user_role_change_request(
  identifier UUID,actor_value UUID,supplied_payload_hash CHAR(64),occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE role_id_value UUID;
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
DECLARE result JSONB; DECLARE result_hash CHAR(64); DECLARE cached JSONB;
BEGIN actor:=iam.require_capability('iam.role.assign');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.status='APPLIED' OR EXISTS(SELECT 1 FROM iam.change_request_applications
    WHERE request_id=identifier) THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF actor<>actor_value OR actor=request_value.created_by OR actor<>request_value.intended_applier_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash<>supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.change_request_reviews review WHERE review.request_id=identifier
    AND review.reviewer_id=actor AND review.decision='APPROVE' AND review.payload_hash=request_value.payload_hash
    AND review.scope_hash=request_value.scope_hash AND review.evidence_hash=request_value.evidence_hash
    AND review.base_version=request_value.base_version AND review.intended_applier_id=actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  SELECT role_id INTO role_id_value FROM iam.roles WHERE role_code=request_value.payload->>'role_code'
    AND status='ACTIVE' AND is_system;
  IF role_id_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  INSERT INTO iam.user_roles(user_id,role_id,valid_from,valid_until,granted_by,change_request_id)
    VALUES(request_value.object_id::uuid,role_id_value,occurred_at,valid_until_value,
      request_value.created_by,identifier);
  INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,valid_until,granted_by,change_request_id)
    SELECT request_value.object_id::uuid,value,occurred_at,valid_until_value,request_value.created_by,identifier
    FROM unnest(orgs) value;
  INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until,granted_by,change_request_id)
    SELECT request_value.object_id::uuid,value,occurred_at,valid_until_value,request_value.created_by,identifier
    FROM unnest(stations) value;
  UPDATE iam.admin_users SET updated_at=updated_at WHERE user_id=request_value.object_id::uuid;
  PERFORM admin_rpc.revoke_user_sessions(request_value.object_id::uuid,occurred_at);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.managed_user_json(request_value.object_id::uuid));
  result_hash:=encode(public.digest(result::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash,apply_result_ref=request_value.object_id WHERE request_id=identifier;
  PERFORM iam.consume_applied_change_request(identifier,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,actor,result_hash);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.managed_user_json(request_value.object_id::uuid));
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',request_value.object_id,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

-- Expose intended_applier_id in the common, secret-free request projection.
CREATE OR REPLACE FUNCTION admin_rpc.change_request_json(target_request_id UUID)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog,iam AS $$
  SELECT jsonb_build_object('request_id',request.request_id,'action',request.action,
    'object_type',request.object_type,'object_id',request.object_id,
    'organization_id',request.organization_id,'station_id',request.station_id,
    'payload',request.payload,'payload_hash',request.payload_hash,'scope_hash',request.scope_hash,
    'object_hash',request.evidence_hash,'evidence_hash',request.evidence_hash,
    'plan_hash',request.plan_hash,'base_version',request.base_version,'status',request.status,
    'created_by',request.created_by,'intended_applier_id',request.intended_applier_id,
    'expires_at',request.expires_at,'submitted_at',request.submitted_at,'applied_at',request.applied_at,
    'applied_by',request.applied_by,'version',request.version,'reviews',coalesce((SELECT jsonb_agg(
      jsonb_build_object('review_id',review.review_id,'reviewer_id',review.reviewer_id,
      'decision',review.decision,'action',review.action,'object_type',review.object_type,
      'object_id',review.object_id,'base_version',review.base_version,
      'payload_hash',review.payload_hash,'scope_hash',review.scope_hash,
      'object_hash',review.evidence_hash,'reviewed_at',review.reviewed_at) ORDER BY review.sequence_no)
      FROM iam.change_request_reviews review WHERE review.request_id=request.request_id),'[]'::jsonb))
  FROM iam.change_requests request WHERE request.request_id=target_request_id
$$;

GRANT SELECT ON TABLE iam.admin_users,iam.roles,iam.permissions,iam.role_permissions,
  iam.user_roles,iam.user_organization_scopes,iam.user_station_scopes,
  iam.change_requests,iam.change_request_reviews,iam.change_request_applications,
  iam.admin_sessions,iam.admin_session_tokens TO huahai_admin_data_rpc_owner;
GRANT INSERT ON TABLE iam.admin_users,iam.user_roles,iam.user_organization_scopes,
  iam.user_station_scopes,iam.change_requests,iam.change_request_reviews,
  iam.change_request_applications,iam.admin_mfa_credentials,iam.admin_recovery_codes
  TO huahai_admin_data_rpc_owner;
GRANT UPDATE ON TABLE iam.admin_users,iam.change_requests,iam.admin_sessions,
  iam.admin_session_tokens,iam.admin_mfa_credentials TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iam.admin_recovery_codes TO huahai_admin_rpc_owner;
GRANT UPDATE(used_at) ON TABLE iam.admin_recovery_codes TO huahai_admin_rpc_owner;

ALTER FUNCTION iam.iam_actor_can_manage(UUID,UUID,TIMESTAMPTZ) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.iam_actor_can_delegate(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TIMESTAMPTZ)
  OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.iam_capability_allows_user(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.change_request_visible(UUID) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.enforce_mfa_credential_update() OWNER TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION iam.iam_actor_can_manage(UUID,UUID,TIMESTAMPTZ),
  iam.iam_actor_can_delegate(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TIMESTAMPTZ),
  iam.iam_capability_allows_user(UUID),iam.change_request_visible(UUID)
  TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.revoke_user_sessions(UUID,TIMESTAMPTZ)
  TO huahai_admin_data_rpc_owner;
DO $$ DECLARE function_row RECORD; BEGIN
  FOR function_row IN SELECT namespace.nspname,procedure.proname,
    pg_get_function_identity_arguments(procedure.oid) args FROM pg_proc procedure
    JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
    WHERE namespace.nspname='admin_rpc' AND procedure.proname=ANY(ARRAY[
      'managed_user_json','iam_user_snapshot','page_admin_users','get_managed_user',
      'page_change_requests','start_mfa_enrollment','confirm_mfa_enrollment',
      'get_pending_mfa_envelope',
      'list_fixed_roles','list_permissions','create_admin_user','update_admin_user',
      'revoke_managed_user_sessions','create_user_role_change_request',
      'assert_iam_role_request','submit_user_role_change_request',
      'review_user_role_change_request','apply_user_role_change_request','change_request_json'])
  LOOP EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_data_rpc_owner',
    function_row.nspname,function_row.proname,function_row.args); END LOOP; END $$;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION iam.iam_actor_can_manage(UUID,UUID,TIMESTAMPTZ),
  iam.iam_actor_can_delegate(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TIMESTAMPTZ),
  iam.iam_capability_allows_user(UUID),iam.change_request_visible(UUID)
  FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.page_admin_users(TEXT,INTEGER,UUID,TEXT),
  admin_rpc.page_change_requests(TEXT,INTEGER,TEXT,UUID,UUID),
  admin_rpc.get_managed_user(UUID),admin_rpc.list_fixed_roles(),admin_rpc.list_permissions(),
  admin_rpc.create_admin_user(TEXT,TEXT,TEXT,UUID[],UUID[],JSONB),
  admin_rpc.update_admin_user(UUID,BIGINT,TEXT,TEXT,JSONB),
  admin_rpc.revoke_managed_user_sessions(UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.create_user_role_change_request(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TEXT,BIGINT,TIMESTAMPTZ,JSONB),
  admin_rpc.submit_user_role_change_request(UUID,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_user_role_change_request(UUID,UUID,TEXT,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.apply_user_role_change_request(UUID,UUID,CHAR,TIMESTAMPTZ,JSONB)
TO huahai_admin_login;
ALTER FUNCTION admin_rpc.encrypt_totp_envelope(TEXT,TEXT) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION admin_rpc.get_pending_mfa_envelope(UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.encrypt_totp_envelope(TEXT,TEXT),
  admin_rpc.get_pending_mfa_envelope(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.encrypt_totp_envelope(TEXT,TEXT),
  admin_rpc.get_pending_mfa_envelope(UUID),
  admin_rpc.start_mfa_enrollment(UUID,BYTEA,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.confirm_mfa_enrollment(UUID,BIGINT,TEXT[],TIMESTAMPTZ,JSONB)
TO huahai_admin_login;
ALTER FUNCTION admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ)
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ)
  TO huahai_admin_login;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('009_admin_iam_management',encode(public.digest(
  '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('fixed_roles_only',true,'user_management',true,
    'role_assignment_maker_checker',true,'maximum_page_size',200,
    'keyset_pagination',true,'mfa_enrollment',true,'mfa_recovery',true,'mfa_reset',false,
    'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.iam_management_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
  SELECT jsonb_build_object('iam_management_status',(SELECT status FROM iam.schema_migrations
    WHERE migration_key='009_admin_iam_management'),'iam_management_checksum',
    (SELECT contract_checksum FROM iam.schema_migrations WHERE migration_key='009_admin_iam_management'),
    'fixed_roles_only',(SELECT count(*)=9 AND bool_and(is_system) FROM iam.roles),
    'maximum_page_size',200,'keyset_pagination',true,'change_request_page',true,
    'mfa_enrollment',true,'mfa_recovery',true,'mfa_reset',false,
    'admin_users_force_rls',(SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
      WHERE oid='iam.admin_users'::regclass),'login_direct_table_access',EXISTS(SELECT 1 FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid=relation.relnamespace
      WHERE namespace.nspname IN ('iam','iot') AND relation.relkind IN ('r','p','v','m','f')
        AND has_table_privilege('huahai_admin_login',relation.oid,
          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')),
    'public_iam_execute',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
        AND procedure.proname IN ('page_admin_users','get_managed_user','create_admin_user',
          'update_admin_user','create_user_role_change_request','apply_user_role_change_request',
          'start_mfa_enrollment','confirm_mfa_enrollment','encrypt_totp_envelope',
          'get_pending_mfa_envelope','consume_recovery_code')
        AND has_function_privilege('public',procedure.oid,'EXECUTE')))
$$;
ALTER FUNCTION admin_rpc.iam_management_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.iam_management_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.iam_management_contract_status() TO huahai_admin_login;

DO $$ BEGIN
  IF has_table_privilege('huahai_admin_login','iam.admin_users','SELECT,INSERT,UPDATE,DELETE')
    THEN RAISE EXCEPTION 'admin LOGIN received forbidden IAM table access'; END IF;
  IF EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
    ON namespace.oid=procedure.pronamespace WHERE namespace.nspname IN ('iam','admin_rpc')
      AND procedure.prosecdef AND position('search_path=' IN replace(
        array_to_string(procedure.proconfig,','),' ',''))=0)
    THEN RAISE EXCEPTION 'IAM SECURITY DEFINER function lacks fixed search_path'; END IF;
END $$;

COMMIT;
