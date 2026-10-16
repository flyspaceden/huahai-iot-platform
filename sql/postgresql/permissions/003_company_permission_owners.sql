-- 最高负责人是显式公司关系，不从ORG_ADMIN或所有公司scope推断。
-- 平台最高或本公司现任可指定多位；任命写入逐次CAS、幂等审计并保护最后一位。
BEGIN;
CREATE TABLE iam.company_permission_owners (
 organization_id uuid NOT NULL REFERENCES iot.organizations,user_id uuid NOT NULL REFERENCES iam.admin_users,
 version bigint NOT NULL DEFAULT 1 CHECK(version>=1),state text NOT NULL CHECK(state IN ('ACTIVE','REVOKED')),
 appointed_by uuid NOT NULL REFERENCES iam.admin_users,appointed_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,user_id)
);
CREATE TABLE iam.company_permission_owner_events (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 user_id uuid NOT NULL REFERENCES iam.admin_users,actor_id uuid NOT NULL REFERENCES iam.admin_users,
 version bigint NOT NULL,command_id uuid NOT NULL,request_hash text NOT NULL,reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 before_value jsonb,after_value jsonb NOT NULL,occurred_at timestamptz NOT NULL DEFAULT now(),UNIQUE(actor_id,command_id)
);
ALTER TABLE iam.company_permission_owners OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.company_permission_owner_events OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.company_permission_owners ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.company_permission_owners FORCE ROW LEVEL SECURITY;
CREATE POLICY company_permission_owner_rpc ON iam.company_permission_owners TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
ALTER TABLE iam.company_permission_owner_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.company_permission_owner_events FORCE ROW LEVEL SECURITY;
CREATE POLICY company_permission_owner_event_rpc ON iam.company_permission_owner_events TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
REVOKE ALL ON iam.company_permission_owners,iam.company_permission_owner_events FROM PUBLIC,huahai_admin_login;
CREATE TRIGGER company_permission_owner_history_immutable BEFORE UPDATE OR DELETE ON iam.company_permission_owner_events FOR EACH ROW EXECUTE FUNCTION iam.reject_function_permission_history_mutation();

CREATE FUNCTION iam.company_permission_owner_active(target uuid,org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT EXISTS(SELECT 1 FROM iam.company_permission_owners o JOIN iam.admin_users u USING(user_id)
 WHERE o.user_id=target AND o.organization_id=org AND o.state='ACTIVE' AND u.status='ACTIVE' AND u.mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org
 AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))
