-- 最高身份在本公司拥有全部业务权限；不回填或扩大普通成员的授权。
BEGIN;
CREATE FUNCTION iam.company_full_access_active(target uuid,org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT iam.company_permission_owner_active(target,org) OR EXISTS(
  SELECT 1 FROM iam.admin_users a WHERE a.user_id=target AND a.status='ACTIVE' AND a.mfa_status='ENROLLED'
  AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target
   AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)
  AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=target AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
$$;
ALTER FUNCTION iam.company_full_access_active(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.company_full_access_active(uuid,uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION farm.current_actor_is_company_permission_owner() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iam AS $$
 SELECT EXISTS(SELECT 1 FROM farm.business_users b WHERE b.user_id=farm.actor() AND b.status='ACTIVE'
  AND b.linked_admin_user_id IS NOT NULL AND iam.company_full_access_active(b.linked_admin_user_id,farm.company()))
$$;
CREATE OR REPLACE FUNCTION farm.current_company_member_is_permission_owner(target_membership uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iam AS $$
 SELECT EXISTS(SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
  WHERE m.membership_id=target_membership AND m.organization_id=farm.company()
   AND b.status='ACTIVE' AND b.linked_admin_user_id IS NOT NULL
   AND iam.company_full_access_active(b.linked_admin_user_id,farm.company()))
$$;
GRANT EXECUTE ON FUNCTION farm.current_actor_is_company_permission_owner() TO huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION farm.can_read_unit(target uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS(SELECT 1 FROM farm.production_units u
 JOIN iot.stations st ON st.station_id=u.station_id AND st.organization_id=u.organization_id
 JOIN iot.organizations o ON o.organization_id=u.organization_id
 LEFT JOIN farm.company_memberships m ON m.organization_id=u.organization_id AND m.user_id=farm.actor()
 WHERE u.unit_id=target AND u.organization_id=farm.company() AND st.status='ACTIVE' AND o.status='ACTIVE'
 AND (farm.current_actor_is_company_permission_owner() OR (m.status='ACTIVE'
  AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
   WHERE s.membership_id=m.membership_id AND s.organization_id=m.organization_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
    AND (s.station_id=u.station_id OR s.group_id=u.group_id OR s.unit_id=u.unit_id))))))
$$;
CREATE OR REPLACE FUNCTION farm.pond_map_member() RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT farm.current_actor_is_company_permission_owner() OR EXISTS(
  SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
  WHERE m.organization_id=farm.company() AND m.user_id=farm.actor() AND m.status='ACTIVE' AND b.status='ACTIVE')
$$;

CREATE OR REPLACE FUNCTION farm.pond_map_iam_context(actor_ref uuid,admin_ref uuid,org uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,farm AS $$
DECLARE roles text[]; station_ids uuid[]; restricted boolean; company_write boolean; highest boolean;
 settings iam.function_permission_sets%ROWTYPE;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM farm.business_users b JOIN iam.admin_users a ON a.user_id=b.linked_admin_user_id
  WHERE b.user_id=actor_ref AND b.status='ACTIVE' AND a.user_id=admin_ref AND a.status='ACTIVE') THEN RETURN NULL; END IF;
 SELECT coalesce(array_agg(r.role_code),'{}') INTO roles FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=admin_ref AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now());
 IF cardinality(roles)=0 THEN RETURN NULL; END IF;
 SELECT ('PLATFORM_SUPER_ADMIN'=ANY(roles)) OR EXISTS(
  SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=admin_ref AND s.organization_id=org
  AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) INTO company_write;
 IF NOT company_write AND NOT ('AUDITOR'=ANY(roles)) THEN RETURN NULL; END IF;
 IF ((roles && ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR']) OR EXISTS(
  SELECT 1 FROM iam.admin_users WHERE user_id=admin_ref AND mfa_status='ENROLLED')) AND NOT EXISTS(
  SELECT 1 FROM iam.admin_users a JOIN iam.admin_mfa_credentials c USING(user_id)
  WHERE a.user_id=admin_ref AND a.mfa_status='ENROLLED' AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL) THEN RETURN NULL; END IF;
 highest := iam.company_full_access_active(admin_ref,org);
 SELECT * INTO settings FROM iam.function_permission_sets WHERE user_id=admin_ref AND organization_id=org;
 IF NOT highest AND FOUND AND (settings.surface_mode='SCREEN_ONLY' OR EXISTS(SELECT 1 FROM jsonb_array_elements(settings.grants) g
   WHERE g->>'permission_code'='surface.backend.access' AND g->'allowed'='false'::jsonb)) THEN RETURN NULL; END IF;
 SELECT NOT highest AND EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=admin_ref) INTO restricted;
 SELECT coalesce(array_agg(station_id),'{}') INTO station_ids FROM iam.user_station_scopes
 WHERE user_id=admin_ref AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now());
 RETURN jsonb_build_object('admin_user_id',admin_ref,'iam_stations',CASE WHEN restricted THEN to_jsonb(station_ids) ELSE 'null'::jsonb END,
  'platform_super_admin','PLATFORM_SUPER_ADMIN'=ANY(roles),'company_write_allowed',company_write,
  'company_permission_owner',iam.company_permission_owner_active(admin_ref,org));
