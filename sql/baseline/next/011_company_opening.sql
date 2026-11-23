-- 一步开通公司与公司超级管理员（2026-11-23，用户系统简化第一期，设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md §5.6 §6.1 §6.2）：
--   admin_rpc.open_company             平台超管一步开通：公司（直接启用）+ 公司目录设置 + 公司超级管理员
--   admin_rpc.add_company_super_admin  平台超管 / 本公司在任公司超管再加一位
--   admin_rpc.list_company_super_admins 平台超管 / 本公司在任公司超管查看名单
--   admin_rpc.provision_company_super_admin（内部，不授给任何运行角色）
--     人以 farm.business_users（按手机号）为准；影子后台账号 iam.admin_users（登录名 sms_<手机号摘要>，VIEWER）
--     通过 linked_admin_user_id 关联，并登记为 iam 侧公司负责人（iam.company_permission_owners）。
--   admin_rpc.set_own_password_without_old 短信账号（登录名恰为 sms_<64 位小写十六进制>）本人设置登录密码，不要旧密码；
--     本人由本事务 iam.authorize_request('function.permissions.self') 的 capability 确定，
--     改密后保留本次登录（跟上账号新版本），让此人其他会话与令牌全部失效，并记安全审计。
--   admin_rpc.find_user_by_phone_hash  手机号 + 密码登录：按手机号摘要查 iam.phone_identities 找到短信账号
--     （换过手机号后用新号登录，旧号不再对应），只授 huahai_admin_login。
--   admin_rpc.assert_super_admin_change_allowed（+ 小程序运行角色入口 farm.assert_super_admin_change_allowed）：
--     公司超级管理员变更前的统一检查，成员表触发器与停用成员（member_lifecycle.patch，先于清理权限）都先调它：
--     不能改自己 → CANNOT_CHANGE_SELF；没有其他在任超管 → LAST_SUPER_ADMIN（平台超管操作也不例外）。
--   farm.guard_super_admin_membership（成员表 BEFORE UPDATE 触发器，WHEN 只在 role_code / status 变化时触发；
--     函数内只在“状态改为非 ACTIVE（停用 / 离开）”或“原职责是 COMPANY_ADMIN 且改成别的职责”时才处理，
--     旧负责人成员职责不是 COMPANY_ADMIN 时调整为其他职责不动负责人身份）
--     + admin_rpc.guard_super_admin_membership_change（触发器的 iam 侧实现，只授给触发器属主 huahai_owner）：
--     先过上面的统一检查，再撤销 iam 负责人行并记事件。
--   farm.reset_linked_member_access（已有函数，CREATE OR REPLACE）：“最后一位负责人”判定与统一检查同一口径
--     （iam 侧在任 + 微信侧在任，平台超管操作也不跳过）；回退脚本原样恢复原函数体。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC。
-- 下方补充授权只授给定义者属主 huahai_admin_rpc_owner（NOLOGIN，仅经本迁移及已有 SECURITY DEFINER 函数使用），
-- 均为该角色原先没有的最小列级 / 表级权限；不授 BYPASSRLS，行级策略照旧生效（farm 侧写入在函数内临时设置
-- farm.organization_id 满足 membership_boundary / directory_boundary，写完恢复原值）。
-- 只加不删、可重复执行；不改任何已有账号与数据。
-- 回退：sql/baseline/next/rollback/011_company_opening_down.sql（删触发器与函数、收回补充授权，不删已开通的数据）
BEGIN;

-- ── 补充授权（huahai_admin_rpc_owner 原先没有的部分） ─────────────────────────────
GRANT SELECT, INSERT, UPDATE ON TABLE iam.idempotency_requests TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.begin_idempotent_write(uuid, text, character, character) TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.finish_idempotent_write(uuid, text, character, jsonb) TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.write_success_audit(uuid, jsonb, text, text, jsonb, jsonb) TO huahai_admin_rpc_owner;
GRANT INSERT (name, credit_subject_ref, status, source_type, data_truth, truth_label, field_telemetry_verified),
      UPDATE (status) ON TABLE iot.organizations TO huahai_admin_rpc_owner;
GRANT INSERT (organization_id, public_join_enabled) ON TABLE farm.company_directory_settings TO huahai_admin_rpc_owner;
GRANT INSERT (login_name, display_name, password_hash, status) ON TABLE iam.admin_users TO huahai_admin_rpc_owner;
GRANT INSERT (user_id, role_id, valid_from, granted_by) ON TABLE iam.user_roles TO huahai_admin_rpc_owner;
GRANT UPDATE (linked_admin_user_id) ON TABLE farm.business_users TO huahai_admin_rpc_owner;
GRANT UPDATE (role_code, scope_mode, status, revoked_at) ON TABLE farm.company_memberships TO huahai_admin_rpc_owner;