$$;
ALTER FUNCTION iam.company_permission_owner_active(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.company_permission_owner_active(uuid,uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.company_permission_owner_active(uuid,uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION iam.function_actor_can_manage(actor uuid,target uuid,org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT EXISTS(SELECT 1 FROM iam.admin_users a WHERE a.user_id=actor AND a.status='ACTIVE' AND a.mfa_status='ENROLLED'
 AND (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.status='ACTIVE'
 AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
 OR (iam.company_permission_owner_active(actor,org)
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))
 AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=target AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))))
$$;

CREATE FUNCTION admin_rpc.is_company_permission_owner(target uuid,org uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid;
BEGIN
 actor:=iam.require_capability('function.permissions.self');
 IF actor<>target THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 RETURN iam.company_permission_owner_active(target,org);
END $$;
ALTER FUNCTION admin_rpc.is_company_permission_owner(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.is_company_permission_owner(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.is_company_permission_owner(uuid,uuid) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.get_function_permissions(target uuid,org uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
DECLARE actor uuid; capability_action text; data iam.function_permission_sets%ROWTYPE;
BEGIN
 SELECT actor_id,action INTO actor,capability_action FROM iam.request_capabilities
 WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current() AND action IN ('function.permissions.self','function.permissions.manage') LIMIT 1;
 IF actor IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED'; END IF;
 IF capability_action='function.permissions.self' AND actor<>target THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF actor<>target AND NOT iam.function_actor_can_manage(actor,target,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO data FROM iam.function_permission_sets WHERE user_id=target AND organization_id=org;
 RETURN jsonb_build_object('user_id',target,'organization_id',org,'version',coalesce(data.version,0),'grants',coalesce(data.grants,'[]'::jsonb),'surface_mode',coalesce(data.surface_mode,'BACKEND_AND_SCREEN'),'is_company_permission_owner',iam.company_permission_owner_active(target,org),'has_active_owner_appointment',EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.user_id=target AND o.organization_id=org AND o.state='ACTIVE'));
END $$;

CREATE FUNCTION admin_rpc.list_function_users(org uuid,after_user uuid,page_limit integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; rows jsonb;
BEGIN
 actor:=iam.require_capability('function.permissions.manage');
 IF NOT iam.function_actor_can_manage(actor,actor,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF page_limit NOT BETWEEN 1 AND 201 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.user_id),'[]'::jsonb) INTO rows FROM (
 SELECT u.user_id,u.display_name,u.status,u.version AS user_version,org AS organization_id,
 coalesce(p.version,0) AS version,coalesce(p.grants,'[]'::jsonb) AS grants,
 coalesce(p.surface_mode,'BACKEND_AND_SCREEN') AS surface_mode,
 iam.company_permission_owner_active(u.user_id,org) AS is_company_permission_owner
 FROM iam.admin_users u LEFT JOIN iam.function_permission_sets p ON p.user_id=u.user_id AND p.organization_id=org
 WHERE (after_user IS NULL OR u.user_id>after_user) AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))
 ORDER BY u.user_id LIMIT page_limit) r;
 RETURN rows;
END $$;
ALTER FUNCTION admin_rpc.list_function_users(uuid,uuid,integer) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.list_function_users(uuid,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.list_function_users(uuid,uuid,integer) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.set_function_permissions(target uuid,org uuid,expected bigint,new_grants jsonb,new_surface text,change_reason text,command uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
DECLARE actor uuid; old iam.function_permission_sets%ROWTYPE; previous iam.function_permission_events%ROWTYPE;
DECLARE body jsonb; hashed text; result jsonb; is_platform boolean;
BEGIN
 actor:=iam.require_capability('function.permissions.manage');
 PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:'||org::text,0));
 IF NOT iam.function_actor_can_manage(actor,target,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.user_id=target AND o.organization_id=org AND o.state='ACTIVE') AND (new_surface='SCREEN_ONLY' OR EXISTS(SELECT 1 FROM jsonb_array_elements(new_grants) g WHERE g->>'permission_code'='surface.backend.access' AND g->>'allowed'='false')) THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_REQUIRES_BACKEND'; END IF;
 IF expected IS NULL OR expected<0 OR command IS NULL OR new_surface NOT IN ('BACKEND_AND_SCREEN','SCREEN_ONLY') OR change_reason IS NULL OR length(btrim(change_reason)) NOT BETWEEN 1 AND 2000 OR jsonb_typeof(new_grants)<>'array' OR jsonb_array_length(new_grants)>52 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(new_grants) g WHERE jsonb_typeof(g)<>'object' OR (SELECT count(*) FROM jsonb_object_keys(g))<>2 OR NOT g ? 'permission_code' OR NOT g ? 'allowed' OR jsonb_typeof(g->'allowed')<>'boolean' OR NOT EXISTS(SELECT 1 FROM iam.function_permission_catalog c WHERE c.permission_code=g->>'permission_code' AND c.delegable)) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(new_grants) g GROUP BY g->>'permission_code' HAVING count(*)>1) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) INTO is_platform;
 IF NOT is_platform AND EXISTS(SELECT 1 FROM jsonb_array_elements(new_grants) g JOIN iam.function_permission_catalog c ON c.permission_code=g->>'permission_code' WHERE c.platform_only) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 SELECT coalesce(jsonb_agg(g ORDER BY g->>'permission_code'),'[]'::jsonb) INTO new_grants FROM jsonb_array_elements(new_grants) g;
 body:=jsonb_build_object('user_id',target,'organization_id',org,'expected_version',expected,'grants',new_grants,'surface_mode',new_surface,'reason',btrim(change_reason));
 hashed:=encode(public.digest(body::text,'sha256'),'hex');
 PERFORM pg_advisory_xact_lock(hashtextextended(actor::text||':'||command::text,0));
 SELECT * INTO previous FROM iam.function_permission_events WHERE actor_id=actor AND command_id=command;
 IF FOUND THEN
  IF previous.request_hash<>hashed THEN RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT'; END IF;
  RETURN previous.after_value||jsonb_build_object('replayed',true);
 END IF;
 INSERT INTO iam.function_permission_sets(user_id,organization_id,updated_by) VALUES(target,org,actor) ON CONFLICT DO NOTHING;
 SELECT * INTO old FROM iam.function_permission_sets WHERE user_id=target AND organization_id=org FOR UPDATE;
 IF old.version<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 UPDATE iam.function_permission_sets SET version=version+1,grants=new_grants,surface_mode=new_surface,updated_by=actor,updated_at=now() WHERE user_id=target AND organization_id=org;
 result:=jsonb_build_object('user_id',target,'organization_id',org,'version',expected+1,'grants',new_grants,'surface_mode',new_surface,'updated_by',actor,'updated_at',now(),'replayed',false);
 INSERT INTO iam.function_permission_events(actor_id,user_id,organization_id,command_id,request_hash,before_value,after_value,reason) VALUES(actor,target,org,command,hashed,to_jsonb(old),result,btrim(change_reason));
 INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash) VALUES(command,actor::text,'iam.function_permissions.replace',target::text,'RECORDED','FUNCTION_PERMISSIONS_UPDATED',hashed);
 RETURN result;
END $$;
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
  permission_org UUID;
  direct_override BOOLEAN;
  screen_mode TEXT;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  required_permission_code := CASE WHEN target_action IN ('surface.backend.access','surface.screen.access','function.permissions.self','function.permissions.manage') THEN CASE WHEN target_action='function.permissions.self' THEN 'surface.screen.access' WHEN target_action='function.permissions.manage' THEN 'iam:permissions:manage' ELSE target_action END ELSE iam.permission_for_admin_action(target_action) END;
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

  IF target_action='function.permissions.manage' AND (session_row.mfa_assurance NOT IN ('TOTP','RECOVERY_CODE') OR NOT iam.function_actor_can_manage(session_row.user_id,session_row.user_id,target_organization_id)) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  permission_org:=target_organization_id;
  IF permission_org IS NULL THEN
    SELECT CASE WHEN count(DISTINCT organization_id)=1 THEN min(organization_id::text)::uuid END INTO permission_org FROM iam.user_organization_scopes WHERE user_id=session_row.user_id AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now());
  END IF;
  IF required_permission_code IN ('iam:user:create','iam:user:update','iam:role:assign','iam:scope:assign') AND NOT (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=session_row.user_id AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) OR (permission_org IS NOT NULL AND iam.company_permission_owner_active(session_row.user_id,permission_org)) OR (permission_org IS NULL AND EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.user_id=session_row.user_id AND iam.company_permission_owner_active(o.user_id,o.organization_id)))) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  SELECT surface_mode INTO screen_mode FROM iam.function_permission_sets WHERE user_id=session_row.user_id AND organization_id=permission_org;
  direct_override:=iam.function_override(session_row.user_id,permission_org,required_permission_code);
  IF permission_org IS NULL THEN
    SELECT CASE WHEN bool_or(iam.function_override(session_row.user_id,s.organization_id,required_permission_code) IS TRUE) THEN true ELSE NULL END INTO direct_override FROM iam.user_organization_scopes s WHERE s.user_id=session_row.user_id AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now());
    SELECT CASE WHEN count(*)>0 AND bool_and(coalesce(p.surface_mode,'BACKEND_AND_SCREEN')='SCREEN_ONLY') THEN 'SCREEN_ONLY' ELSE NULL END INTO screen_mode FROM iam.user_organization_scopes s LEFT JOIN iam.function_permission_sets p ON p.user_id=s.user_id AND p.organization_id=s.organization_id WHERE s.user_id=session_row.user_id AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now());
  END IF;
  IF target_action<>'function.permissions.self' AND ((required_permission_code IN ('screen:read','surface.screen.access') AND iam.function_override(session_row.user_id,permission_org,'surface.screen.access') IS FALSE) OR direct_override IS FALSE OR (screen_mode='SCREEN_ONLY' AND required_permission_code NOT IN ('screen:read','surface.screen.access')) OR (required_permission_code NOT IN ('screen:read','surface.screen.access') AND iam.function_override(session_row.user_id,permission_org,'surface.backend.access') IS FALSE)) THEN RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
  IF target_action NOT IN ('function.permissions.self','function.permissions.manage') AND NOT (
    required_permission_code IN ('surface.backend.access','surface.screen.access') OR EXISTS (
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
    ) OR (direct_override IS TRUE AND (NOT EXISTS(SELECT 1 FROM iam.permissions p WHERE p.permission_code=required_permission_code AND p.risk_level='HIGH') OR session_row.mfa_assurance IN ('TOTP','RECOVERY_CODE')))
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
        (role.role_code = 'AUDITOR' AND (required_permission_code LIKE '%:read' OR target_action='function.permissions.self')))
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
CREATE FUNCTION admin_rpc.list_company_permission_owners(org uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; rows jsonb;
BEGIN
 actor:=iam.require_capability('function.permissions.manage');
 IF NOT iam.function_actor_can_manage(actor,actor,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('user_id',o.user_id,'organization_id',o.organization_id,'display_name',u.display_name,'state',o.state,'version',o.version,'appointed_by',o.appointed_by,'appointed_at',o.appointed_at) ORDER BY u.display_name,o.user_id),'[]'::jsonb) INTO rows
 FROM iam.company_permission_owners o JOIN iam.admin_users u USING(user_id) WHERE o.organization_id=org;
 RETURN rows;