END $$;


CREATE FUNCTION iam.company_permission_allows(actor uuid,org uuid,code text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT iam.company_full_access_active(actor,org) AND
 EXISTS(SELECT 1 FROM iam.function_permission_catalog p WHERE p.permission_code=code
 AND (NOT p.platform_only OR EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
  AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))))
$$;
ALTER FUNCTION iam.company_permission_allows(uuid,uuid,text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.company_permission_allows(uuid,uuid,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION iam.authorize_request(session_token_hash character, target_action text, target_organization_id uuid DEFAULT NULL::uuid, target_station_id uuid DEFAULT NULL::uuid)
 RETURNS uuid
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'iot'
AS $$
DECLARE
  required_permission_code TEXT;
  session_row RECORD;
  is_global BOOLEAN;
  permission_org UUID;
  direct_override BOOLEAN;
  screen_mode TEXT;
  highest BOOLEAN;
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
  highest := iam.company_permission_allows(session_row.user_id,permission_org,required_permission_code)
   OR (permission_org IS NULL AND target_organization_id IS NULL AND EXISTS(
    SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=session_row.user_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
    AND iam.company_permission_allows(session_row.user_id,s.organization_id,required_permission_code)));
  IF highest AND session_row.mfa_assurance NOT IN ('TOTP','RECOVERY_CODE') THEN
   RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  SELECT surface_mode INTO screen_mode FROM iam.function_permission_sets WHERE user_id=session_row.user_id AND organization_id=permission_org;
  direct_override:=iam.function_override(session_row.user_id,permission_org,required_permission_code);
  IF permission_org IS NULL THEN
    SELECT CASE WHEN bool_or(iam.function_override(session_row.user_id,s.organization_id,required_permission_code) IS TRUE) THEN true ELSE NULL END INTO direct_override FROM iam.user_organization_scopes s WHERE s.user_id=session_row.user_id AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now());
    SELECT CASE WHEN count(*)>0 AND bool_and(coalesce(p.surface_mode,'BACKEND_AND_SCREEN')='SCREEN_ONLY') THEN 'SCREEN_ONLY' ELSE NULL END INTO screen_mode FROM iam.user_organization_scopes s LEFT JOIN iam.function_permission_sets p ON p.user_id=s.user_id AND p.organization_id=s.organization_id WHERE s.user_id=session_row.user_id AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now());
  END IF;
  IF NOT highest AND target_action<>'function.permissions.self' AND ((required_permission_code IN ('screen:read','surface.screen.access') AND iam.function_override(session_row.user_id,permission_org,'surface.screen.access') IS FALSE) OR direct_override IS FALSE OR (screen_mode='SCREEN_ONLY' AND required_permission_code NOT IN ('screen:read','surface.screen.access')) OR (required_permission_code NOT IN ('screen:read','surface.screen.access') AND iam.function_override(session_row.user_id,permission_org,'surface.backend.access') IS FALSE)) THEN RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
  IF NOT highest AND target_action NOT IN ('function.permissions.self','function.permissions.manage') AND NOT (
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
  IF target_station_id IS NOT NULL AND NOT is_global AND NOT highest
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

CREATE OR REPLACE FUNCTION iam.function_row_allows(actor uuid, org uuid, target_action text)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $$
 SELECT target_action<>'function.permissions.self' AND iam.permission_for_admin_action(target_action) IS NOT NULL
 AND (iam.permission_for_admin_action(target_action) NOT IN ('iam:mfa:enroll','iam:permissions:manage','iam:role:assign','iam:scope:assign','iam:user:create','iam:user:read','iam:user:update') OR iam.company_full_access_active(actor,org))
 AND (iam.company_permission_allows(actor,org,iam.permission_for_admin_action(target_action)) OR (
 (iam.permission_for_admin_action(target_action)<>'screen:read' OR iam.function_override(actor,org,'surface.screen.access') IS DISTINCT FROM false)
 AND NOT EXISTS(SELECT 1 FROM iam.function_permission_sets s WHERE s.user_id=actor AND s.organization_id=org AND s.surface_mode='SCREEN_ONLY' AND iam.permission_for_admin_action(target_action)<>'screen:read')
 AND (iam.permission_for_admin_action(target_action)='screen:read' OR iam.function_override(actor,org,'surface.backend.access') IS DISTINCT FROM false)
 AND iam.function_override(actor,org,iam.permission_for_admin_action(target_action)) IS DISTINCT FROM false
 AND (iam.function_override(actor,org,iam.permission_for_admin_action(target_action)) IS TRUE OR EXISTS(
 SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=actor AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()) AND p.permission_code=iam.permission_for_admin_action(target_action)))))
$$;

