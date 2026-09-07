\set ON_ERROR_STOP on

-- Append-only upgrade for databases that may already have 009 v1 installed.
-- 011 installs the reviewed MFA lifecycle and records the v1 -> v2 upgrade;
-- it never relies on replaying the changed 009 file.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$
DECLARE v1 CHAR(64):=encode(public.digest(
  '009_admin_iam_management:v1:2026-09-03-user-role-management','sha256'),'hex');
DECLARE v2 CHAR(64):=encode(public.digest(
  '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex');
BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='009_admin_iam_management' AND status='APPLIED'
      AND contract_checksum IN(v1,v2)) THEN
    RAISE EXCEPTION '011 requires exact APPLIED 009 v1 or v2'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='010_admin_operations_readonly' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '010_admin_operations_readonly:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '011 requires exact APPLIED 010_admin_operations_readonly v1'; END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='011_admin_mfa_lifecycle' AND contract_checksum<>encode(public.digest(
      '011_admin_mfa_lifecycle:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '011_admin_mfa_lifecycle checksum mismatch'; END IF;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required)
VALUES('iam:mfa:enroll','iam_mfa','enroll','SENSITIVE',false)
ON CONFLICT(permission_code) DO NOTHING;
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT role.role_id,permission.permission_id FROM iam.roles role CROSS JOIN iam.permissions permission
WHERE permission.permission_code='iam:mfa:enroll'
ON CONFLICT DO NOTHING;

-- Preserve 009 and 010 action mappings. 011 adds no unrelated capability.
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
    WHEN 'system.read' THEN 'system:read'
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

-- Business maker/checker revalidation reads only ACTIVE candidate identities
-- within the current protected transaction capability. This is deliberately
-- narrower than a data-owner service bypass and does not trust a caller GUC.
CREATE OR REPLACE FUNCTION iam.business_capability_allows_admin_user(candidate UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS(
    SELECT 1 FROM iam.request_capabilities capability
    JOIN iam.admin_users users ON users.user_id=candidate AND users.status='ACTIVE'
    WHERE capability.backend_pid=pg_backend_pid()
      AND capability.transaction_id=txid_current()
      AND capability.action IN ('gateway.activate','gateway.revoke','batch.cancel',
        'inspection.finalize','advice.review','feeding.plan.submit','feeding.plan.review',
        'feeding.safety_lock.release_request','feeding.safety_lock.release',
        'telemetry.correct','metric.change')
      AND (
        EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
          ON role.role_id=binding.role_id WHERE binding.user_id=candidate
            AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=now()
            AND (binding.valid_until IS NULL OR binding.valid_until>now()))
        OR (capability.organization_id IS NOT NULL
          AND EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
            WHERE scope.user_id=candidate
              AND scope.organization_id=capability.organization_id
              AND scope.valid_from<=now()
              AND (scope.valid_until IS NULL OR scope.valid_until>now()))
          AND (capability.station_id IS NULL
            OR NOT EXISTS(SELECT 1 FROM iam.user_station_scopes any_scope
              WHERE any_scope.user_id=candidate AND any_scope.valid_from<=now()
                AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
            OR EXISTS(SELECT 1 FROM iam.user_station_scopes scope
              WHERE scope.user_id=candidate AND scope.station_id=capability.station_id
                AND scope.valid_from<=now()
                AND (scope.valid_until IS NULL OR scope.valid_until>now()))))
        OR (capability.organization_id IS NULL AND capability.action='metric.change'
          AND EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
            ON role.role_id=binding.role_id WHERE binding.user_id=candidate
              AND role.role_code='REVIEWER' AND binding.valid_from<=now()
              AND (binding.valid_until IS NULL OR binding.valid_until>now())))
      )
  )
$$;