-- ── 内部：开通 / 添加一位公司超级管理员（一个事务内完成，不授权给运行角色） ─────────────
CREATE OR REPLACE FUNCTION admin_rpc.provision_company_super_admin(
    p_organization_id uuid, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text,
    p_actor uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  person farm.business_users%ROWTYPE;
  membership farm.company_memberships%ROWTYPE;
  old_owner iam.company_permission_owners%ROWTYPE;
  new_owner iam.company_permission_owners%ROWTYPE;
  reused boolean := false;
  newly_linked boolean := false;
  admin_id uuid;
  viewer_role uuid;
  owner_org uuid;
  owner_orgs uuid[] := ARRAY[]::uuid[];
  reason text;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  IF p_organization_id IS NULL OR p_actor IS NULL
     OR p_display_name IS NULL OR btrim(p_display_name) = ''
     OR p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$'
     OR p_phone_hash IS NULL OR p_phone_hash !~ '^[0-9a-f]{64}$'
     OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 同一手机号串行；同一公司负责人变更与 set_company_permission_owner / 成员触发器共用同一把锁
  PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || p_phone, 0));
  PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:' || p_organization_id::text, 0));

  -- 1. 人：按手机号找；停用的人第一期不处理（第四期再做恢复 / 另一个人）
  SELECT * INTO person FROM farm.business_users b WHERE b.phone = p_phone FOR UPDATE;
  IF FOUND THEN
    IF person.status = 'DISABLED' THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_DISABLED'; END IF;
    reused := true;
  ELSE
    INSERT INTO farm.business_users(display_name, phone) VALUES (btrim(p_display_name), p_phone)
    RETURNING * INTO person;
  END IF;

  -- 2. 影子后台账号：已关联的复用；否则按手机号摘要复用已有短信账号；都没有就新建。
  --    复用的账号必须可用（ACTIVE / PENDING）；已停用 / 锁定的账号不复用 → ADMIN_ACCOUNT_UNAVAILABLE
  admin_id := person.linked_admin_user_id;
  IF admin_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM iam.admin_users u WHERE u.user_id = admin_id AND u.status IN ('ACTIVE', 'PENDING')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADMIN_ACCOUNT_UNAVAILABLE';
  END IF;
  IF admin_id IS NULL THEN
    newly_linked := true;
    SELECT i.user_id INTO admin_id FROM iam.phone_identities i WHERE i.phone_hash = p_phone_hash;
    IF admin_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM farm.business_users b WHERE b.linked_admin_user_id = admin_id) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_IDENTITY_CONFLICT';
    END IF;
    IF admin_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM iam.admin_users u WHERE u.user_id = admin_id AND u.status IN ('ACTIVE', 'PENDING')) THEN
      RAISE EXCEPTION 'HUAI_REASON:ADMIN_ACCOUNT_UNAVAILABLE';
    END IF;
    IF admin_id IS NULL THEN
      IF EXISTS (SELECT 1 FROM iam.admin_users u WHERE lower(u.login_name::text) = lower('sms_' || p_phone_hash)) THEN
        RAISE EXCEPTION 'HUAI_REASON:PHONE_IDENTITY_CONFLICT';
      END IF;
      SELECT r.role_id INTO viewer_role FROM iam.roles r WHERE r.role_code = 'VIEWER' AND r.status = 'ACTIVE';
      IF viewer_role IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VIEWER_ROLE_MISSING'; END IF;
      INSERT INTO iam.admin_users(login_name, display_name, password_hash, status)
      VALUES ('sms_' || p_phone_hash, person.display_name, p_password_hash, 'ACTIVE')
      RETURNING user_id INTO admin_id;
      INSERT INTO iam.user_roles(user_id, role_id, valid_from, granted_by)
      VALUES (admin_id, viewer_role, now(), p_actor);
      INSERT INTO iam.phone_identities(phone_hash, user_id, password_disabled)
      VALUES (p_phone_hash, admin_id, false);
    END IF;
    UPDATE farm.business_users b SET linked_admin_user_id = admin_id, version = b.version + 1
    WHERE b.user_id = person.user_id;
    -- 3. 关联前是别家公司的微信侧负责人：补 iam 侧负责人，关联后那些公司的负责人身份不丢
    owner_orgs := ARRAY(
      SELECT p.organization_id FROM farm.company_permission_owners p
      WHERE p.user_id = person.user_id AND p.state = 'ACTIVE' AND p.organization_id <> p_organization_id
      ORDER BY p.organization_id);
  END IF;

  -- 4. 本公司（放最后）：公司范围、成员关系（COMPANY_ADMIN / ALL_COMPANY / ACTIVE）、iam 侧负责人
  owner_orgs := owner_orgs || p_organization_id;
  FOREACH owner_org IN ARRAY owner_orgs LOOP
    IF NOT EXISTS (
      SELECT 1 FROM iam.user_organization_scopes s
      WHERE s.user_id = admin_id AND s.organization_id = owner_org
        AND s.valid_from <= now() AND (s.valid_until IS NULL OR s.valid_until > now())) THEN
      INSERT INTO iam.user_organization_scopes(user_id, organization_id, valid_from, granted_by)
      VALUES (admin_id, owner_org, now(), nullif(p_actor, admin_id));
    END IF;

    IF owner_org = p_organization_id THEN
      reason := '开通 / 添加公司超级管理员';
      PERFORM set_config('farm.organization_id', p_organization_id::text, true);
      SELECT * INTO membership FROM farm.company_memberships m
      WHERE m.organization_id = p_organization_id AND m.user_id = person.user_id FOR UPDATE;
      IF NOT FOUND THEN
        INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
        VALUES (p_organization_id, person.user_id, 'COMPANY_ADMIN', 'ALL_COMPANY', 'ACTIVE');
      ELSIF (membership.role_code, membership.scope_mode, membership.status)
            IS DISTINCT FROM ('COMPANY_ADMIN', 'ALL_COMPANY', 'ACTIVE') THEN
        UPDATE farm.company_memberships m
        SET role_code = 'COMPANY_ADMIN', scope_mode = 'ALL_COMPANY', status = 'ACTIVE',
            revoked_at = NULL, version = m.version + 1
        WHERE m.membership_id = membership.membership_id;
      END IF;
      PERFORM set_config('farm.organization_id', coalesce(previous_company, ''), true);
    ELSE
      reason := '关联后台账号，保留微信侧负责人身份';
    END IF;

    SELECT * INTO old_owner FROM iam.company_permission_owners o
    WHERE o.organization_id = owner_org AND o.user_id = admin_id FOR UPDATE;
    IF NOT FOUND THEN
      INSERT INTO iam.company_permission_owners(organization_id, user_id, version, state, appointed_by)
      VALUES (owner_org, admin_id, 1, 'ACTIVE', p_actor)
      RETURNING * INTO new_owner;
    ELSIF old_owner.state <> 'ACTIVE' THEN
      UPDATE iam.company_permission_owners o
      SET state = 'ACTIVE', version = o.version + 1, appointed_by = p_actor, appointed_at = now(), updated_at = now()
      WHERE o.organization_id = owner_org AND o.user_id = admin_id
      RETURNING * INTO new_owner;
    ELSE
      CONTINUE;  -- 已是在任负责人：不重复记事件
    END IF;
    INSERT INTO iam.company_permission_owner_events(
      organization_id, user_id, actor_id, version, command_id, request_hash, reason, before_value, after_value)
    VALUES (owner_org, admin_id, p_actor, new_owner.version, gen_random_uuid(),
      encode(public.digest(jsonb_build_object('organization_id', owner_org, 'user_id', admin_id,
        'state', 'ACTIVE', 'version', new_owner.version, 'reason', reason)::text, 'sha256'), 'hex'),
      reason, CASE WHEN old_owner.user_id IS NULL THEN NULL ELSE to_jsonb(old_owner) END, to_jsonb(new_owner));
  END LOOP;

  RETURN jsonb_build_object(
    'user_id', person.user_id,
    'display_name', person.display_name,
    'phone_masked', left(person.phone, 6) || '****' || right(person.phone, 4),
    'reused', reused);