END $$;
ALTER FUNCTION admin_rpc.list_company_permission_owners(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.list_company_permission_owners(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.list_company_permission_owners(uuid) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.set_company_permission_owner(target uuid,org uuid,expected bigint,new_state text,change_reason text,command uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; old iam.company_permission_owners%ROWTYPE; prior iam.company_permission_owner_events%ROWTYPE;
DECLARE result jsonb; hashed text;
BEGIN
 actor:=iam.require_capability('function.permissions.manage');
 PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:'||org::text,0));
 IF NOT iam.function_actor_can_manage(actor,actor,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF expected IS NULL OR expected<0 OR new_state NOT IN ('ACTIVE','REVOKED') OR command IS NULL OR change_reason IS NULL OR length(btrim(change_reason)) NOT BETWEEN 1 AND 2000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF new_state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE' AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))) THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_TARGET_NOT_ELIGIBLE'; END IF;
 IF new_state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)) THEN RAISE EXCEPTION 'HUAI_REASON:MFA_ENROLLMENT_REQUIRED'; END IF;
 IF new_state='ACTIVE' AND EXISTS(SELECT 1 FROM iam.function_permission_sets p WHERE p.user_id=target AND p.organization_id=org AND (p.surface_mode='SCREEN_ONLY' OR EXISTS(SELECT 1 FROM jsonb_array_elements(p.grants) g WHERE g->>'permission_code'='surface.backend.access' AND g->>'allowed'='false'))) THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_REQUIRES_BACKEND'; END IF;
 hashed:=encode(public.digest(jsonb_build_object('target',target,'organization_id',org,'expected_version',expected,'state',new_state,'reason',btrim(change_reason))::text,'sha256'),'hex');
 SELECT * INTO prior FROM iam.company_permission_owner_events WHERE actor_id=actor AND command_id=command;
 IF FOUND THEN IF prior.request_hash<>hashed THEN RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT'; END IF;RETURN prior.after_value||jsonb_build_object('replayed',true);END IF;
 SELECT * INTO old FROM iam.company_permission_owners WHERE user_id=target AND organization_id=org FOR UPDATE;
 IF coalesce(old.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF old.state=new_state THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_STATE_UNCHANGED'; END IF;
 IF new_state='REVOKED' AND old.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_NOT_ACTIVE'; END IF;
 IF new_state='REVOKED' AND old.state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.organization_id=org AND o.user_id<>target AND o.state='ACTIVE' AND iam.company_permission_owner_active(o.user_id,org)) THEN RAISE EXCEPTION 'HUAI_REASON:LAST_COMPANY_PERMISSION_OWNER:请先指定接任负责人，再撤销最后一位最高负责人'; END IF;
 INSERT INTO iam.company_permission_owners(organization_id,user_id,version,state,appointed_by) VALUES(org,target,expected+1,new_state,actor)
 ON CONFLICT(organization_id,user_id) DO UPDATE SET version=excluded.version,state=excluded.state,
 appointed_by=CASE WHEN excluded.state='ACTIVE' THEN actor ELSE company_permission_owners.appointed_by END,
 appointed_at=CASE WHEN excluded.state='ACTIVE' THEN now() ELSE company_permission_owners.appointed_at END,updated_at=now();
 SELECT to_jsonb(o)||jsonb_build_object('replayed',false) INTO result FROM iam.company_permission_owners o WHERE o.organization_id=org AND o.user_id=target;
 INSERT INTO iam.company_permission_owner_events(organization_id,user_id,actor_id,version,command_id,request_hash,reason,before_value,after_value) VALUES(org,target,actor,expected+1,command,hashed,btrim(change_reason),CASE WHEN old.user_id IS NULL THEN NULL ELSE to_jsonb(old) END,result);
 INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash) VALUES(command,actor::text,'iam.company_permission_owner.replace',target::text,'RECORDED','COMPANY_PERMISSION_OWNER_CHANGED',hashed);
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid) TO huahai_admin_login;

