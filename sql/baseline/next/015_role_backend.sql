-- 电脑后台权限按职责派生 + 所有在用成员可用手机号登录电脑（2026-11-24，用户系统简化第三期 Task 3，计划见
-- docs/plans/USER_SYSTEM_PHASE3_PLAN_20261124.md Task 3）：
--   iam.is_member_shadow_account(target)      “成员影子账号”：登录名恰为 sms_<64 位十六进制>、关联了某个 farm.business_users、
--                                             除 VIEWER 外没有任何在效系统角色（admin / yongxing 等旧后台账号不算）。
--   iam.farm_member_permission(target,org,code)
--     target 是成员影子账号、在 org 有 ACTIVE 成员关系且不是在任公司超级管理员（iam.company_permission_owners ACTIVE）→
--     对任何码返回明确的 true / false：平台专属码一律 false；否则 本人这个码的个人调整（farm.member_permission_overrides）>
--     个人调整里允许的码所在清单项的隐含读码 > 职责默认（farm.role_allows_backend，含所有成员都有的基础码）。
--     没有有效任命的 COMPANY_ADMIN 按场长（MANAGER）算（与农事侧 014 / effective_permissions 同一口径）。
--     其他情况（旧后台账号、公司超管、不是本公司在用成员）返回 NULL，原逻辑不变。
--   iam.function_override                     CREATE OR REPLACE：最前面先看 iam.farm_member_permission（NULL 时逐字走原逻辑）。
--                                             authorize_request / function_row_allows / function_action_eligible /
--                                             mqtt_function_grant / screen_assert 等经它判定的地方一起按职责派生；
--                                             VIEWER 角色自带的读权限被职责结果压住（派生值为 false 时直接拒绝）。
--   iam.farm_member_grants(target,org)        派生时返回全部后台码的 [{permission_code, allowed}]，否则 NULL。
--   admin_rpc.get_function_permissions        CREATE OR REPLACE：派生时 grants 返回派生结果、inherit_role_permissions=false、
--                                             role_derived=true，Python FunctionPermissionService._project 与 SQL 两层一致。
--   admin_rpc.ensure_member_shadow_account(phone, phone_hash, password_hash)
--     只在短信登录（验证码通过）找不到手机号身份时调用；手机号 + 密码登录不调用，只认已有账号
--     （只授 huahai_admin_login，且要求 session_user 是它）：
--     这个手机号的人（farm.business_users ACTIVE）在任一公司有 ACTIVE 成员关系、还没有关联账号 → 建影子账号
--     （同 011 provision 的建账部分：sms_<摘要>、VIEWER、手机号身份 password_disabled=false、关联 linked_admin_user_id），
--     并按成员关系补公司范围（ACTIVE 的开、非 ACTIVE 的结束）；已关联成员影子账号 → 只补齐公司范围；
--     没有在用成员关系 / 已关联旧后台账号 / 手机号身份或登录名已被占用 → 不动，返回 NULL（与改动前一样不能登录）。
--   farm.sync_member_shadow_scope（成员表 AFTER INSERT OR UPDATE OF status 触发器）：成员影子账号的成员关系变为非 ACTIVE
--     → 结束该公司的 iam.user_organization_scopes（valid_until，同 reset_linked_member_access 的写法）；变回 / 新建 ACTIVE
--     → 没有在效范围时补一行。farm.reset_linked_member_access 不动（停用路径它也会结束范围，两者幂等）。
--   §6.4 剩余“人员必须已绑验证器”的检查改为 (NOT iam.mfa_required() OR 原条件)，只包人员级条件（同 010，会话等级检查不动）：
--     farm.ensure_current_admin_actor、farm.add_current_company_admin_member、farm.pond_map_iam_context、
--     iam.admin_can_self_approve、admin_rpc.apply_phase5_metric_request、admin_rpc.review_phase5_metric_request。
--   admin_rpc.calibration_actor_is_current     原先只认旧 IAM 角色的 sensor:calibrate + 已绑验证器，改为经
--                                             iam.function_action_eligible（职责派生 / 功能授权 / 旧角色 + 验证器开关 + 公司与基地范围）。
-- 改写的已有函数均从当前库 pg_get_functiondef 原文复制，只改上述条件；CREATE OR REPLACE 保留属主与授权。
-- 新函数 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，属主 huahai_admin_rpc_owner，只授实际调用角色。
-- 补充授权（只给定义者属主 huahai_admin_rpc_owner）：farm.member_permission_overrides 只读 + 行级策略
-- member_permission_iam_lookup（同已有 member_scope_iam_lookup 写法）、farm.permission_items 只读。不授 BYPASSRLS。
-- 依赖 010（iam.mfa_required）、011、013（farm.role_allows_backend / farm.permission_items）。可重复执行。
-- 回退：sql/baseline/next/rollback/015_role_backend_down.sql（原样恢复改写的函数、删新函数与触发器、收回补充授权；
-- 不删已建的影子账号与公司范围）
BEGIN;

