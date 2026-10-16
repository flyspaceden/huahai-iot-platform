-- 固定动作覆盖；不新增自定义角色，不改变设备、资金或高风险复核事实。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
CREATE TABLE iam.function_permission_catalog (
 permission_code text PRIMARY KEY,label text NOT NULL,group_code text NOT NULL,
 platform_only boolean NOT NULL DEFAULT false,delegable boolean NOT NULL DEFAULT true
);
INSERT INTO iam.function_permission_catalog VALUES
('admin_job:create','后台任务 · 新建','admin_job',false,true),
('admin_job:read','后台任务 · 查看','admin_job',false,true),
('advice:create','AI建议 · 新建','advice',false,true),
('advice:read','AI建议 · 查看','advice',false,true),
('advice:review','AI建议 · 复核','advice',false,true),
('alert:ack','预警 · acknowledge','alert',false,true),
('alert:dispose','预警 · 处理','alert',false,true),
('alert:read','预警 · 查看','alert',false,true),
('audit:export','审计 · 导出','audit',false,true),
('audit:read','审计 · 查看','audit',false,true),
('batch:cancel','养殖批次 · 取消','batch',false,true),
('batch:read','养殖批次 · 查看','batch',false,true),
('batch:update','养殖批次 · 修改','batch',false,true),
('change_request:read','change_request · 查看','change_request',false,true),
('feeding:prepare','智能饲喂 · 准备执行','feeding',false,true),
('feeding:read','智能饲喂 · 查看','feeding',false,true),
('feeding:review','智能饲喂 · 复核','feeding',false,true),
('feeding:safety_lock','智能饲喂 · lock','feeding',false,true),
('feeding:safety_release','智能饲喂 · release','feeding',false,true),
('gateway:activate','网关 · 启用','gateway',false,true),
('gateway:credential:rotate','网关 · 轮换凭据','gateway',false,true),
('gateway:read','网关 · 查看','gateway',false,true),
('gateway:revoke','网关 · 撤销','gateway',false,true),
('gateway:update','网关 · 修改','gateway',false,true),
('iam:mfa:enroll','人员与权限 · 登记','iam',false,false),
('iam:role:assign','人员与权限 · 分配','iam',false,false),
('iam:role:read','人员与权限 · 查看','iam',false,true),
('iam:scope:assign','人员与权限 · 分配','iam',false,false),
('iam:user:create','人员与权限 · 新建','iam',false,false),
('iam:user:read','人员与权限 · 查看','iam',false,false),
('iam:user:update','人员与权限 · 修改','iam',false,false),
('inspection:create','检验 · 新建','inspection',false,true),
('inspection:finalize','检验 · 完成','inspection',false,true),
('inspection:read','检验 · 查看','inspection',false,true),
('metric:change','指标 · 变更','metric',true,true),
('metric:read','指标 · 查看','metric',false,true),
('organization:read','公司 · 查看','organization',false,true),
('organization:update','公司 · 修改','organization',true,true),
('screen:configure','大屏 · 配置','screen',false,true),
('screen:publish','大屏 · 发布','screen',false,true),
('screen:read','大屏 · 查看','screen',false,true),
('screen:template-manage','公司大屏模板管理','screen',false,true),
('sensor:calibrate','传感器 · 新建','sensor',false,true),
('sensor:read','传感器 · 查看','sensor',false,true),
('sensor:update','传感器 · 修改','sensor',false,true),
('station:read','基地 · 查看','station',false,true),
('station:update','基地 · 修改','station',false,true),
('system:read','系统 · 查看','system',false,true),
('telemetry:correct','遥测数据 · 新建','telemetry',false,true),
('telemetry:read','遥测数据 · 查看','telemetry',false,true),
('surface.backend.access','进入管理后台','surface',false,true),
('surface.screen.access','进入只读大屏','surface',false,true),
('iam:permissions:manage','公司最高负责人管理功能权限','iam',false,false);
CREATE TABLE iam.function_permission_sets (
 user_id uuid NOT NULL REFERENCES iam.admin_users,organization_id uuid NOT NULL REFERENCES iot.organizations,
 version bigint NOT NULL DEFAULT 0 CHECK(version>=0),surface_mode text NOT NULL DEFAULT 'BACKEND_AND_SCREEN'
 CHECK(surface_mode IN ('BACKEND_AND_SCREEN','SCREEN_ONLY')),grants jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(grants)='array'),
 updated_by uuid NOT NULL REFERENCES iam.admin_users,updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(user_id,organization_id)
);
CREATE TABLE iam.function_permission_events (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),actor_id uuid NOT NULL REFERENCES iam.admin_users,
 user_id uuid NOT NULL REFERENCES iam.admin_users,organization_id uuid NOT NULL REFERENCES iot.organizations,
 command_id uuid NOT NULL,request_hash text NOT NULL,before_value jsonb NOT NULL,after_value jsonb NOT NULL,
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),occurred_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(actor_id,command_id)
);
ALTER TABLE iam.function_permission_catalog OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.function_permission_sets OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.function_permission_events OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.function_permission_sets ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.function_permission_sets FORCE ROW LEVEL SECURITY;
CREATE POLICY function_permission_rpc ON iam.function_permission_sets TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
ALTER TABLE iam.function_permission_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.function_permission_events FORCE ROW LEVEL SECURITY;
CREATE POLICY function_permission_event_rpc ON iam.function_permission_events TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
REVOKE ALL ON iam.function_permission_catalog,iam.function_permission_sets,iam.function_permission_events FROM PUBLIC,huahai_admin_login;
GRANT SELECT ON iam.function_permission_catalog,iam.function_permission_sets TO huahai_admin_data_rpc_owner;