DROP POLICY IF EXISTS iam_admin_users_management_scope ON iam.admin_users;
CREATE POLICY iam_admin_users_management_scope ON iam.admin_users
  USING(current_user='huahai_admin_data_rpc_owner' AND (
    iam.iam_capability_allows_user(user_id)
    OR iam.business_capability_allows_admin_user(user_id)))
  WITH CHECK(current_user='huahai_admin_data_rpc_owner'
    AND iam.iam_capability_allows_user(user_id));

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
  IF credential.credential_id IS NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:MFA_ENROLLMENT_NOT_PENDING'; END IF;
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
  IF challenge.challenge_hash IS NULL THEN RETURN jsonb_build_object('result','INVALID'); END IF;
  SELECT * INTO recovery FROM iam.admin_recovery_codes
    WHERE user_id=challenge.user_id AND code_hash=recovery_hash_value
      AND used_at IS NULL AND revoked_at IS NULL AND issued_at<=occurred_at
      AND expires_at>occurred_at ORDER BY issued_at DESC LIMIT 1 FOR UPDATE;
  IF recovery.recovery_code_id IS NULL THEN RETURN jsonb_build_object('result','INVALID'); END IF;
  IF (session_value->>'user_id')::uuid<>challenge.user_id
    OR NOT (session_value->>'mfa_assurance')::boolean
    OR (session_value->>'user_version')::bigint<>(SELECT version FROM iam.admin_users
      WHERE user_id=challenge.user_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  PERFORM admin_rpc.create_session(session_value);
  UPDATE iam.admin_recovery_codes SET used_at=occurred_at
    WHERE recovery_code_id=recovery.recovery_code_id;
  UPDATE iam.mfa_challenges SET consumed_at=occurred_at WHERE challenge_hash=challenge_hash_value;
  RETURN jsonb_build_object('result','ACCEPTED','user',admin_rpc.user_json(challenge.user_id));
END $$;

GRANT SELECT,INSERT ON TABLE iam.admin_mfa_credentials,iam.admin_recovery_codes
  TO huahai_admin_data_rpc_owner;
GRANT UPDATE ON TABLE iam.admin_mfa_credentials TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iam.admin_recovery_codes TO huahai_admin_rpc_owner;
GRANT UPDATE(used_at) ON TABLE iam.admin_recovery_codes TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.revoke_user_sessions(UUID,TIMESTAMPTZ)
  TO huahai_admin_data_rpc_owner;

ALTER FUNCTION iam.enforce_mfa_credential_update() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.business_capability_allows_admin_user(UUID)
  OWNER TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION iam.business_capability_allows_admin_user(UUID)
  TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION iam.business_capability_allows_admin_user(UUID)
  FROM PUBLIC,huahai_admin_login;
ALTER FUNCTION admin_rpc.encrypt_totp_envelope(TEXT,TEXT) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION admin_rpc.get_pending_mfa_envelope(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.start_mfa_enrollment(UUID,BYTEA,TEXT,TIMESTAMPTZ,JSONB)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.confirm_mfa_enrollment(UUID,BIGINT,TEXT[],TIMESTAMPTZ,JSONB)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ)
  OWNER TO huahai_admin_rpc_owner;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION admin_rpc.get_pending_mfa_envelope(UUID)
  FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.encrypt_totp_envelope(TEXT,TEXT),
  admin_rpc.get_pending_mfa_envelope(UUID),
  admin_rpc.start_mfa_enrollment(UUID,BYTEA,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.confirm_mfa_enrollment(UUID,BIGINT,TEXT[],TIMESTAMPTZ,JSONB),
  admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ)
TO huahai_admin_login;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- The marker upgrade is explicit evidence produced by 011, not a replay of 009.
UPDATE iam.schema_migrations SET
  contract_checksum=encode(public.digest(
    '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex'),
  last_verified_at=now(),
  details=details||jsonb_build_object('upgraded_by','011_admin_mfa_lifecycle',
    'previous_contract','009_admin_iam_management:v1:2026-09-03-user-role-management',
    'mfa_enrollment',true,'mfa_recovery',true,'mfa_reset',false)
WHERE migration_key='009_admin_iam_management' AND contract_checksum=encode(public.digest(
  '009_admin_iam_management:v1:2026-09-03-user-role-management','sha256'),'hex');

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='009_admin_iam_management' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex')) THEN
    RAISE EXCEPTION '011 failed to establish 009 v2 contract'; END IF;
END $$;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('011_admin_mfa_lifecycle',encode(public.digest(
  '011_admin_mfa_lifecycle:v1:2026-09-03','sha256'),'hex'),'APPLIED',now(),now(),
  jsonb_build_object('pending_restart',true,'pending_self_capability',true,
    'otpauth_uri_application_contract',true,'recovery_atomic_session',true,
    'mfa_reset',false,'evidence_preserving_rollback',true))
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
        AND procedure.proname IN ('start_mfa_enrollment','confirm_mfa_enrollment',
          'get_pending_mfa_envelope','consume_recovery_code')
        AND has_function_privilege('public',procedure.oid,'EXECUTE')))
