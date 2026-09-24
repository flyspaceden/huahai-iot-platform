\set ON_ERROR_STOP on
-- Restore monotonic session activity under out-of-order requests and token refresh.
-- Keep the original immutable-session trigger, absolute-expiry cap, roles and grants.
BEGIN;
SET LOCAL lock_timeout='10s';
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
      idle_expires_at = greatest(
        idle_expires_at, least(target_idle_expires_at, absolute_expires_at)
      )
  WHERE session_id = target_session_id AND revoked_at IS NULL
    AND absolute_expires_at > checked_at;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT token_hash INTO token_hash_value FROM iam.admin_session_tokens
  WHERE session_id = target_session_id AND rotated_at IS NULL AND revoked_at IS NULL;
  RETURN admin_rpc.session_json(target_session_id, token_hash_value);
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
  SET last_seen_at = greatest(last_seen_at, checked_at),
      idle_expires_at = greatest(
        idle_expires_at,
        least((replacement ->> 'idle_expires_at')::timestamptz, absolute_expires_at)
      )
  WHERE session_id = session_row.session_id;
  RETURN 'ROTATED';
EXCEPTION WHEN unique_violation THEN
  RETURN 'CONFLICT';
END
$$;

DO $$
BEGIN
  IF NOT has_function_privilege('huahai_admin_login',
      'admin_rpc.touch_session(uuid,timestamptz,timestamptz)', 'EXECUTE')
     OR NOT has_function_privilege('huahai_admin_login',
      'admin_rpc.rotate_session(character,jsonb,timestamptz)', 'EXECUTE')
  THEN RAISE EXCEPTION 'SESSION_FUNCTION_GRANTS_CHANGED'; END IF;
END $$;
COMMIT;