-- ── 补充授权（定义者属主读成员个人调整与清单镜像） ─────────────────────────────────────
GRANT SELECT ON TABLE farm.member_permission_overrides TO huahai_admin_rpc_owner;
DROP POLICY IF EXISTS member_permission_iam_lookup ON farm.member_permission_overrides;
CREATE POLICY member_permission_iam_lookup ON farm.member_permission_overrides
  FOR SELECT TO huahai_admin_rpc_owner USING (true);
GRANT SELECT ON TABLE farm.permission_items TO huahai_admin_rpc_owner;

-- ── 成员影子账号 ─────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION iam.is_member_shadow_account(target uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (SELECT 1 FROM iam.admin_users a
                 WHERE a.user_id = target AND a.login_name::text ~ '^sms_[0-9a-f]{64}$')
    AND EXISTS (SELECT 1 FROM farm.business_users b WHERE b.linked_admin_user_id = target)
    AND NOT EXISTS (SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
                    WHERE ur.user_id = target AND r.role_code <> 'VIEWER'
                      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
$$;
ALTER FUNCTION iam.is_member_shadow_account(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.is_member_shadow_account(uuid) FROM PUBLIC;

-- ── 按职责派生的后台权限 ──────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION iam.farm_member_permission(target uuid, org uuid, code text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH member AS (
    SELECT m.organization_id, m.membership_id,
           CASE WHEN m.role_code = 'COMPANY_ADMIN' THEN 'MANAGER' ELSE m.role_code END AS role_code
    FROM farm.business_users b
    JOIN farm.company_memberships m ON m.user_id = b.user_id
    JOIN iam.admin_users a ON a.user_id = b.linked_admin_user_id
    WHERE b.linked_admin_user_id = target AND m.organization_id = org
      AND b.status = 'ACTIVE' AND m.status = 'ACTIVE' AND a.status = 'ACTIVE'
      AND iam.is_member_shadow_account(target)
      AND NOT EXISTS (SELECT 1 FROM iam.company_permission_owners o
                      WHERE o.organization_id = org AND o.user_id = target AND o.state = 'ACTIVE')
    ORDER BY m.membership_id
    LIMIT 1
  )
  SELECT CASE
    WHEN code IS NULL THEN NULL
    WHEN EXISTS (SELECT 1 FROM iam.function_permission_catalog c WHERE c.permission_code = code AND c.platform_only)
      THEN false
    ELSE coalesce(
      (SELECT o.allowed FROM farm.member_permission_overrides o
       WHERE o.organization_id = member.organization_id AND o.membership_id = member.membership_id
         AND o.permission_code = code),
      CASE WHEN EXISTS (
        SELECT 1 FROM farm.member_permission_overrides o
        JOIN farm.permission_items i ON o.permission_code = ANY (i.backend_codes)
        WHERE o.organization_id = member.organization_id AND o.membership_id = member.membership_id
          AND o.allowed AND code = ANY (i.backend_implied)) THEN true END,
      farm.role_allows_backend(member.role_code, code))
  END
  FROM member
$$;
ALTER FUNCTION iam.farm_member_permission(uuid, uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.farm_member_permission(uuid, uuid, text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION iam.farm_member_grants(target uuid, org uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT CASE WHEN iam.farm_member_permission(target, org, 'surface.backend.access') IS NULL THEN NULL ELSE (
    SELECT coalesce(jsonb_agg(jsonb_build_object(
             'permission_code', codes.code,
             'allowed', coalesce(iam.farm_member_permission(target, org, codes.code), false))
             ORDER BY codes.code), '[]'::jsonb)
    FROM (SELECT c.permission_code AS code FROM iam.function_permission_catalog c
          UNION SELECT unnest(i.backend_codes || i.backend_implied) FROM farm.permission_items i
          UNION SELECT unnest(ARRAY['surface.backend.access', 'surface.screen.access',
                                    'organization:read', 'station:read'])) codes)
  END
$$;
ALTER FUNCTION iam.farm_member_grants(uuid, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.farm_member_grants(uuid, uuid) FROM PUBLIC;

-- ── 成员影子账号的公司范围（按成员关系开 / 结束） ───────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.sync_member_shadow_scope(p_admin uuid, p_organization_id uuid, p_active boolean)
    RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF p_active THEN
    IF NOT EXISTS (
      SELECT 1 FROM iam.user_organization_scopes s
      WHERE s.user_id = p_admin AND s.organization_id = p_organization_id
        AND s.valid_from <= now() AND (s.valid_until IS NULL OR s.valid_until > now())) THEN
      INSERT INTO iam.user_organization_scopes(user_id, organization_id, valid_from)
      VALUES (p_admin, p_organization_id, now()) ON CONFLICT DO NOTHING;
    END IF;
  ELSE
    -- 同 farm.reset_linked_member_access 的结束写法（iam.enforce_assignment_history 只放行这种由本属主做的结束）
    UPDATE iam.user_organization_scopes s SET valid_until = greatest(now(), s.valid_from)
    WHERE s.user_id = p_admin AND s.organization_id = p_organization_id
      AND (s.valid_until IS NULL OR s.valid_until > now())
      AND (s.valid_until IS NULL OR s.valid_until > s.valid_from);
  END IF;
END
$$;
ALTER FUNCTION admin_rpc.sync_member_shadow_scope(uuid, uuid, boolean) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sync_member_shadow_scope(uuid, uuid, boolean) FROM PUBLIC;

CREATE OR REPLACE FUNCTION farm.sync_member_shadow_scope() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  admin_id uuid;
BEGIN
  SELECT b.linked_admin_user_id INTO admin_id FROM farm.business_users b WHERE b.user_id = NEW.user_id;
  IF admin_id IS NOT NULL AND iam.is_member_shadow_account(admin_id) THEN
    PERFORM admin_rpc.sync_member_shadow_scope(admin_id, NEW.organization_id, NEW.status = 'ACTIVE');
  END IF;
  RETURN NULL;
END
$$;
ALTER FUNCTION farm.sync_member_shadow_scope() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.sync_member_shadow_scope() FROM PUBLIC;
DROP TRIGGER IF EXISTS sync_member_shadow_scope ON farm.company_memberships;
CREATE TRIGGER sync_member_shadow_scope
  AFTER INSERT OR UPDATE OF status ON farm.company_memberships
  FOR EACH ROW EXECUTE FUNCTION farm.sync_member_shadow_scope();

-- ── 登录时按需建成员影子账号 ─────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.ensure_member_shadow_account(p_phone text, p_phone_hash text, p_password_hash text)
    RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  person farm.business_users%ROWTYPE;
  admin_id uuid;
  viewer_role uuid;
  membership record;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$'
     OR p_phone_hash IS NULL OR p_phone_hash !~ '^[0-9a-f]{64}$'
     OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 与 011 开通 / 添加公司超级管理员同一把手机号锁：同一手机号串行
  PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || p_phone, 0));

  SELECT * INTO person FROM farm.business_users b WHERE b.phone = p_phone AND b.status = 'ACTIVE' FOR UPDATE;
  IF NOT FOUND OR NOT EXISTS (
    SELECT 1 FROM farm.company_memberships m WHERE m.user_id = person.user_id AND m.status = 'ACTIVE') THEN
    RETURN NULL;
  END IF;

  admin_id := person.linked_admin_user_id;
  IF admin_id IS NOT NULL THEN
    -- 已关联：只给可用的成员影子账号补齐公司范围；旧后台账号、停用账号一律不动
    IF NOT iam.is_member_shadow_account(admin_id) OR NOT EXISTS (
      SELECT 1 FROM iam.admin_users u WHERE u.user_id = admin_id AND u.status IN ('ACTIVE', 'PENDING')) THEN
      RETURN NULL;
    END IF;
  ELSE
    IF EXISTS (SELECT 1 FROM iam.phone_identities i WHERE i.phone_hash = p_phone_hash)
       OR EXISTS (SELECT 1 FROM iam.admin_users u WHERE lower(u.login_name::text) = lower('sms_' || p_phone_hash)) THEN
      RETURN NULL;
    END IF;
    SELECT r.role_id INTO viewer_role FROM iam.roles r WHERE r.role_code = 'VIEWER' AND r.status = 'ACTIVE';
    IF viewer_role IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VIEWER_ROLE_MISSING'; END IF;
    INSERT INTO iam.admin_users(login_name, display_name, password_hash, status)
    VALUES ('sms_' || p_phone_hash, person.display_name, p_password_hash, 'ACTIVE')
    RETURNING user_id INTO admin_id;
    INSERT INTO iam.user_roles(user_id, role_id, valid_from) VALUES (admin_id, viewer_role, now());
    INSERT INTO iam.phone_identities(phone_hash, user_id, password_disabled) VALUES (p_phone_hash, admin_id, false);
    UPDATE farm.business_users b SET linked_admin_user_id = admin_id, version = b.version + 1
    WHERE b.user_id = person.user_id;
    INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
    VALUES (gen_random_uuid(), admin_id::text, 'iam.member_shadow_account.create', admin_id::text,
            'RECORDED', 'MEMBER_SHADOW_ACCOUNT_CREATED');
  END IF;

  FOR membership IN
    SELECT m.organization_id, bool_or(m.status = 'ACTIVE') AS active
    FROM farm.company_memberships m WHERE m.user_id = person.user_id
    GROUP BY m.organization_id ORDER BY m.organization_id
  LOOP
    PERFORM admin_rpc.sync_member_shadow_scope(admin_id, membership.organization_id, membership.active);
  END LOOP;
  RETURN admin_id;
END
$$;
ALTER FUNCTION admin_rpc.ensure_member_shadow_account(text, text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.ensure_member_shadow_account(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.ensure_member_shadow_account(text, text, text) TO huahai_admin_login;

-- ── 改写的已有函数（原文复制，只改上方说明的条件） ──────────────────────────────────────

CREATE OR REPLACE FUNCTION iam.function_override(target uuid, org uuid, code text)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $function$
 SELECT coalesce(iam.farm_member_permission(target,org,code),iam.function_override_pre_device_create_092(target,org,code),
  CASE WHEN NOT EXISTS (SELECT 1 FROM iam.function_permission_sets s
   WHERE s.user_id=target AND s.organization_id=org AND NOT s.inherit_role_permissions) THEN
   CASE code WHEN 'gateway:create' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update')
    WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END
  END,
  (SELECT false FROM iam.function_permission_sets s WHERE s.user_id=target AND s.organization_id=org
   AND NOT s.inherit_role_permissions))
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.get_function_permissions(target uuid, org uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'admin_rpc'
AS $function$
DECLARE actor uuid; capability_action text; data iam.function_permission_sets%ROWTYPE; derived jsonb;
BEGIN
 SELECT actor_id,action INTO actor,capability_action FROM iam.request_capabilities
 WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current() AND action IN ('function.permissions.self','function.permissions.manage') LIMIT 1;
 IF actor IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED'; END IF;
 IF capability_action='function.permissions.self' AND actor<>target THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF actor<>target AND NOT iam.function_actor_can_manage(actor,target,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO data FROM iam.function_permission_sets WHERE user_id=target AND organization_id=org;
 derived:=iam.farm_member_grants(target,org);
 RETURN jsonb_build_object('user_id',target,'organization_id',org,'version',coalesce(data.version,0),'grants',coalesce(derived,data.grants,'[]'::jsonb),'surface_mode',coalesce(data.surface_mode,'BACKEND_AND_SCREEN'),'is_company_permission_owner',iam.company_permission_owner_active(target,org),'inherit_role_permissions',CASE WHEN derived IS NOT NULL THEN false ELSE coalesce(data.inherit_role_permissions,true) END,'role_derived',derived IS NOT NULL,
  'linked_company_member',iam.linked_company_member_exists(target,org),'pond_station_ids',iam.linked_member_station_ids(target,org),'has_active_owner_appointment',EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.user_id=target AND o.organization_id=org AND o.state='ACTIVE'));
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_actor_is_current(actor_value uuid, organization_value uuid, station_value uuid, role_values text[])
 RETURNS boolean
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
  SELECT (nullif(current_setting('farm.bound_calibration_unit',true),'') IS NULL OR (
    farm.pond_admin_unit(nullif(current_setting('farm.bound_calibration_unit',true),'')::uuid,actor_value) IS NOT NULL
    AND iam.function_row_allows(actor_value,organization_value,'sensor.calibrate')
    AND iam.function_row_allows(actor_value,organization_value,'change_request.read')
  )) AND iam.function_action_eligible(actor_value,organization_value,station_value,'sensor:calibrate',role_values)
$function$;

CREATE OR REPLACE FUNCTION farm.ensure_current_admin_actor()
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
DECLARE admin_id uuid:=nullif(current_setting('farm.admin_id',true),'')::uuid;
DECLARE org uuid:=farm.company(); person iam.admin_users%ROWTYPE; actor farm.business_users%ROWTYPE; platform boolean;
BEGIN
 SELECT * INTO person FROM iam.admin_users WHERE user_id=admin_id AND status='ACTIVE';
 IF NOT FOUND THEN RETURN jsonb_build_object('error','SCOPE_FORBIDDEN'); END IF;
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=admin_id AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
 AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) INTO platform;
 IF platform AND iam.mfa_required() AND NOT (person.mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c
 WHERE c.user_id=admin_id AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 IF NOT platform AND NOT (CASE WHEN org IS NULL THEN cardinality(farm.current_admin_permission_company_ids())>0
 ELSE iam.company_permission_owner_active(admin_id,org) END) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-admin-actor:'||admin_id::text,0));
 SELECT * INTO actor FROM farm.business_users WHERE linked_admin_user_id=admin_id;
 IF FOUND THEN
  IF actor.status<>'ACTIVE' THEN RETURN jsonb_build_object('error','IDENTITY_DISABLED'); END IF;
 ELSE
  INSERT INTO farm.business_users(display_name,linked_admin_user_id) VALUES(person.display_name,admin_id) RETURNING * INTO actor;
  INSERT INTO farm.admin_identity_events(organization_id,user_id,admin_user_id,action)
   VALUES(org,actor.user_id,admin_id,'SELF_MANAGEMENT_ACTOR');
 END IF;
 RETURN jsonb_build_object('user_id',actor.user_id,'identity_kind','IAM_SEPARATE');
END $function$;

CREATE OR REPLACE FUNCTION farm.add_current_company_admin_member(target uuid, requested_role text, requested_scope text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
DECLARE org uuid:=farm.company(); actor_id uuid:=farm.actor(); actor_admin uuid; person iam.admin_users%ROWTYPE;
DECLARE target_actor farm.business_users%ROWTYPE; member farm.company_memberships%ROWTYPE; platform boolean;
BEGIN
 SELECT linked_admin_user_id INTO actor_admin FROM farm.business_users WHERE user_id=actor_id AND status='ACTIVE';
 SELECT EXISTS(SELECT 1 FROM iam.admin_users u JOIN iam.user_roles ur USING(user_id) JOIN iam.roles r USING(role_id)
 WHERE u.user_id=actor_admin AND u.status='ACTIVE' AND (NOT iam.mfa_required() OR (u.mfa_status='ENROLLED'
 AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=u.user_id AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)))
 AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=now()
 AND (ur.valid_until IS NULL OR ur.valid_until>now())) INTO platform;
 IF org IS NULL OR (NOT platform AND NOT iam.company_permission_owner_active(actor_admin,org)) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 IF requested_role NOT IN ('FARMER','MANAGER','COMPANY_ADMIN','PHOTO_MANAGER') OR requested_scope NOT IN ('SCOPED','ALL_COMPANY') THEN
  RETURN jsonb_build_object('error','VALIDATION_FAILED');
 END IF;
 SELECT * INTO person FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE'
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=org
 AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()));
 IF NOT FOUND THEN RETURN jsonb_build_object('error','IAM_MEMBER_NOT_ELIGIBLE'); END IF;
 IF NOT platform AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=target AND r.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR') AND r.status='ACTIVE'
 AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-admin-actor:'||target::text,0));
 SELECT * INTO target_actor FROM farm.business_users WHERE linked_admin_user_id=target;
 IF FOUND THEN
  IF target_actor.status<>'ACTIVE' THEN RETURN jsonb_build_object('error','IDENTITY_DISABLED'); END IF;
  SELECT * INTO member FROM farm.company_memberships WHERE organization_id=org AND user_id=target_actor.user_id;
  IF FOUND THEN RETURN jsonb_build_object('error','MEMBER_ALREADY_EXISTS','membership_id',member.membership_id); END IF;
 ELSE
  INSERT INTO farm.business_users(display_name,linked_admin_user_id) VALUES(person.display_name,target) RETURNING * INTO target_actor;
 END IF;
 INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
  VALUES(org,target_actor.user_id,requested_role,requested_scope) RETURNING * INTO member;
 INSERT INTO farm.admin_identity_events(organization_id,user_id,admin_user_id,initiated_by,action,details)
  VALUES(org,target_actor.user_id,target,actor_id,'MEMBER_FROM_ADMIN',jsonb_build_object('membership_id',member.membership_id,'role_code',requested_role,'scope_mode',requested_scope));
 RETURN to_jsonb(member)||jsonb_build_object('identity_kind','IAM_SEPARATE','admin_user_id',target,'display_name',person.display_name);
END $function$;

CREATE OR REPLACE FUNCTION farm.pond_map_iam_context(actor_ref uuid, admin_ref uuid, org uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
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
 IF iam.mfa_required() AND ((roles && ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR']) OR EXISTS(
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
 RETURN jsonb_build_object('admin_user_id',admin_ref,'iam_stations',CASE
   WHEN highest THEN 'null'::jsonb WHEN iam.linked_member_station_ids(admin_ref,org) IS NOT NULL
   THEN to_jsonb(iam.linked_member_station_ids(admin_ref,org))
   WHEN restricted THEN to_jsonb(station_ids) ELSE 'null'::jsonb END,
  'platform_super_admin','PLATFORM_SUPER_ADMIN'=ANY(roles),'company_write_allowed',company_write,
  'company_permission_owner',iam.company_permission_owner_active(admin_ref,org));
END $function$;

CREATE OR REPLACE FUNCTION iam.admin_can_self_approve(actor uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $function$
  SELECT EXISTS (
    SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    WHERE users.user_id=actor AND lower(users.login_name)='admin'
      AND users.status='ACTIVE' AND (NOT iam.mfa_required() OR (users.mfa_status='ENROLLED'
      AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)))
      AND role.role_code='PLATFORM_SUPER_ADMIN'
      AND role.status='ACTIVE' AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now())
  )
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.apply_phase5_metric_request(identifier text, expected_version bigint, actor_value uuid, supplied_payload_hash character, supplied_object_hash character, supplied_scope_hash character, occurred_at timestamp with time zone, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE current_definition iot.metric_definitions%ROWTYPE; DECLARE current_version iot.metric_definition_versions%ROWTYPE;
DECLARE version_id_value UUID:=gen_random_uuid(); DECLARE approving_reviewer UUID; DECLARE approving_at TIMESTAMPTZ;
DECLARE result_hash_value CHAR(64); DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB;
DECLARE applied_version iot.metric_definition_versions%ROWTYPE;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.applied_at IS NOT NULL
    OR EXISTS(SELECT 1 FROM iam.change_request_applications WHERE request_id=request_value.request_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_APPLY_FORBIDDEN'; END IF;
  IF actor<>request_value.intended_applier_id OR NOT EXISTS (
    SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND (NOT iam.mfa_required() OR (users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)))
      AND role.role_code='PLATFORM_SUPER_ADMIN' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_GLOBAL_APPLY_FORBIDDEN'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_APPLICATION_BINDING_MISMATCH'; END IF;
  SELECT review.reviewer_id,review.reviewed_at INTO approving_reviewer,approving_at
    FROM iam.change_request_reviews AS review WHERE review.request_id=request_value.request_id
      AND review.decision='APPROVE' ORDER BY review.sequence_no LIMIT 1;
  IF approving_reviewer IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=approving_reviewer AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=request_value.created_by AND users.status='ACTIVE'
      AND (NOT iam.mfa_required() OR (users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)))
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(request_value.created_by) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=approving_reviewer AND users.status='ACTIVE'
      AND (NOT iam.mfa_required() OR (users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)))
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(approving_reviewer) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
  SELECT definition.* INTO current_definition FROM iot.metric_definitions AS definition
    WHERE definition.code=candidate.code FOR UPDATE;
  IF current_definition.code IS NOT NULL THEN
    SELECT * INTO current_version FROM iot.metric_definition_versions
      WHERE version_id=current_definition.current_version_id FOR UPDATE;
  END IF;
  IF (candidate.action='ADD' AND current_definition.code IS NOT NULL)
    OR (candidate.action<>'ADD' AND (current_definition.code IS NULL
      OR current_version.version_no<>coalesce(request_value.base_version,0)
      OR encode(public.digest(admin_rpc.phase5_metric_version_json(current_version)::text,'sha256'),'hex')<>request_value.evidence_hash))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_BASE_VERSION_CHANGED'; END IF;
  IF admin_rpc.phase5_direction_for(candidate.code)<>candidate.direction_domain
    OR (mod(candidate.code,100) BETWEEN 90 AND 99 AND candidate.registry_status NOT IN ('TEST_ONLY','DEPRECATED'))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DIRECTION_DOMAIN_MISMATCH'; END IF;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  IF current_version.version_id IS NOT NULL THEN
    UPDATE iot.metric_definition_versions SET status='SUPERSEDED'
      WHERE version_id=current_version.version_id;
  END IF;
  INSERT INTO iot.metric_definition_versions(version_id,code,version_no,direction_domain,name,unit,
    value_type,recommended_interval_seconds,display_interval_seconds,valid_min,valid_max,
    allowed_station_types,registry_status,protocol_version,metadata,source_document_ref,
    compatibility_plan,snapshot_hash,status,change_request_id,created_by,approved_by,
    approved_at,effective_at,created_at)
  VALUES(version_id_value,candidate.code,candidate.proposed_version_no,candidate.direction_domain,
    candidate.name,candidate.unit,candidate.value_type,candidate.recommended_interval_seconds,
    candidate.display_interval_seconds,candidate.valid_min,candidate.valid_max,
    candidate.allowed_station_types,candidate.registry_status,candidate.protocol_version,
    candidate.metadata,candidate.source_document_ref,candidate.compatibility_plan,
    candidate.snapshot_hash,'EFFECTIVE',request_value.request_id,candidate.created_by,
    approving_reviewer,approving_at,occurred_at,candidate.created_at)
  RETURNING * INTO applied_version;
  IF current_definition.code IS NULL THEN
    INSERT INTO iot.metric_definitions(code,name,unit,value_type,recommended_interval_seconds,
      display_interval_seconds,valid_min,valid_max,allowed_station_types,registry_status,
      protocol_version,metadata,current_version_id,version)
    VALUES(candidate.code,candidate.name,candidate.unit,candidate.value_type,
      candidate.recommended_interval_seconds,candidate.display_interval_seconds,candidate.valid_min,
      candidate.valid_max,candidate.allowed_station_types,candidate.registry_status,
      candidate.protocol_version,candidate.metadata,version_id_value,1);
  ELSE
    UPDATE iot.metric_definitions SET name=candidate.name,unit=candidate.unit,
      value_type=candidate.value_type,recommended_interval_seconds=candidate.recommended_interval_seconds,
      display_interval_seconds=candidate.display_interval_seconds,valid_min=candidate.valid_min,
      valid_max=candidate.valid_max,allowed_station_types=candidate.allowed_station_types,
      registry_status=candidate.registry_status,protocol_version=candidate.protocol_version,
      metadata=candidate.metadata,current_version_id=version_id_value
      WHERE code=candidate.code;
  END IF;
  result_hash_value:=encode(public.digest(jsonb_build_object('request_id',request_value.request_id,
    'metric_snapshot_hash',candidate.snapshot_hash,'registry_only',true,
    'schema_statements_executed',0)::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash_value,apply_result_ref=candidate.code::text
    WHERE request_id=request_value.request_id;
  PERFORM iam.consume_applied_change_request(request_value.request_id,request_value.action,
    request_value.object_type,request_value.object_id,NULL,NULL,request_value.base_version,
    request_value.payload_hash,request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  result:=jsonb_build_object('request',admin_rpc.phase5_metric_request_json(request_value.request_id),
    'metric_version',admin_rpc.phase5_metric_version_json(applied_version),
    'registry_only',true,'schema_statements_executed',0);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.review_phase5_metric_request(identifier text, expected_version bigint, decision_value text, reviewer_value uuid, supplied_payload_hash character, supplied_object_hash character, supplied_scope_hash character, base_version_value integer, occurred_at timestamp with time zone, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB; DECLARE db_decision TEXT;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_ALREADY_CONSUMED'; END IF;
  IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_REVIEW_FORBIDDEN'; END IF;
  IF actor=request_value.intended_applier_id AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND (NOT iam.mfa_required() OR (users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)))
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change') AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DECISION_INVALID'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash OR base_version_value<>coalesce(request_value.base_version,0)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_BINDING_MISMATCH'; END IF;
  db_decision:=CASE decision_value WHEN 'APPROVED' THEN 'APPROVE' ELSE 'REJECT' END;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(request_value.request_id,actor,1,db_decision,request_value.action,request_value.object_type,
    request_value.object_id,NULL,NULL,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,request_value.plan_hash,
    request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=decision_value WHERE request_id=request_value.request_id;
  result:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$function$;

COMMIT;