CREATE FUNCTION iam.function_actor_can_manage(actor uuid,target uuid,org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT EXISTS(SELECT 1 FROM iam.admin_users a WHERE a.user_id=actor AND a.status='ACTIVE' AND a.mfa_status='ENROLLED'
 AND (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.status='ACTIVE'
 AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
 OR (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.status='ACTIVE'
 AND r.role_code='ORG_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
 AND (SELECT count(DISTINCT organization_id) FROM iam.user_organization_scopes s WHERE s.user_id=actor AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))=1
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=actor AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))
 AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=target AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))))
$$;
ALTER FUNCTION iam.function_actor_can_manage(uuid,uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.function_actor_can_manage(uuid,uuid,uuid) FROM PUBLIC,huahai_admin_login;

CREATE FUNCTION iam.function_override(target uuid,org uuid,code text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT (g->>'allowed')::boolean FROM iam.function_permission_sets s CROSS JOIN LATERAL jsonb_array_elements(s.grants) g
 WHERE s.user_id=target AND s.organization_id=org AND g->>'permission_code'=code LIMIT 1
$$;
ALTER FUNCTION iam.function_override(uuid,uuid,text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.function_override(uuid,uuid,text) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.function_override(uuid,uuid,text) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.get_function_permissions(target uuid,org uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
DECLARE actor uuid; capability_action text; data iam.function_permission_sets%ROWTYPE;
BEGIN
 SELECT actor_id,action INTO actor,capability_action FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current()
 AND action IN ('function.permissions.self','iam.user.read') LIMIT 1;
 IF actor IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED'; END IF;
 IF capability_action='function.permissions.self' AND actor<>target THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF actor<>target AND NOT iam.function_actor_can_manage(actor,target,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO data FROM iam.function_permission_sets WHERE user_id=target AND organization_id=org;
 RETURN jsonb_build_object('user_id',target,'organization_id',org,'version',coalesce(data.version,0),'grants',coalesce(data.grants,'[]'::jsonb),'surface_mode',coalesce(data.surface_mode,'BACKEND_AND_SCREEN'));
END $$;
ALTER FUNCTION admin_rpc.get_function_permissions(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.get_function_permissions(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.get_function_permissions(uuid,uuid) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.set_function_permissions(target uuid,org uuid,expected bigint,new_grants jsonb,new_surface text,change_reason text,command uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
DECLARE actor uuid; old iam.function_permission_sets%ROWTYPE; previous iam.function_permission_events%ROWTYPE;
DECLARE body jsonb; hashed text; result jsonb; is_platform boolean;
BEGIN
 actor:=iam.require_capability('iam.user.update');
 IF NOT iam.function_actor_can_manage(actor,target,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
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
ALTER FUNCTION admin_rpc.set_function_permissions(uuid,uuid,bigint,jsonb,text,text,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.set_function_permissions(uuid,uuid,bigint,jsonb,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.set_function_permissions(uuid,uuid,bigint,jsonb,text,text,uuid) TO huahai_admin_login;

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
  required_permission_code := CASE WHEN target_action IN ('surface.backend.access','surface.screen.access','function.permissions.self') THEN CASE WHEN target_action='function.permissions.self' THEN 'surface.screen.access' ELSE target_action END ELSE iam.permission_for_admin_action(target_action) END;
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

  permission_org:=target_organization_id;
  IF permission_org IS NULL THEN
    SELECT CASE WHEN count(DISTINCT organization_id)=1 THEN min(organization_id::text)::uuid END INTO permission_org FROM iam.user_organization_scopes WHERE user_id=session_row.user_id AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now());
  END IF;
  SELECT surface_mode INTO screen_mode FROM iam.function_permission_sets WHERE user_id=session_row.user_id AND organization_id=permission_org;
  direct_override:=iam.function_override(session_row.user_id,permission_org,required_permission_code);
  IF permission_org IS NULL THEN
    SELECT CASE WHEN bool_or(iam.function_override(session_row.user_id,s.organization_id,required_permission_code) IS TRUE) THEN true ELSE NULL END INTO direct_override FROM iam.user_organization_scopes s WHERE s.user_id=session_row.user_id AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now());
    SELECT CASE WHEN count(*)>0 AND bool_and(coalesce(p.surface_mode,'BACKEND_AND_SCREEN')='SCREEN_ONLY') THEN 'SCREEN_ONLY' ELSE NULL END INTO screen_mode FROM iam.user_organization_scopes s LEFT JOIN iam.function_permission_sets p ON p.user_id=s.user_id AND p.organization_id=s.organization_id WHERE s.user_id=session_row.user_id AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now());
  END IF;
  IF target_action<>'function.permissions.self' AND ((required_permission_code IN ('screen:read','surface.screen.access') AND iam.function_override(session_row.user_id,permission_org,'surface.screen.access') IS FALSE) OR direct_override IS FALSE OR (screen_mode='SCREEN_ONLY' AND required_permission_code NOT IN ('screen:read','surface.screen.access')) OR (required_permission_code NOT IN ('screen:read','surface.screen.access') AND iam.function_override(session_row.user_id,permission_org,'surface.backend.access') IS FALSE)) THEN RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
  IF target_action <> 'function.permissions.self' AND NOT (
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

ALTER FUNCTION iam.authorize_request(char,text,uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.authorize_request(char,text,uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.authorize_request(char,text,uuid,uuid) TO huahai_admin_login;
CREATE FUNCTION iam.function_row_allows(actor uuid,org uuid,target_action text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT target_action<>'function.permissions.self' AND iam.permission_for_admin_action(target_action) IS NOT NULL
 AND (iam.permission_for_admin_action(target_action)<>'screen:read' OR iam.function_override(actor,org,'surface.screen.access') IS DISTINCT FROM false)
 AND NOT EXISTS(SELECT 1 FROM iam.function_permission_sets s WHERE s.user_id=actor AND s.organization_id=org AND s.surface_mode='SCREEN_ONLY' AND iam.permission_for_admin_action(target_action)<>'screen:read')
 AND (iam.permission_for_admin_action(target_action)='screen:read' OR iam.function_override(actor,org,'surface.backend.access') IS DISTINCT FROM false)
 AND iam.function_override(actor,org,iam.permission_for_admin_action(target_action)) IS DISTINCT FROM false
 AND (iam.function_override(actor,org,iam.permission_for_admin_action(target_action)) IS TRUE OR EXISTS(
 SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=actor AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()) AND p.permission_code=iam.permission_for_admin_action(target_action)))
$$;
ALTER FUNCTION iam.function_row_allows(uuid,uuid,text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.function_row_allows(uuid,uuid,text) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.function_row_allows(uuid,uuid,text) TO huahai_admin_data_rpc_owner;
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

ALTER FUNCTION iam.capability_allows(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
CREATE FUNCTION iam.reject_function_permission_history_mutation() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN RAISE EXCEPTION 'function permission audit is immutable'; END $$;
ALTER FUNCTION iam.reject_function_permission_history_mutation() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.reject_function_permission_history_mutation() FROM PUBLIC;
CREATE TRIGGER function_permission_history_immutable BEFORE UPDATE OR DELETE ON iam.function_permission_events FOR EACH ROW EXECUTE FUNCTION iam.reject_function_permission_history_mutation();
COMMIT;