-- 农事运行角色只能查当前认证人/当前公司的绑定，不能任意枚举IAM身份或权限。
GRANT USAGE ON SCHEMA farm TO huahai_admin_rpc_owner;
GRANT SELECT(user_id,linked_admin_user_id,status) ON farm.business_users TO huahai_admin_rpc_owner;
GRANT SELECT(membership_id,user_id,organization_id,status) ON farm.company_memberships TO huahai_admin_rpc_owner;
CREATE FUNCTION farm.current_actor_is_company_permission_owner() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iam AS $$
 SELECT EXISTS(SELECT 1 FROM farm.business_users b WHERE b.user_id=farm.actor() AND b.status='ACTIVE' AND b.linked_admin_user_id IS NOT NULL AND iam.company_permission_owner_active(b.linked_admin_user_id,farm.company()))
$$;
ALTER FUNCTION farm.current_actor_is_company_permission_owner() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_actor_is_company_permission_owner() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_actor_is_company_permission_owner() TO huahai_farm_runtime;
CREATE FUNCTION farm.current_company_member_is_permission_owner(target_membership uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iam AS $$
 SELECT EXISTS(SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id) WHERE m.membership_id=target_membership AND m.organization_id=farm.company() AND m.status='ACTIVE' AND b.status='ACTIVE' AND b.linked_admin_user_id IS NOT NULL AND iam.company_permission_owner_active(b.linked_admin_user_id,farm.company()))