CREATE OR REPLACE FUNCTION iam.capability_allows(row_organization_id uuid, row_station_id uuid DEFAULT NULL::uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM iam.request_capabilities AS capability
    WHERE capability.backend_pid = pg_backend_pid()
      AND capability.transaction_id = txid_current()
      AND iam.function_row_allows(capability.actor_id,row_organization_id,capability.action)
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
            iam.company_full_access_active(capability.actor_id,row_organization_id)
            OR row_station_id IS NULL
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

CREATE OR REPLACE FUNCTION farm.water_monitor_station_visible(target uuid, whole_station boolean)
 RETURNS boolean
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog'
AS $$
 SELECT EXISTS(SELECT 1 FROM iot.stations st JOIN iot.organizations o USING(organization_id)
 LEFT JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor())
 LEFT JOIN farm.business_users bu ON bu.user_id=m.user_id AND bu.status='ACTIVE'
 WHERE st.station_id=target AND st.organization_id=farm.company() AND st.status='ACTIVE' AND st.source_type='DEVICE'
 AND o.status='ACTIVE' AND (farm.current_actor_is_company_permission_owner() OR (m.status='ACTIVE' AND bu.user_id IS NOT NULL)) AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY') OR EXISTS(
  SELECT 1 FROM farm.member_scopes s WHERE s.membership_id=m.membership_id
  AND s.organization_id=farm.company() AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
  AND (s.station_id=target OR NOT whole_station AND EXISTS(
   SELECT 1 FROM farm.production_units u WHERE u.station_id=target AND u.organization_id=farm.company()
   AND (u.group_id=s.group_id OR u.unit_id=s.unit_id))))))
$$;

CREATE OR REPLACE FUNCTION farm.collection_can_read_station(target uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $$
 SELECT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
 LEFT JOIN farm.company_memberships m ON m.organization_id=s.organization_id AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor())
 WHERE s.station_id=target AND s.organization_id=farm.company() AND s.status='ACTIVE' AND o.status='ACTIVE'
  AND (farm.current_actor_is_company_permission_owner() OR m.status='ACTIVE') AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY') OR EXISTS(SELECT 1 FROM farm.member_scopes grant_row
   WHERE grant_row.membership_id=m.membership_id AND grant_row.organization_id=m.organization_id
    AND grant_row.station_id=target AND grant_row.valid_from<=now()
    AND (grant_row.valid_until IS NULL OR grant_row.valid_until>now()))))
$$;

CREATE OR REPLACE FUNCTION farm.iot_history_page(selected_kind text, selected_unit uuid, selected_station uuid, selected_status text, since_at timestamp with time zone, until_at timestamp with time zone, after_at timestamp with time zone, after_id text, page_size integer)
 RETURNS TABLE(item jsonb, history_at timestamp with time zone, history_id text)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $$
BEGIN
 IF selected_kind IS NULL OR selected_station IS NULL OR selected_kind NOT IN ('alerts','station_alerts','advice')
  OR page_size IS NULL OR page_size NOT BETWEEN 1 AND 200 OR (after_at IS NULL)<>(after_id IS NULL)
  OR length(after_id)>96 OR (since_at IS NOT NULL AND until_at IS NOT NULL AND since_at>until_at)
  OR (selected_status IS NOT NULL AND selected_status NOT IN ('OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED'))
  OR (selected_kind='advice' AND selected_status IS NOT NULL) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_kind='advice' THEN RETURN QUERY SELECT * FROM farm.iot_history_page_pre_collection_066(
  selected_kind,selected_unit,selected_station,selected_status,since_at,until_at,after_at,after_id,page_size); RETURN; END IF;
 IF selected_kind='station_alerts' THEN
  IF selected_unit IS NOT NULL OR NOT EXISTS(SELECT 1 FROM iot.stations st JOIN iot.organizations org USING(organization_id)
   LEFT JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor())
   WHERE st.station_id=selected_station AND st.organization_id=farm.company() AND st.status='ACTIVE' AND org.status='ACTIVE'
   AND (farm.current_actor_is_company_permission_owner() OR m.status='ACTIVE') AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY') OR EXISTS(SELECT 1 FROM farm.member_scopes s
    WHERE s.membership_id=m.membership_id AND s.station_id=st.station_id AND s.valid_from<=now()
     AND (s.valid_until IS NULL OR s.valid_until>now())))) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(SELECT 1 FROM farm.production_units u
  WHERE u.unit_id=selected_unit AND u.station_id=selected_station AND u.organization_id=farm.company()) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN QUERY WITH alerts AS (
  SELECT a.*,farm.collection_evidence_target(a.evidence) attribution FROM iot.alerts a
  JOIN iot.stations st ON st.station_id=a.station_id AND st.organization_id=farm.company()
  WHERE (selected_status IS NULL OR a.status=selected_status) AND (since_at IS NULL OR a.triggered_at>=since_at)
   AND (until_at IS NULL OR a.triggered_at<=until_at) AND (after_at IS NULL OR (a.triggered_at,a.alert_id)<(after_at,after_id::uuid))
 ), matched AS (
  SELECT a.alert_id,selected_station AS station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   CASE WHEN a.attribution->>'managed'='true' THEN 'COLLECTION_PERIOD'
    WHEN selected_kind='alerts' AND a.evidence->>'unit_id'=selected_unit::text THEN 'UNIT_EVIDENCE'
    WHEN selected_kind='alerts' THEN 'POINT_BINDING' END association_basis,
   CASE WHEN selected_kind='alerts' THEN 'UNIT' ELSE 'STATION' END actual_scope
  FROM alerts a WHERE (a.attribution->>'managed'='true' AND a.attribution->>'resolution_state'='RESOLVED'
   AND a.attribution->>'business_station_id'=selected_station::text
   AND (selected_kind='station_alerts' OR a.attribution->>'unit_id'=selected_unit::text))
  OR (a.attribution->>'managed'='false' AND a.station_id=selected_station AND (selected_kind='station_alerts'
   OR a.evidence->>'unit_id'=selected_unit::text OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b
    WHERE b.unit_id=selected_unit AND b.point_id::text=a.evidence->>'point_id' AND b.valid_from<=a.triggered_at
     AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at))))
 ) SELECT to_jsonb(x),x.triggered_at,x.alert_id::text FROM matched x ORDER BY x.triggered_at DESC,x.alert_id DESC LIMIT page_size+1;