$$;
ALTER FUNCTION admin_rpc.iam_management_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.iam_management_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.iam_management_contract_status() TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.mfa_lifecycle_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
  SELECT jsonb_build_object(
    'mfa_lifecycle_status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='011_admin_mfa_lifecycle'),
    'mfa_lifecycle_checksum',(SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='011_admin_mfa_lifecycle'),
    'iam_management_checksum',(SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='009_admin_iam_management'),
    'operations_status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='010_admin_operations_readonly'),
    'pending_owner',(SELECT owner_role.rolname FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace JOIN pg_roles owner_role ON owner_role.oid=procedure.proowner
      WHERE namespace.nspname='admin_rpc' AND procedure.proname='get_pending_mfa_envelope'),
    'public_mfa_execute',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
        AND procedure.proname IN ('start_mfa_enrollment','confirm_mfa_enrollment',
          'get_pending_mfa_envelope','consume_recovery_code')
        AND has_function_privilege('public',procedure.oid,'EXECUTE')),
    'mfa_action_mapping',iam.permission_for_admin_action('iam.mfa.enroll')='iam:mfa:enroll',
    'system_action_mapping',iam.permission_for_admin_action('system.read')='system:read',
    'business_candidate_policy',EXISTS(SELECT 1 FROM pg_policy policy
      WHERE policy.polrelid='iam.admin_users'::regclass
        AND policy.polname='iam_admin_users_management_scope'
        AND position('business_capability_allows_admin_user' IN pg_get_expr(
          policy.polqual,policy.polrelid))>0),
    'recovery_session_atomic',position('create_session' IN pg_get_functiondef(
      'admin_rpc.consume_recovery_code(character,character,jsonb,timestamp with time zone)'::regprocedure))>0,
    'mfa_reset',false)
$$;
ALTER FUNCTION admin_rpc.mfa_lifecycle_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mfa_lifecycle_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mfa_lifecycle_contract_status() TO huahai_admin_login;

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='011_admin_mfa_lifecycle' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '011_admin_mfa_lifecycle:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '011 marker was not applied'; END IF;
  IF iam.permission_for_admin_action('iam.mfa.enroll')<>'iam:mfa:enroll'
    OR iam.permission_for_admin_action('system.read')<>'system:read' THEN
    RAISE EXCEPTION '011 action mapping incomplete'; END IF;
  IF has_table_privilege('huahai_admin_login','iam.admin_mfa_credentials','SELECT,INSERT,UPDATE,DELETE')
    OR has_table_privilege('huahai_admin_login','iam.admin_recovery_codes','SELECT,INSERT,UPDATE,DELETE')
    THEN RAISE EXCEPTION 'admin LOGIN received forbidden MFA table access'; END IF;
  IF has_function_privilege('public',
    'admin_rpc.consume_recovery_code(character,character,jsonb,timestamp with time zone)','EXECUTE')
    OR has_function_privilege('public','admin_rpc.get_pending_mfa_envelope(uuid)','EXECUTE')
    THEN RAISE EXCEPTION 'PUBLIC received forbidden MFA RPC'; END IF;
END $$;

COMMIT;