$$;
ALTER FUNCTION farm.current_company_member_is_permission_owner(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_company_member_is_permission_owner(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_company_member_is_permission_owner(uuid) TO huahai_farm_runtime;

ALTER FUNCTION iam.iam_actor_can_manage(uuid,uuid,timestamptz) RENAME TO iam_actor_can_manage_before_function_owners;
CREATE FUNCTION iam.iam_actor_can_manage(actor uuid,target uuid,checked_at timestamptz) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT iam.iam_actor_can_manage_before_function_owners(actor,target,checked_at) AND (
 EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=checked_at AND (ur.valid_until IS NULL OR ur.valid_until>checked_at)) OR (
 (SELECT count(DISTINCT organization_id) FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.valid_from<=checked_at AND (s.valid_until IS NULL OR s.valid_until>checked_at))=1
 AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=target AND r.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR') AND r.status='ACTIVE' AND ur.valid_from<=checked_at AND (ur.valid_until IS NULL OR ur.valid_until>checked_at))
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.valid_from<=checked_at AND (s.valid_until IS NULL OR s.valid_until>checked_at) AND iam.company_permission_owner_active(actor,s.organization_id))))
$$;
ALTER FUNCTION iam.iam_actor_can_manage(uuid,uuid,timestamptz) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.iam_actor_can_manage(uuid,uuid,timestamptz) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.iam_actor_can_manage(uuid,uuid,timestamptz) TO huahai_admin_data_rpc_owner;
ALTER FUNCTION iam.iam_actor_can_delegate(uuid,text,uuid[],uuid[],timestamptz,timestamptz) RENAME TO iam_actor_can_delegate_before_function_owners;
CREATE FUNCTION iam.iam_actor_can_delegate(actor uuid,role_code_value text,organization_ids uuid[],station_ids uuid[],requested_valid_until timestamptz,checked_at timestamptz) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT iam.iam_actor_can_delegate_before_function_owners(actor,role_code_value,organization_ids,station_ids,requested_valid_until,checked_at) AND (
 EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=checked_at AND (ur.valid_until IS NULL OR ur.valid_until>checked_at)) OR (cardinality(organization_ids)>0 AND NOT EXISTS(SELECT 1 FROM unnest(organization_ids) requested WHERE NOT iam.company_permission_owner_active(actor,requested))))
$$;
ALTER FUNCTION iam.iam_actor_can_delegate(uuid,text,uuid[],uuid[],timestamptz,timestamptz) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.iam_actor_can_delegate(uuid,text,uuid[],uuid[],timestamptz,timestamptz) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.iam_actor_can_delegate(uuid,text,uuid[],uuid[],timestamptz,timestamptz) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.create_admin_user(
  login_value TEXT,display_value TEXT,password_hash_value TEXT,
  organization_ids UUID[],station_ids UUID[],command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE item iam.admin_users%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('iam.user.create');
  IF NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) AND (cardinality(organization_ids)=0 OR EXISTS(SELECT 1 FROM unnest(organization_ids) requested WHERE NOT iam.company_permission_owner_active(actor,requested))) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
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
COMMIT;