END $$;

CREATE OR REPLACE FUNCTION farm.iot_history_page_pre_collection_066(selected_kind text, selected_unit uuid, selected_station uuid, selected_status text, since_at timestamp with time zone, until_at timestamp with time zone, after_at timestamp with time zone, after_id text, page_size integer)
 RETURNS TABLE(item jsonb, history_at timestamp with time zone, history_id text)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog'
AS $$
BEGIN
 IF selected_kind IS NULL OR selected_station IS NULL OR selected_kind NOT IN ('alerts','station_alerts','advice') OR page_size NOT BETWEEN 1 AND 200
 OR page_size IS NULL OR (after_at IS NULL)<>(after_id IS NULL)
 OR length(after_id)>96 OR (since_at IS NOT NULL AND until_at IS NOT NULL AND since_at>until_at)
 OR (selected_status IS NOT NULL AND selected_status NOT IN ('OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED'))
 OR (selected_kind='advice' AND selected_status IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF selected_kind='station_alerts' THEN
  IF selected_unit IS NOT NULL OR NOT EXISTS(
   SELECT 1 FROM iot.stations st JOIN iot.organizations o USING(organization_id)
   LEFT JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor())
   WHERE st.station_id=selected_station AND st.organization_id=farm.company() AND st.status='ACTIVE'
   AND o.status='ACTIVE' AND (farm.current_actor_is_company_permission_owner() OR m.status='ACTIVE') AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY') OR EXISTS(
    SELECT 1 FROM farm.member_scopes s WHERE s.membership_id=m.membership_id AND s.station_id=st.station_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))) THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
 ELSIF NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(
  SELECT 1 FROM farm.production_units u WHERE u.unit_id=selected_unit AND u.station_id=selected_station
  AND u.organization_id=farm.company()) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 IF selected_kind IN ('alerts','station_alerts') THEN
  RETURN QUERY SELECT to_jsonb(x),x.triggered_at,x.alert_id::text FROM (
   SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
    CASE WHEN selected_kind='alerts' AND a.evidence->>'unit_id'=selected_unit::text THEN 'UNIT_EVIDENCE'
     WHEN selected_kind='alerts' THEN 'POINT_BINDING' ELSE NULL END AS association_basis,
    CASE WHEN selected_kind='alerts' THEN 'UNIT' ELSE 'STATION' END AS actual_scope
   FROM iot.alerts a WHERE a.station_id=selected_station
   AND (selected_kind='station_alerts' OR a.evidence->>'unit_id'=selected_unit::text OR EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit
    AND b.point_id::text=a.evidence->>'point_id' AND b.valid_from<=a.triggered_at
    AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at)))
   AND (selected_status IS NULL OR a.status=selected_status)
   AND (since_at IS NULL OR a.triggered_at>=since_at) AND (until_at IS NULL OR a.triggered_at<=until_at)
   AND (after_at IS NULL OR (a.triggered_at,a.alert_id)<(after_at,after_id::uuid))
   ORDER BY a.triggered_at DESC,a.alert_id DESC LIMIT page_size+1
  ) x ORDER BY x.triggered_at DESC,x.alert_id DESC;
 ELSE
  RETURN QUERY SELECT to_jsonb(x),x.generated_at,x.advice_id::text FROM (
   SELECT a.advice_id,a.station_id,a.batch_id,a.advice_type,a.severity,a.title,a.content,a.confidence,
    a.rule_version,a.model_name,a.model_version,a.review_status,a.valid_from,a.valid_until,a.generated_at,
    'BATCH_CONTEXT'::text AS association_basis
   FROM iot.decision_advice a WHERE a.station_id=selected_station AND a.review_status='APPROVED'
   AND a.valid_from<=now() AND (a.valid_until IS NULL OR a.valid_until>now())
   AND EXISTS(SELECT 1 FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
    WHERE l.batch_id=a.batch_id AND c.unit_id=selected_unit AND l.valid_until IS NULL)
   AND (since_at IS NULL OR a.generated_at>=since_at) AND (until_at IS NULL OR a.generated_at<=until_at)
   AND (after_at IS NULL OR (a.generated_at,a.advice_id::text)<(after_at,after_id))
   ORDER BY a.generated_at DESC,a.advice_id DESC LIMIT page_size+1
  ) x ORDER BY x.generated_at DESC,x.advice_id DESC;
 END IF;
