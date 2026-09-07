\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='014_admin_ingest_scope_projection' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '014_admin_ingest_scope_projection:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '015 requires exact APPLIED 014v1'; END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='015_admin_password_change'
      AND contract_checksum<>encode(public.digest(
        '015_admin_password_change:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '015_admin_password_change checksum mismatch'; END IF;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

GRANT SELECT ON TABLE iam.admin_users TO huahai_admin_rpc_owner;
GRANT UPDATE(password_hash,password_changed_at,updated_at,version)
  ON TABLE iam.admin_users TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.change_own_password(
  target_token_hash CHAR(64), target_user_id UUID, expected_password_hash TEXT,
  replacement_password_hash TEXT, changed_at TIMESTAMPTZ, event_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE token_row iam.admin_session_tokens%ROWTYPE;
DECLARE session_row iam.admin_sessions%ROWTYPE;
DECLARE user_row iam.admin_users%ROWTYPE;
DECLARE revoked_count INTEGER;
BEGIN
  IF session_user<>'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN'; END IF;
  IF replacement_password_hash NOT LIKE '$argon2id$%' OR changed_at IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF event_value->>'action' IS DISTINCT FROM 'auth.password.change'
      OR event_value->>'reason_code' IS DISTINCT FROM 'AUTH_PASSWORD_CHANGED'
      OR event_value->>'result' IS DISTINCT FROM 'SUCCESS'
      OR event_value->>'actor_hint' IS DISTINCT FROM target_user_id::text
      OR event_value->>'target_hint' IS DISTINCT FROM target_user_id::text
      OR (event_value->>'occurred_at')::timestamptz IS DISTINCT FROM changed_at THEN
    RAISE EXCEPTION 'HUAI_REASON:AUDIT_CONTEXT_INVALID'; END IF;
  SELECT * INTO token_row FROM iam.admin_session_tokens
    WHERE token_hash=target_token_hash FOR UPDATE;
  IF token_row.token_hash IS NULL OR token_row.revoked_at IS NOT NULL
      OR token_row.rotated_at IS NOT NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED'; END IF;
  SELECT * INTO session_row FROM iam.admin_sessions
    WHERE session_id=token_row.session_id FOR UPDATE;
  IF session_row.user_id<>target_user_id OR session_row.revoked_at IS NOT NULL
      OR session_row.issued_at>changed_at OR session_row.idle_expires_at<=changed_at
      OR session_row.absolute_expires_at<=changed_at
      OR changed_at>clock_timestamp()+interval '1 minute' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED'; END IF;
  SELECT * INTO user_row FROM iam.admin_users WHERE user_id=target_user_id FOR UPDATE;
  IF user_row.user_id IS NULL OR user_row.status<>'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_PASSWORD_CHANGE_FORBIDDEN'; END IF;
  IF user_row.version<>session_row.user_version OR user_row.password_hash<>expected_password_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_PASSWORD_CHANGED'; END IF;
  IF replacement_password_hash=expected_password_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_PASSWORD_REUSE'; END IF;

  UPDATE iam.admin_users SET password_hash=replacement_password_hash,
    password_changed_at=changed_at,updated_at=changed_at
    WHERE user_id=target_user_id RETURNING * INTO user_row;
  UPDATE iam.admin_sessions SET revoked_at=coalesce(revoked_at,changed_at),
    revoke_reason=coalesce(revoke_reason,'PASSWORD_CHANGED')
    WHERE user_id=target_user_id AND revoked_at IS NULL;
  GET DIAGNOSTICS revoked_count=ROW_COUNT;
  UPDATE iam.admin_session_tokens token SET revoked_at=coalesce(token.revoked_at,changed_at)
    FROM iam.admin_sessions session WHERE session.session_id=token.session_id
      AND session.user_id=target_user_id;
  PERFORM admin_rpc.record_security_event(event_value);
  RETURN jsonb_build_object('user',admin_rpc.user_json(target_user_id),
    'revoked_sessions',revoked_count);
END
$$;
ALTER FUNCTION admin_rpc.change_own_password(CHAR,UUID,TEXT,TEXT,TIMESTAMPTZ,JSONB)
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.change_own_password(CHAR,UUID,TEXT,TEXT,TIMESTAMPTZ,JSONB)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.change_own_password(CHAR,UUID,TEXT,TEXT,TIMESTAMPTZ,JSONB)
  TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.password_change_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
  SELECT jsonb_build_object(
    'status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='015_admin_password_change'),
    'checksum',(SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='015_admin_password_change'),
    'login_direct_user_access',has_table_privilege('huahai_admin_login',
      'iam.admin_users','SELECT,INSERT,UPDATE,DELETE'))
$$;
ALTER FUNCTION admin_rpc.password_change_contract_status()
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.password_change_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.password_change_contract_status()
  TO huahai_admin_login;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,
  applied_at,last_verified_at,details)
VALUES('015_admin_password_change',encode(public.digest(
  '015_admin_password_change:v1:2026-09-03','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('preserving',true,
    'optional_self_service',true,'all_sessions_revoked',true,'audit',true,'schema_change',false))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details
WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;

DO $$ BEGIN
  IF has_table_privilege('huahai_admin_login','iam.admin_users','SELECT,INSERT,UPDATE,DELETE')
    OR has_function_privilege('public',
      'admin_rpc.change_own_password(character,uuid,text,text,timestamp with time zone,jsonb)',
      'EXECUTE') THEN RAISE EXCEPTION '015 least privilege contract failed'; END IF;
END $$;
COMMIT;
