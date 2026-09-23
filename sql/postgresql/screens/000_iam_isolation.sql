-- 基地独立大屏的共同 IAM 隔离前置迁移；不重算或移动业务历史数据。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
ALTER TABLE iam.admin_users ADD COLUMN IF NOT EXISTS station_scope_restricted BOOLEAN NOT NULL DEFAULT false;
GRANT UPDATE(station_scope_restricted) ON iam.admin_users TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION iam.station_scope_is_restricted(target UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT coalesce((SELECT station_scope_restricted FROM iam.admin_users WHERE user_id=target),true)
    OR EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=target)
$$;
ALTER FUNCTION iam.station_scope_is_restricted(UUID) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.station_scope_is_restricted(UUID) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.station_scope_is_restricted(UUID) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION iam.preserve_station_scope_limit()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
BEGIN
  IF TG_OP <> 'DELETE' THEN
    UPDATE iam.admin_users SET station_scope_restricted=true WHERE user_id=NEW.user_id AND NOT station_scope_restricted;
  END IF;
  IF TG_OP <> 'INSERT' THEN
    UPDATE iam.admin_users SET station_scope_restricted=true WHERE user_id=OLD.user_id AND NOT station_scope_restricted;
  END IF;
  RETURN NULL;
END $$;
ALTER FUNCTION iam.preserve_station_scope_limit() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.preserve_station_scope_limit() FROM PUBLIC,huahai_admin_login;
DROP TRIGGER IF EXISTS preserve_station_scope_limit ON iam.user_station_scopes;
CREATE TRIGGER preserve_station_scope_limit AFTER INSERT OR UPDATE OR DELETE ON iam.user_station_scopes
FOR EACH ROW EXECUTE FUNCTION iam.preserve_station_scope_limit();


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
      AND role.status = 'ACTIVE'
      AND (role.role_code = 'PLATFORM_SUPER_ADMIN' OR
        (role.role_code = 'AUDITOR' AND required_permission_code LIKE '%:read'))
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
     AND iam.station_scope_is_restricted(session_row.user_id) AND NOT EXISTS (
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
            AND role.status = 'ACTIVE'
      AND (role.role_code = 'PLATFORM_SUPER_ADMIN' OR
        (role.role_code = 'AUDITOR' AND iam.permission_for_admin_action(capability.action) LIKE '%:read'))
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
            OR NOT iam.station_scope_is_restricted(capability.actor_id)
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
      WHERE binding.user_id = users.user_id AND role.status = 'ACTIVE'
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
    'station_scope_restricted',iam.station_scope_is_restricted(users.user_id),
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

CREATE OR REPLACE FUNCTION iam.iam_actor_can_manage(actor UUID,target UUID,checked_at TIMESTAMPTZ)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
SELECT EXISTS(SELECT 1 FROM iam.admin_users a WHERE a.user_id=actor AND a.status='ACTIVE'
 AND a.mfa_status='ENROLLED' AND (
 EXISTS(SELECT 1 FROM iam.user_roles b JOIN iam.roles r USING(role_id) WHERE b.user_id=actor
   AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND b.valid_from<=checked_at
   AND (b.valid_until IS NULL OR b.valid_until>checked_at))
 OR (
 EXISTS(SELECT 1 FROM iam.user_roles b JOIN iam.roles r USING(role_id) WHERE b.user_id=actor
   AND r.role_code='ORG_ADMIN' AND r.status='ACTIVE' AND b.valid_from<=checked_at
   AND (b.valid_until IS NULL OR b.valid_until>checked_at))
 AND NOT EXISTS(SELECT 1 FROM iam.user_roles b JOIN iam.roles r USING(role_id) WHERE b.user_id=target
   AND r.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR'))
 AND (SELECT count(DISTINCT organization_id) FROM iam.user_organization_scopes WHERE user_id=actor
   AND valid_from<=checked_at AND (valid_until IS NULL OR valid_until>checked_at))=1
 AND (SELECT count(DISTINCT organization_id) FROM iam.user_organization_scopes WHERE user_id=target)=1
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes x JOIN iam.user_organization_scopes y USING(organization_id)
   WHERE x.user_id=actor AND y.user_id=target AND x.valid_from<=checked_at
   AND (x.valid_until IS NULL OR x.valid_until>checked_at))
 AND (NOT iam.station_scope_is_restricted(actor) OR (
   EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=target)
   AND NOT EXISTS(SELECT 1 FROM iam.user_station_scopes t WHERE t.user_id=target
     AND NOT EXISTS(SELECT 1 FROM iam.user_station_scopes x WHERE x.user_id=actor
       AND x.station_id=t.station_id AND x.valid_from<=checked_at
       AND (x.valid_until IS NULL OR x.valid_until>checked_at)))))
 )))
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
    AND role.status='ACTIVE' AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=checked_at
    AND (binding.valid_until IS NULL OR binding.valid_until>checked_at)
    AND (binding.valid_until IS NULL OR (requested_valid_until IS NOT NULL
      AND requested_valid_until<=binding.valid_until))) INTO is_platform;
  IF is_platform THEN RETURN true; END IF;
  IF role_code_value NOT IN ('VIEWER','STATION_OPERATOR') OR cardinality(organization_ids)<>1
    OR (SELECT count(DISTINCT organization_id) FROM iam.user_organization_scopes WHERE user_id=actor
      AND valid_from<=checked_at AND (valid_until IS NULL OR valid_until>checked_at))<>1
    THEN RETURN false; END IF;
  SELECT EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
    ON role.role_id=binding.role_id WHERE binding.user_id=actor AND role.status='ACTIVE' AND role.role_code='ORG_ADMIN'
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
  IF iam.station_scope_is_restricted(actor)
    AND (cardinality(station_ids)=0 OR EXISTS(SELECT 1 FROM unnest(station_ids) requested
      WHERE NOT EXISTS(SELECT 1 FROM iam.user_station_scopes scope WHERE scope.user_id=actor
        AND scope.station_id=requested AND scope.valid_from<=checked_at
        AND (scope.valid_until IS NULL OR scope.valid_until>checked_at)
        AND (scope.valid_until IS NULL OR (requested_valid_until IS NOT NULL
          AND requested_valid_until<=scope.valid_until))))) THEN RETURN false; END IF;
  RETURN true;
END $$;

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
      AND role.status='ACTIVE' AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    AND (cardinality(organization_ids)<>1
      OR (SELECT count(DISTINCT organization_id) FROM iam.user_organization_scopes WHERE user_id=actor
        AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now()))<>1
      OR (iam.station_scope_is_restricted(actor) AND (cardinality(station_ids)=0
        OR EXISTS(SELECT 1 FROM unnest(station_ids) station_value WHERE NOT EXISTS(
          SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor AND station_id=station_value
          AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())))))
      OR EXISTS(SELECT 1 FROM unnest(organization_ids) requested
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


INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('screens_000_iam_isolation',encode(public.digest('screens_000_iam_isolation:v1:2026-09-21','sha256'),'hex'),
'APPLIED',now(),now(),'{"station_expiry_fail_closed":true,"company_roles_bounded":true}'::jsonb)
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at
WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