END
$$;
ALTER FUNCTION admin_rpc.provision_company_super_admin(uuid, text, text, text, text, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.provision_company_super_admin(uuid, text, text, text, text, uuid) FROM PUBLIC;

-- ── 平台超管一步开通公司 ─────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.open_company(
    p_name text, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text,
    p_command_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  payload_hash character(64);
  cached jsonb;
  item iot.organizations%ROWTYPE;
  super_admin jsonb;
  result jsonb;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  actor := iam.require_capability('organization.create');
  IF NOT EXISTS (
    SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
    WHERE ur.user_id = actor AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now())) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;
  IF p_command_id IS NULL OR p_name IS NULL OR btrim(p_name) = '' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 幂等：同一操作编号重放返回第一次结果；参数不同报 IDEMPOTENCY_KEY_REUSED。
  -- 口令摘要不参与比对（argon2 每次加盐不同，重试时上游会重新计算）。
  key_hash := encode(public.digest('organization.open:' || p_command_id::text, 'sha256'), 'hex');
  payload_hash := encode(public.digest(jsonb_build_object('name', btrim(p_name),
    'display_name', btrim(coalesce(p_display_name, '')), 'phone', p_phone, 'phone_hash', p_phone_hash)::text,
    'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, 'organization.open', key_hash, payload_hash);
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 组织状态触发器要求新建为 INACTIVE；同一事务内按合法迁移 INACTIVE → ACTIVE 直接启用
  INSERT INTO iot.organizations(name, credit_subject_ref, status, source_type, data_truth,
    truth_label, field_telemetry_verified)
  VALUES (btrim(p_name), NULL, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false)
  RETURNING * INTO item;
  UPDATE iot.organizations o SET status = 'ACTIVE' WHERE o.organization_id = item.organization_id
  RETURNING * INTO item;

  PERFORM set_config('farm.organization_id', item.organization_id::text, true);
  INSERT INTO farm.company_directory_settings(organization_id, public_join_enabled)
  VALUES (item.organization_id, true);
  PERFORM set_config('farm.organization_id', coalesce(previous_company, ''), true);

  super_admin := admin_rpc.provision_company_super_admin(item.organization_id, p_display_name, p_phone,
    p_phone_hash, p_password_hash, actor);
  result := jsonb_build_object('organization_id', item.organization_id, 'name', item.name,
    'status', item.status, 'version', item.version, 'super_admin', super_admin);
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_build_object('route_key', 'organization.open', 'idempotency_key_hash', key_hash,
      'audit_event', jsonb_build_object('trace_id', p_command_id, 'organization_id', item.organization_id,
        'occurred_at', now())),
    'organization', item.organization_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'organization.open', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid) TO huahai_admin_login;

-- ── 给已有公司再加一位公司超级管理员（平台超管 / 本公司在任公司超管） ─────────────────
CREATE OR REPLACE FUNCTION admin_rpc.add_company_super_admin(
    p_organization_id uuid, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text,
    p_command_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  payload_hash character(64);
  cached jsonb;
  result jsonb;
BEGIN
  actor := iam.require_capability('function.permissions.manage');
  IF p_organization_id IS NULL OR NOT (
    EXISTS (
      SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
      WHERE ur.user_id = actor AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
        AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
    OR iam.company_permission_owner_active(actor, p_organization_id)) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.organizations o WHERE o.organization_id = p_organization_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF p_command_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := encode(public.digest('company.super_admin.add:' || p_command_id::text, 'sha256'), 'hex');
  payload_hash := encode(public.digest(jsonb_build_object('organization_id', p_organization_id,
    'display_name', btrim(coalesce(p_display_name, '')), 'phone', p_phone, 'phone_hash', p_phone_hash)::text,
    'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, 'company.super_admin.add', key_hash, payload_hash);
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  result := admin_rpc.provision_company_super_admin(p_organization_id, p_display_name, p_phone,
    p_phone_hash, p_password_hash, actor);
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_build_object('route_key', 'company.super_admin.add', 'idempotency_key_hash', key_hash,
      'audit_event', jsonb_build_object('trace_id', p_command_id, 'organization_id', p_organization_id,
        'occurred_at', now())),
    'company_super_admin', result ->> 'user_id', NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'company.super_admin.add', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.add_company_super_admin(uuid, text, text, text, text, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.add_company_super_admin(uuid, text, text, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.add_company_super_admin(uuid, text, text, text, text, uuid) TO huahai_admin_login;

-- ── 公司超级管理员名单（user_id 为 farm.business_users.user_id） ───────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.list_company_super_admins(p_organization_id uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
BEGIN
  actor := iam.require_capability('function.permissions.manage');
  IF p_organization_id IS NULL OR NOT (
    EXISTS (
      SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
      WHERE ur.user_id = actor AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
        AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
    OR iam.company_permission_owner_active(actor, p_organization_id)) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;
  -- 关联了后台账号的人看 iam 侧负责人行；未关联的人看微信侧负责人行。status 为本公司成员状态。
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(jsonb_build_object(
      'user_id', b.user_id,
      'display_name', b.display_name,
      'phone_masked', CASE WHEN b.phone IS NULL THEN NULL
        ELSE left(b.phone, 6) || '****' || right(b.phone, 4) END,
      'wechat_bound', EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = b.user_id),
      'status', m.status) ORDER BY m.joined_at, b.user_id)
    FROM farm.business_users b
    JOIN farm.company_memberships m ON m.user_id = b.user_id AND m.organization_id = p_organization_id
    WHERE (b.linked_admin_user_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM iam.company_permission_owners o
        WHERE o.organization_id = p_organization_id AND o.user_id = b.linked_admin_user_id AND o.state = 'ACTIVE'))
      OR (b.linked_admin_user_id IS NULL AND EXISTS (
        SELECT 1 FROM farm.company_permission_owners p
        WHERE p.organization_id = p_organization_id AND p.user_id = b.user_id AND p.state = 'ACTIVE'))
  ), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.list_company_super_admins(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.list_company_super_admins(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.list_company_super_admins(uuid) TO huahai_admin_login;

-- ── 公司超级管理员变更前的统一检查（成员表触发器、停用成员都先调这里；先于任何撤销 / 清理） ─────────
-- p_target_user_id 为 farm.business_users.user_id。被改的人当前是本公司超级管理员
-- （已关联后台账号：iam 侧负责人行 ACTIVE；未关联：微信侧负责人行 ACTIVE）时：
--   改的是自己 → CANNOT_CHANGE_SELF：小程序操作者 farm.actor()、后台代办时的 farm.admin_id、
--     或本事务后台 capability 的操作者就是此人；
--   不是改成 COMPANY_ADMIN + ACTIVE，且没有其他在任公司超级管理员 → LAST_SUPER_ADMIN。
--     其他在任 = iam 侧在任（iam.company_permission_owner_active，含旧后台账号）
--             或 微信侧在任（farm.business_user_is_company_permission_owner）；平台超管操作也不跳过。
CREATE OR REPLACE FUNCTION admin_rpc.assert_super_admin_change_allowed(
    p_organization_id uuid, p_target_user_id uuid, p_new_role text, p_new_status text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  target farm.business_users%ROWTYPE;
BEGIN
  IF p_organization_id IS NULL OR p_target_user_id IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 与 set_company_permission_owner / 开通 / 成员触发器共用同一把公司负责人锁
  PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:' || p_organization_id::text, 0));
  SELECT * INTO target FROM farm.business_users b WHERE b.user_id = p_target_user_id;
  IF NOT FOUND THEN RETURN; END IF;
  IF NOT (
      (target.linked_admin_user_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM iam.company_permission_owners o
        WHERE o.organization_id = p_organization_id AND o.user_id = target.linked_admin_user_id
          AND o.state = 'ACTIVE'))
      OR (target.linked_admin_user_id IS NULL AND EXISTS (
        SELECT 1 FROM farm.company_permission_owners p
        WHERE p.organization_id = p_organization_id AND p.user_id = target.user_id AND p.state = 'ACTIVE'))) THEN
    RETURN;  -- 不是本公司超级管理员：不在此管
  END IF;

  IF farm.actor() = target.user_id
     OR (target.linked_admin_user_id IS NOT NULL AND (
       nullif(current_setting('farm.admin_id', true), '') = target.linked_admin_user_id::text
       OR EXISTS (
         SELECT 1 FROM iam.request_capabilities c
         WHERE c.backend_pid = pg_backend_pid() AND c.transaction_id = txid_current()
           AND c.actor_id = target.linked_admin_user_id))) THEN
    RAISE EXCEPTION 'HUAI_REASON:CANNOT_CHANGE_SELF';
  END IF;
  IF p_new_role = 'COMPANY_ADMIN' AND p_new_status = 'ACTIVE' THEN RETURN; END IF;

  IF NOT EXISTS (
      SELECT 1 FROM iam.company_permission_owners o
      WHERE o.organization_id = p_organization_id AND o.state = 'ACTIVE'
        AND o.user_id IS DISTINCT FROM target.linked_admin_user_id
        AND iam.company_permission_owner_active(o.user_id, p_organization_id))
     AND NOT EXISTS (
      SELECT 1 FROM farm.company_permission_owners p
      WHERE p.organization_id = p_organization_id AND p.user_id <> target.user_id AND p.state = 'ACTIVE'
        AND farm.business_user_is_company_permission_owner(p.user_id, p_organization_id)) THEN
    RAISE EXCEPTION 'HUAI_REASON:LAST_SUPER_ADMIN';
  END IF;
END
$$;
ALTER FUNCTION admin_rpc.assert_super_admin_change_allowed(uuid, uuid, text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.assert_super_admin_change_allowed(uuid, uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.assert_super_admin_change_allowed(uuid, uuid, text, text) TO huahai_owner;

-- 小程序运行角色入口（停用成员前先检查）：只能检查当前公司上下文
CREATE OR REPLACE FUNCTION farm.assert_super_admin_change_allowed(
    p_organization_id uuid, p_target_user_id uuid, p_new_role text, p_new_status text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF p_organization_id IS NULL OR p_organization_id IS DISTINCT FROM farm.company() THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
  END IF;
  PERFORM admin_rpc.assert_super_admin_change_allowed(p_organization_id, p_target_user_id, p_new_role,
    p_new_status);
END
$$;
ALTER FUNCTION farm.assert_super_admin_change_allowed(uuid, uuid, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.assert_super_admin_change_allowed(uuid, uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.assert_super_admin_change_allowed(uuid, uuid, text, text) TO huahai_farm_runtime;

-- ── 成员职责 / 状态变化时守住公司超级管理员（iam 侧实现，只授给触发器属主） ─────────────
CREATE OR REPLACE FUNCTION admin_rpc.guard_super_admin_membership_change(
    p_organization_id uuid, p_member uuid, p_new_role text, p_new_status text, p_farm_actor uuid)
    RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  admin_id uuid;
  owner_row iam.company_permission_owners%ROWTYPE;
  revoked iam.company_permission_owners%ROWTYPE;
  event_actor uuid;
  reason text := '成员职责或状态变更，不再是公司超级管理员';
BEGIN
  SELECT b.linked_admin_user_id INTO admin_id FROM farm.business_users b WHERE b.user_id = p_member;
  IF admin_id IS NULL THEN RETURN; END IF;  -- 未关联后台账号的人不在此管
  PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:' || p_organization_id::text, 0));
  SELECT * INTO owner_row FROM iam.company_permission_owners o
  WHERE o.organization_id = p_organization_id AND o.user_id = admin_id FOR UPDATE;
  IF NOT FOUND OR owner_row.state <> 'ACTIVE' THEN RETURN; END IF;

  -- 不能改自己 / 不能撤掉最后一位：与停用成员前的检查同一个函数
  PERFORM admin_rpc.assert_super_admin_change_allowed(p_organization_id, p_member, p_new_role, p_new_status);
  IF p_new_role = 'COMPANY_ADMIN' AND p_new_status = 'ACTIVE' THEN RETURN; END IF;

  UPDATE iam.company_permission_owners o SET state = 'REVOKED', version = o.version + 1, updated_at = now()
  WHERE o.organization_id = p_organization_id AND o.user_id = admin_id
  RETURNING * INTO revoked;
  -- 事件操作者：本事务后台操作者 → 小程序操作者关联的后台账号 → 被撤销者本人（无法识别操作者时）
  event_actor := coalesce(
    (SELECT c.actor_id FROM iam.request_capabilities c
     WHERE c.backend_pid = pg_backend_pid() AND c.transaction_id = txid_current()
     ORDER BY c.granted_at LIMIT 1),
    (SELECT b.linked_admin_user_id FROM farm.business_users b WHERE b.user_id = p_farm_actor),
    admin_id);
  INSERT INTO iam.company_permission_owner_events(
    organization_id, user_id, actor_id, version, command_id, request_hash, reason, before_value, after_value)
  VALUES (p_organization_id, admin_id, event_actor, revoked.version, gen_random_uuid(),
    encode(public.digest(jsonb_build_object('organization_id', p_organization_id, 'user_id', admin_id,
      'state', 'REVOKED', 'version', revoked.version, 'role_code', p_new_role, 'status', p_new_status)::text,
      'sha256'), 'hex'),
    reason, to_jsonb(owner_row),
    to_jsonb(revoked) || jsonb_build_object('source', 'membership_change', 'farm_actor_id', p_farm_actor,
      'role_code', p_new_role, 'member_status', p_new_status));
END
$$;
ALTER FUNCTION admin_rpc.guard_super_admin_membership_change(uuid, uuid, text, text, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.guard_super_admin_membership_change(uuid, uuid, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.guard_super_admin_membership_change(uuid, uuid, text, text, uuid) TO huahai_owner;

CREATE OR REPLACE FUNCTION farm.guard_super_admin_membership() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  -- 只改 user_id（人员合并时移动成员关系）不经过这里：触发器 WHEN 只在 role_code / status 变化时触发。
  -- 停用 / 离开（状态改为非 ACTIVE）一律经过守卫；职责变化只在原职责是 COMPANY_ADMIN 时才算
  -- 撤销公司超级管理员（旧负责人成员职责是 MANAGER / FARMER 时改成别的职责，不动其负责人身份）。
  IF (NEW.status IS DISTINCT FROM OLD.status AND NEW.status <> 'ACTIVE')
     OR (OLD.role_code = 'COMPANY_ADMIN' AND NEW.role_code IS DISTINCT FROM 'COMPANY_ADMIN') THEN
    PERFORM admin_rpc.guard_super_admin_membership_change(NEW.organization_id, NEW.user_id, NEW.role_code,
      NEW.status, farm.actor());
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.guard_super_admin_membership() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.guard_super_admin_membership() FROM PUBLIC;

CREATE OR REPLACE TRIGGER guard_super_admin_membership
  BEFORE UPDATE ON farm.company_memberships
  FOR EACH ROW
  WHEN (OLD.role_code IS DISTINCT FROM NEW.role_code OR OLD.status IS DISTINCT FROM NEW.status)
  EXECUTE FUNCTION farm.guard_super_admin_membership();

-- ── 已有函数：停用成员时清理其后台权限（CREATE OR REPLACE；只改“最后一位负责人”判定口径） ─────────
-- 与原版的差别只有三处：search_path 只留 pg_catalog（函数体全部全限定）、多取被停用者的 user_id、
-- “最后一位”判定改为与 assert_super_admin_change_allowed 同一口径（计入微信侧在任负责人，平台超管不跳过）。
-- 属主与 EXECUTE 授权沿用原函数（CREATE OR REPLACE 不改）；回退脚本原样恢复原函数体。
CREATE OR REPLACE FUNCTION farm.reset_linked_member_access(target_membership uuid, expected_version bigint, trace uuid, current_session uuid)
 RETURNS text
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog'
AS $function$
DECLARE company_id uuid:=farm.company(); actor_iam uuid; target_iam uuid; target_person uuid; admin_ref text;
 owner_before iam.company_permission_owners%ROWTYPE; owner_after jsonb;
 settings_before iam.function_permission_sets%ROWTYPE; settings_after jsonb;
 is_platform boolean:=false; target_is_platform boolean; evidence text;
BEGIN
 IF company_id IS NULL OR trace IS NULL THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:'||company_id::text,0));
 IF NOT farm.current_actor_is_company_permission_owner() THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 SELECT b.linked_admin_user_id INTO actor_iam FROM farm.business_users b WHERE b.user_id=farm.actor();
 IF actor_iam IS NULL AND nullif(current_setting('farm.admin_id',true),'') IS NULL THEN
  RETURN farm.reset_wechat_owner_linked_access(target_membership,expected_version,trace);
 END IF;
 admin_ref:=nullif(current_setting('farm.admin_id',true),'');
 IF admin_ref IS NOT NULL THEN
  IF actor_iam::text IS DISTINCT FROM admin_ref OR NOT EXISTS(
   SELECT 1 FROM iam.admin_sessions s JOIN iam.admin_users a USING(user_id)
   WHERE s.session_id=current_session AND s.user_id=actor_iam AND s.user_version=a.version
    AND s.revoked_at IS NULL AND s.idle_expires_at>now() AND s.absolute_expires_at>now()
    AND s.mfa_assurance IN ('TOTP','RECOVERY_CODE')
  ) THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
  SELECT EXISTS(
   SELECT 1 FROM iam.user_roles u JOIN iam.roles r USING(role_id)
   WHERE u.user_id=actor_iam AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
    AND u.valid_from<=now() AND (u.valid_until IS NULL OR u.valid_until>now())
  ) INTO is_platform;
 END IF;
 SELECT b.linked_admin_user_id,m.user_id INTO target_iam,target_person
 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=company_id AND m.membership_id=target_membership AND m.version=expected_version;
 IF NOT FOUND THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 IF target_iam IS NULL THEN RETURN NULL; END IF;
 SELECT EXISTS(
  SELECT 1 FROM iam.user_roles u JOIN iam.roles r USING(role_id)
  WHERE u.user_id=target_iam AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND u.valid_from<=now() AND (u.valid_until IS NULL OR u.valid_until>now())
 ) INTO target_is_platform;
 IF target_is_platform AND NOT is_platform THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 SELECT * INTO owner_before FROM iam.company_permission_owners
  WHERE organization_id=company_id AND user_id=target_iam AND state='ACTIVE' FOR UPDATE;
 IF FOUND THEN
  -- 与 admin_rpc.assert_super_admin_change_allowed 同一口径：iam 侧在任 + 微信侧在任，平台超管操作也不跳过
  IF NOT EXISTS(
   SELECT 1 FROM iam.company_permission_owners o WHERE o.organization_id=company_id
    AND o.user_id<>target_iam AND o.state='ACTIVE' AND iam.company_permission_owner_active(o.user_id,company_id)
  ) AND NOT EXISTS(
   SELECT 1 FROM farm.company_permission_owners p WHERE p.organization_id=company_id
    AND p.user_id<>target_person AND p.state='ACTIVE'
    AND farm.business_user_is_company_permission_owner(p.user_id,company_id)
  ) THEN RETURN 'LAST_COMPANY_PERMISSION_OWNER'; END IF;
  UPDATE iam.company_permission_owners o SET state='REVOKED',version=o.version+1,updated_at=now()
   WHERE o.organization_id=company_id AND o.user_id=target_iam RETURNING to_jsonb(o) INTO owner_after;
  evidence:=encode(public.digest(jsonb_build_object('trace',trace,'before',to_jsonb(owner_before),'after',owner_after)::text,'sha256'),'hex');
  INSERT INTO iam.company_permission_owner_events(
   organization_id,user_id,actor_id,version,command_id,request_hash,reason,before_value,after_value
  ) VALUES(company_id,target_iam,actor_iam,owner_before.version+1,gen_random_uuid(),evidence,
   '本公司成员停用或旧权限清理',to_jsonb(owner_before),owner_after);
  INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash)
   VALUES(trace,actor_iam::text,'iam.company_permission_owner.replace',target_iam::text,'RECORDED','COMPANY_PERMISSION_OWNER_CHANGED',evidence);
 END IF;
 UPDATE iam.user_organization_scopes SET valid_until=greatest(now(),valid_from)
 WHERE organization_id=company_id AND user_id=target_iam AND (valid_until IS NULL OR valid_until>now())
  AND (valid_until IS NULL OR valid_until>valid_from);
 UPDATE iam.user_station_scopes u SET valid_until=greatest(now(),u.valid_from) FROM iot.stations s
 WHERE s.station_id=u.station_id AND s.organization_id=company_id AND u.user_id=target_iam
  AND (u.valid_until IS NULL OR u.valid_until>now()) AND (u.valid_until IS NULL OR u.valid_until>u.valid_from);
 SELECT * INTO settings_before FROM iam.function_permission_sets
  WHERE user_id=target_iam AND organization_id=company_id FOR UPDATE;
 INSERT INTO iam.function_permission_sets AS p(user_id,organization_id,version,updated_by,inherit_role_permissions)
 VALUES(target_iam,company_id,1,actor_iam,false)
 ON CONFLICT(user_id,organization_id) DO UPDATE SET version=p.version+1,grants='[]',
  surface_mode='BACKEND_AND_SCREEN',updated_by=actor_iam,updated_at=now(),inherit_role_permissions=false
 RETURNING to_jsonb(p) INTO settings_after;
 evidence:=encode(public.digest(jsonb_build_object('trace',trace,'before',to_jsonb(settings_before),'after',settings_after)::text,'sha256'),'hex');
 INSERT INTO iam.function_permission_events(actor_id,user_id,organization_id,command_id,request_hash,before_value,after_value,reason)
 VALUES(actor_iam,target_iam,company_id,gen_random_uuid(),evidence,
  coalesce(to_jsonb(settings_before),'{}'),settings_after,'本公司成员停用或旧权限清理');
 INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash)
 VALUES(trace,actor_iam::text,'iam.function_permissions.replace',target_iam::text,'RECORDED','FUNCTION_PERMISSIONS_UPDATED',evidence);
 RETURN NULL;
END $function$;

-- ── 短信账号本人设置登录密码（不要旧密码；只限登录名恰为 sms_<64 位小写十六进制> 的本人账号） ─────────
-- 约定同 admin_rpc.change_own_password：只许 huahai_admin_login 调用、只认 argon2id 摘要、
-- 会话必须仍有效且版本一致；改密后保留本次登录（会话版本跟上账号新版本），此人其他会话与令牌全部失效，
-- 并写一条安全审计。
CREATE OR REPLACE FUNCTION admin_rpc.set_own_password_without_old(p_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  capability_session uuid;
  session_row iam.admin_sessions%ROWTYPE;
  user_row iam.admin_users%ROWTYPE;
  revoked_count integer;
  new_version bigint;
  changed_at timestamptz := clock_timestamp();
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_hash IS NULL OR p_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
  END IF;
  actor := iam.require_capability('function.permissions.self');
  SELECT c.session_id INTO capability_session FROM iam.request_capabilities c
  WHERE c.backend_pid = pg_backend_pid() AND c.transaction_id = txid_current()
    AND c.action = 'function.permissions.self' AND c.actor_id = actor;
  SELECT * INTO session_row FROM iam.admin_sessions s WHERE s.session_id = capability_session FOR UPDATE;
  IF session_row.session_id IS NULL OR session_row.user_id <> actor OR session_row.revoked_at IS NOT NULL
     OR session_row.idle_expires_at <= changed_at OR session_row.absolute_expires_at <= changed_at THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED';
  END IF;
  SELECT * INTO user_row FROM iam.admin_users u WHERE u.user_id = actor FOR UPDATE;
  IF user_row.user_id IS NULL OR user_row.status <> 'ACTIVE'
     OR user_row.login_name::text !~ '^sms_[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_PASSWORD_SET_FORBIDDEN';
  END IF;
  IF user_row.version <> session_row.user_version THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED';
  END IF;

  UPDATE iam.admin_users u SET password_hash = p_hash, password_changed_at = changed_at, updated_at = changed_at
  WHERE u.user_id = actor
  RETURNING u.version INTO new_version;
  -- 本次登录继续有效：会话记录的账号版本跟上改密后的新版本
  UPDATE iam.admin_sessions s SET user_version = new_version WHERE s.session_id = capability_session;
  -- 其他电脑上的登录全部退出
  UPDATE iam.admin_sessions s SET revoked_at = coalesce(s.revoked_at, changed_at),
    revoke_reason = coalesce(s.revoke_reason, 'PASSWORD_CHANGED')
  WHERE s.user_id = actor AND s.session_id <> capability_session AND s.revoked_at IS NULL;
  GET DIAGNOSTICS revoked_count = ROW_COUNT;
  UPDATE iam.admin_session_tokens t SET revoked_at = coalesce(t.revoked_at, changed_at)
  FROM iam.admin_sessions s
  WHERE s.session_id = t.session_id AND s.user_id = actor AND s.session_id <> capability_session;
  PERFORM admin_rpc.record_security_event(jsonb_build_object(
    'actor_hint', actor::text, 'action', 'auth.password.set', 'target_hint', actor::text,
    'result', 'SUCCESS', 'reason_code', 'AUTH_PASSWORD_SET', 'occurred_at', changed_at));
  RETURN jsonb_build_object('user_id', actor, 'revoked_sessions', revoked_count);
END
$$;
ALTER FUNCTION admin_rpc.set_own_password_without_old(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.set_own_password_without_old(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.set_own_password_without_old(text) TO huahai_admin_login;

-- ── 手机号 + 密码登录：按手机号摘要找短信账号（登录前调用，同 admin_rpc.find_user_by_login 的约定） ─────────
-- 以 iam.phone_identities 为准：换过手机号后新号能登录、旧号不再对应；只返回登录名为
-- sms_<64 位小写十六进制> 的短信账号（以手机号作登录名的旧账号仍走 find_user_by_login）。
CREATE OR REPLACE FUNCTION admin_rpc.find_user_by_phone_hash(p_phone_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  target uuid;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_phone_hash IS NULL OR p_phone_hash !~ '^[0-9a-f]{64}$' THEN RETURN NULL; END IF;
  SELECT i.user_id INTO target
  FROM iam.phone_identities i JOIN iam.admin_users u ON u.user_id = i.user_id
  WHERE i.phone_hash = p_phone_hash AND u.login_name::text ~ '^sms_[0-9a-f]{64}$';
  IF target IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.user_json(target);
END
$$;
ALTER FUNCTION admin_rpc.find_user_by_phone_hash(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.find_user_by_phone_hash(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.find_user_by_phone_hash(text) TO huahai_admin_login;

COMMIT;