END $$;

CREATE OR REPLACE FUNCTION farm.overview_iot_pre_collection_066(selected_units uuid[], selected_stations uuid[], selected_metrics integer[])
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog'
AS $$
DECLARE readings jsonb; warnings jsonb;
BEGIN
 IF selected_units IS NULL OR selected_stations IS NULL OR selected_metrics IS NULL
 OR cardinality(selected_units)>10000 OR cardinality(selected_stations)>10000 OR cardinality(selected_metrics)>12
 OR EXISTS(SELECT 1 FROM unnest(selected_units) x WHERE NOT farm.can_read_unit(x))
 OR EXISTS(SELECT 1 FROM unnest(selected_stations) x WHERE NOT EXISTS(
  SELECT 1 FROM iot.stations st LEFT JOIN farm.company_memberships m ON m.organization_id=st.organization_id
  WHERE st.station_id=x AND st.organization_id=farm.company() AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor()) AND (farm.current_actor_is_company_permission_owner() OR m.status='ACTIVE')
  AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY') OR EXISTS(SELECT 1 FROM farm.member_scopes s
   WHERE s.membership_id=m.membership_id AND s.station_id=x AND s.valid_from<=now()
   AND (s.valid_until IS NULL OR s.valid_until>now()))))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 WITH bound AS (
  SELECT DISTINCT b.unit_id,b.station_id,b.point_id,p.name point_name FROM farm.unit_point_bindings b
  JOIN iot.measurement_points p ON p.point_id=b.point_id AND p.station_id=b.station_id
  WHERE b.organization_id=farm.company() AND b.unit_id=ANY(selected_units)
  AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())
 ), expected AS (
  SELECT b.*,g.gateway_id,g.gateway_code,d->>'asset_id' asset_id,c->>'channel_id' channel_id,
   (o->>'metric_code')::integer metric_code,o->>'unit' unit,v.revision,v.payload_hash,
   c->>'binding_revision' binding_revision,g.auth_status,cs.reported_revision,cs.reported_hash
  FROM bound b JOIN iot.gateways g ON g.station_id=b.station_id
  JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision AND v.station_id=b.station_id AND v.node_id=g.node_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d->'template'->'outputs') o
  WHERE d->>'point_id'=b.point_id::text AND d->>'enabled'='true' AND c->>'enabled'='true'
  AND o->>'channel_key'=c->>'channel_key' AND (o->>'metric_code')::integer=ANY(selected_metrics)
 ), chosen AS (
  SELECT x.*,e.event_id,e.observed_at_ms,e.received_at,e.frozen FROM expected x
  LEFT JOIN iot.channel_public_latest pl ON pl.gateway_id=x.gateway_id AND pl.station_id=x.station_id AND pl.channel_id=x.channel_id AND pl.config_revision=x.revision
  LEFT JOIN iot.channel_ingest e ON e.event_id=pl.event_id AND e.station_id=x.station_id AND e.gateway_id=x.gateway_id AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.frozen->>'config_revision'=x.revision::text AND e.frozen->>'asset_id'=x.asset_id
   AND e.frozen->>'point_id'=x.point_id::text AND e.frozen->>'channel_id'=x.channel_id
   AND e.frozen->>'binding_revision'=x.binding_revision AND e.frozen->>'metric_code'=x.metric_code::text
   AND e.frozen->>'unit'=x.unit AND x.auth_status='ACTIVE' AND x.reported_hash=x.payload_hash
   AND EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=x.unit_id AND b.point_id=x.point_id
    AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('unit_id',unit_id,'station_id',station_id,'point_id',point_id,
  'point_name',point_name,'gateway_id',gateway_id,'gateway_name',gateway_code,'channel_id',channel_id,
  'metric_code',metric_code,'unit',unit,'observed_at',to_timestamp(observed_at_ms/1000.0),
  'received_at',received_at,'metric_binding',iot.runtime_metric_reference(frozen),'value_text',frozen->>'value','quality',frozen->>'quality',
  'calibration_state',frozen->>'calibration_state','source_type',frozen->>'source_type')),'[]'::jsonb)
 INTO readings FROM (SELECT DISTINCT ON(unit_id,gateway_id,channel_id) * FROM chosen
 ORDER BY unit_id,gateway_id,channel_id,observed_at_ms DESC NULLS LAST LIMIT 100001) x;
 IF jsonb_array_length(readings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 WITH selected AS (
  SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   ARRAY(SELECT DISTINCT u.unit_id FROM farm.production_units u WHERE u.unit_id=ANY(selected_units)
    AND u.station_id=a.station_id AND (a.evidence->>'unit_id'=u.unit_id::text OR EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=u.unit_id AND b.point_id::text=a.evidence->>'point_id'
      AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at)))) unit_ids
  FROM iot.alerts a JOIN iot.stations st ON st.station_id=a.station_id
  WHERE st.organization_id=farm.company() AND a.status IN ('OPEN','ACKNOWLEDGED')
 ) SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.triggered_at DESC,x.alert_id),'[]'::jsonb)
 INTO warnings FROM (SELECT * FROM selected WHERE cardinality(unit_ids)>0 OR station_id=ANY(selected_stations)
 ORDER BY triggered_at DESC,alert_id LIMIT 100001) x;
 IF jsonb_array_length(warnings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 RETURN jsonb_build_object('readings',readings,'alerts',warnings);
END $$;

CREATE OR REPLACE FUNCTION farm.alert_weather_point_options(selected_station uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $$
DECLARE target_unit uuid; facts jsonb; result jsonb;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
  LEFT JOIN farm.company_memberships m ON m.organization_id=s.organization_id AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor())
  WHERE s.station_id=selected_station AND s.organization_id=farm.company() AND s.status='ACTIVE'
   AND o.status='ACTIVE' AND (farm.current_actor_is_company_permission_owner() OR m.status='ACTIVE') AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY')
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=s.organization_id
     AND u.station_id=s.station_id AND farm.can_read_unit(u.unit_id)))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT unit_id INTO target_unit FROM farm.production_units WHERE organization_id=farm.company()
  AND station_id=selected_station AND farm.can_read_unit(unit_id) ORDER BY unit_id LIMIT 1;
 IF target_unit IS NULL THEN RETURN '[]'::jsonb; END IF;
 facts:=farm._alert_rule_observations(target_unit,now()-interval '7 days',now(),2000,ARRAY[]::uuid[]);
 IF (facts->>'has_more')::boolean THEN RAISE EXCEPTION 'HUAI_REASON:WEATHER_POINT_OPTIONS_TRUNCATED'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',x.point_id,'name',coalesce(p.name,'气象测点'),
  'metric_codes',x.metric_codes) ORDER BY x.point_id),'[]'::jsonb) INTO result
 FROM (SELECT (item->>'point_id')::uuid AS point_id,jsonb_agg(DISTINCT (item->>'metric_code')::integer) AS metric_codes
  FROM jsonb_array_elements(facts->'items') item WHERE item->>'current_source'='true'
  GROUP BY item->>'point_id') x
 LEFT JOIN iot.measurement_points p ON p.point_id=x.point_id;
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION farm.environment_source_point_options(selected_station uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $$
DECLARE result jsonb;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations org USING(organization_id)
  LEFT JOIN farm.company_memberships m ON m.organization_id=s.organization_id AND (farm.current_actor_is_company_permission_owner() OR m.user_id=farm.actor())
  WHERE s.station_id=selected_station AND s.organization_id=farm.company() AND s.status='ACTIVE'
   AND org.status='ACTIVE' AND (farm.current_actor_is_company_permission_owner() OR m.status='ACTIVE') AND ((farm.current_actor_is_company_permission_owner() OR m.scope_mode='ALL_COMPANY')
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=s.organization_id
      AND u.station_id=selected_station AND farm.can_read_unit(u.unit_id)))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=farm.company()
  AND u.station_id=selected_station AND farm.can_read_unit(u.unit_id)) THEN RETURN '[]'::jsonb; END IF;
 WITH approved_metrics AS MATERIALIZED (
  SELECT value AS definition FROM jsonb_array_elements(iot.runtime_metric_catalog())
 ), eligible AS MATERIALIZED (
  SELECT e.*,v.revision,v.station_id AS archived_station,v.payload_hash AS config_digest,d,c,o,
   p.name,metric.definition,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_public_latest latest JOIN iot.channel_ingest e ON e.event_id=latest.event_id
  JOIN iot.stations technical ON technical.station_id=e.station_id AND technical.organization_id=farm.company()
  JOIN iot.gateways g ON g.gateway_id=e.gateway_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  JOIN approved_metrics metric ON metric.definition->>'code'=e.frozen->>'metric_code'
   AND metric.definition->>'unit'=e.frozen->>'unit' AND metric.definition->>'value_type' IN('NUMBER','INTEGER')
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  JOIN iot.measurement_points p ON p.point_id::text=d->>'point_id' AND p.station_id=v.station_id
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL AND g.auth_status='ACTIVE'
   AND g.node_id=v.node_id AND g.station_id=v.station_id
   AND cs.reported_revision=v.revision AND cs.reported_hash=v.payload_hash
   AND d->>'enabled'='true' AND c->>'enabled'='true'
   AND e.observed_at_ms>=extract(epoch FROM (now()-interval '7 days'))*1000
   AND e.observed_at_ms<=extract(epoch FROM now())*1000
   -- 15项既有环境指标按其固定物理含义共享；不把所有OTHER或水质放进基地环境。
   AND (e.frozen->>'metric_code'=ANY(ARRAY['41101','41102','41103','41104','41105','41107','41108',
     '41111','41112','41115','41116','41117','41118','41119','41120'])
    OR (e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
       unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
     AND iot.metric_execution_contract_valid(metric.definition->'metadata')
     AND metric.definition#>>'{metadata,execution_contract,source_family}'='WEATHER_OBSERVED'
     AND metric.definition#>>'{metadata,execution_contract,wire_schema}'='HH-MQTT-v2'
     AND metric.definition#>>'{metadata,execution_contract,decoder}'='MODBUS_RTU_NUMERIC_V1'
     AND e.frozen->>'metric_source_family'='WEATHER_OBSERVED'
     AND e.frozen->>'metric_version_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     AND e.frozen->>'metric_version' ~ '^[1-9][0-9]*$'
     AND jsonb_typeof(e.frozen->'rule_sources')='array'
     AND (e.frozen->'rule_sources') ? 'WEATHER_OBSERVED'))
   AND NOT e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
    unnest(iot.runtime_metric_source_codes('WATER')) x))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.config_digest::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer)
   ELSE NULL END AS attribution FROM eligible e
 ), points AS (
  SELECT (e.d->>'point_id')::uuid AS point_id,e.name,
   jsonb_agg(DISTINCT (e.o->>'metric_code')::integer ORDER BY (e.o->>'metric_code')::integer) AS metric_codes
  FROM attributed e WHERE (NOT e.managed AND e.archived_station=selected_station)
   OR (e.managed AND e.attribution->>'resolution_state'='RESOLVED'
    AND e.attribution->>'business_station_id'=selected_station::text AND e.attribution->>'is_current'='true')
  GROUP BY e.d->>'point_id',e.name
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',p.point_id,'name',p.name,
  'metric_codes',p.metric_codes) ORDER BY p.name,p.point_id),'[]'::jsonb) INTO result FROM points p;
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION farm.collection_pending_readings_page(sensor uuid, since_at timestamp with time zone, until_at timestamp with time zone, after_at timestamp with time zone, after_id text, page_size integer)
 RETURNS TABLE(history_at timestamp with time zone, history_id text, item jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $$
DECLARE member farm.company_memberships%ROWTYPE;permission text;allowed boolean;
BEGIN
 IF NOT farm.pond_map_member() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 SELECT * INTO member FROM farm.company_memberships WHERE user_id=farm.actor() AND organization_id=farm.company() AND status='ACTIVE';
 FOREACH permission IN ARRAY ARRAY['collection.read','iot.telemetry.read'] LOOP
  SELECT coalesce((SELECT permission_row.allowed FROM farm.member_permission_overrides permission_row
   WHERE permission_row.organization_id=member.organization_id AND permission_row.membership_id=member.membership_id
    AND permission_row.permission_code=permission),
   CASE WHEN permission='collection.read' THEN member.role_code='COMPANY_ADMIN' ELSE member.role_code<>'PERMISSION_OWNER' END) INTO allowed;
  IF NOT coalesce(allowed,false) AND NOT farm.current_actor_is_company_permission_owner() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 END LOOP;
 IF sensor IS NULL OR NOT EXISTS(SELECT 1 FROM farm.physical_sensor_assets a WHERE a.physical_asset_id=sensor AND a.organization_id=farm.company()) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT farm.collection_can_read_sensor_current(sensor) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF since_at IS NULL OR until_at IS NULL OR since_at>=until_at OR until_at-since_at>interval '31 days'
  OR since_at<to_timestamp(0) OR until_at>timestamptz '2100-01-01 00:00:00+00'
  OR page_size IS NULL OR page_size NOT BETWEEN 1 AND 200 OR (after_at IS NULL)<>(after_id IS NULL)
  OR (after_id IS NOT NULL AND after_id !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 RETURN QUERY WITH candidates AS (
  SELECT e.*,technical.data_truth,
   farm.resolve_collection_source(e.gateway_id,
    CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
    v.revision,v.payload_hash::text,d->>'asset_id',c->>'channel_id',(c->>'binding_revision')::bigint,
    to_timestamp(e.observed_at_ms/1000.0),(o->>'metric_code')::integer) attribution
  FROM iot.channel_ingest e JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  JOIN iot.stations technical ON technical.station_id=e.station_id AND technical.organization_id=farm.company()
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL
   AND EXISTS(SELECT 1 FROM farm.sensor_channel_instances instance WHERE instance.physical_asset_id=sensor
    AND instance.organization_id=farm.company() AND instance.gateway_id=e.gateway_id
    AND instance.technical_asset_id=d->>'asset_id' AND instance.channel_id=c->>'channel_id'
    AND instance.binding_revision::text=c->>'binding_revision' AND instance.config_revision<=v.revision)
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'node_id'=v.node_id AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code' AND o->>'unit'=e.frozen->>'unit'
   AND e.observed_at_ms>=ceil(extract(epoch FROM since_at)*1000)::bigint
   AND e.observed_at_ms<ceil(extract(epoch FROM until_at)*1000)::bigint
   AND (after_at IS NULL OR (to_timestamp(e.observed_at_ms/1000.0),e.event_id)<(after_at,after_id::uuid))
 ), scoped AS (
  SELECT e.* FROM candidates e WHERE e.attribution->>'physical_asset_id'=sensor::text
   AND e.attribution->>'resolution_state' IN ('UNPROVEN','CONFLICT')
   AND e.attribution->>'reason_code'='COLLECTION_SOURCE_TIMELINE_CONFLICT'
   AND jsonb_typeof(e.attribution->'related_change_ids')='array' AND jsonb_array_length(e.attribution->'related_change_ids')>0
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    WHERE NOT EXISTS(SELECT 1 FROM farm.collection_changes change_row WHERE change_row.change_id::text=related.id AND change_row.organization_id=farm.company()))
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    JOIN farm.collection_changes change_row ON change_row.change_id::text=related.id AND change_row.organization_id=farm.company()
    CROSS JOIN LATERAL jsonb_array_elements(change_row.resources) resource(value)
    WHERE CASE resource.value->>'kind'
     WHEN 'GATEWAY' THEN NOT farm.collection_can_read_gateway_at((resource.value->>'id')::uuid,now())
     WHEN 'SENSOR' THEN NOT farm.collection_can_read_sensor_current((resource.value->>'id')::uuid)
     ELSE true END)
   AND NOT EXISTS(
    SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    JOIN farm.collection_changes change_row ON change_row.change_id::text=related.id AND change_row.organization_id=farm.company()
    CROSS JOIN LATERAL(
     SELECT value AS unit_ref FROM jsonb_array_elements_text(coalesce(change_row.payload->'scope_unit_ids','[]'::jsonb))
     UNION SELECT change_row.payload->>'unit_id'
     UNION SELECT change_row.payload->>'target_unit_id'
     UNION SELECT value->>'unit_id' FROM jsonb_array_elements(coalesce(change_row.before_value->'deployments','[]'::jsonb))
     UNION SELECT value->>'unit_id' FROM jsonb_array_elements(coalesce(change_row.after_value->'deployments','[]'::jsonb))
    ) units WHERE units.unit_ref IS NOT NULL AND NOT farm.can_read_unit(units.unit_ref::uuid)
   )
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    JOIN farm.collection_changes change_row ON change_row.change_id::text=related.id AND change_row.organization_id=farm.company()
    CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(change_row.payload->'scope_station_ids','[]'::jsonb)) stations(id)
    WHERE NOT farm.collection_can_read_station(stations.id::uuid))
 ) SELECT to_timestamp(e.observed_at_ms/1000.0),e.event_id::text,
  jsonb_build_object('event_id',e.event_id,'observed_at',to_timestamp(e.observed_at_ms/1000.0),'received_at',e.received_at,
   'gateway_id',e.gateway_id,'physical_asset_id',sensor,'channel_id',e.frozen->>'channel_id',
   'metric_code',(e.frozen->>'metric_code')::integer,'metric_name',metric.name,'unit',e.frozen->>'unit',
   'value_text',CASE WHEN jsonb_typeof(e.frozen->'value')='number' THEN e.frozen->>'value' END,
   'source_type',e.frozen->>'source_type','data_truth',e.data_truth,
   'quality_flags',jsonb_build_object('quality',e.frozen->>'quality','calibration_state',e.frozen->>'calibration_state','control_eligible',false),
   'resolution_state',e.attribution->>'resolution_state','collection_reason',e.attribution->>'reason_code',
   'related_change_ids',e.attribution->'related_change_ids','read_only',true)
 FROM scoped e LEFT JOIN iot.metric_definitions metric ON metric.code::text=e.frozen->>'metric_code'
 ORDER BY e.observed_at_ms DESC,e.event_id DESC LIMIT page_size+1;
END $$;

GRANT EXECUTE ON FUNCTION farm.current_actor_is_company_permission_owner() TO "huahai_admin_rpc_owner";
GRANT EXECUTE ON FUNCTION farm.current_actor_is_company_permission_owner() TO "huahai_farm_iot_read_owner";
GRANT EXECUTE ON FUNCTION farm.current_actor_is_company_permission_owner() TO "huahai_farm_water_read_owner";
COMMIT;
