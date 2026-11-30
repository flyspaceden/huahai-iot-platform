-- 回退 071_insurer_phone_exclusive：删成员表触发器 guard_insurer_membership 与触发器函数 farm.guard_insurer_membership()，
-- 把 farm.member_phone_outcome / farm.add_member_by_phone / admin_rpc.provision_company_super_admin / farm.phone_claim_outcome
-- / farm.release_person_phone / farm.unbind_member_wechat / farm.edit_member_profile 恢复为 019 / 021 / 011 / 019 / 019 / 019 / 027 原文
-- （属主与授权同原来），收回 071 补的 farm.person_is_active_insurer 执行授权。
-- 不改任何数据。不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。
-- 上线顺序：农事服务加入申请接口调用 farm.person_is_active_insurer——回退时先回退代码，再执行本脚本。
-- 可重复执行（071 未执行时什么都不改变）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP TRIGGER IF EXISTS guard_insurer_membership ON farm.company_memberships;
DROP FUNCTION IF EXISTS farm.guard_insurer_membership();

-- ── 恢复原文 ──────────────────────────────────────────────────────────────────
-- 019 原文
CREATE OR REPLACE FUNCTION farm.member_phone_outcome(p_org uuid, p_phone text)
RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  person farm.business_users%ROWTYPE;
  here farm.company_memberships%ROWTYPE;
  active_elsewhere boolean;
  any_membership boolean;
  outcome text;
BEGIN
  SELECT * INTO person FROM farm.business_users b WHERE b.phone = p_phone;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('outcome', 'NEW', 'stopped_here', false, 'can_be_new_person', false);
  END IF;
  SELECT * INTO here FROM farm.company_memberships m WHERE m.organization_id = p_org AND m.user_id = person.user_id;
  active_elsewhere := EXISTS (SELECT 1 FROM farm.company_memberships m
                              WHERE m.user_id = person.user_id AND m.organization_id <> p_org AND m.status = 'ACTIVE');
  any_membership := EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = person.user_id);
  IF here.membership_id IS NOT NULL AND here.status = 'ACTIVE' AND person.status = 'ACTIVE' THEN
    outcome := 'ACTIVE_HERE';
  ELSIF here.membership_id IS NOT NULL OR person.status <> 'ACTIVE' THEN
    outcome := 'STOPPED';
  ELSIF active_elsewhere OR NOT any_membership THEN
    outcome := 'SAME_PERSON';
  ELSE
    outcome := 'STOPPED';
  END IF;
  RETURN jsonb_build_object(
    'outcome', outcome,
    'user_id', person.user_id,
    -- 只在这个人在本公司有（过）成员关系时给姓名；别家公司的人不报姓名（防止借手机号探别家的人）
    'display_name', CASE WHEN here.membership_id IS NOT NULL THEN person.display_name END,
    'membership_id', here.membership_id,
    'role_code', here.role_code,
    'stopped_here', outcome = 'STOPPED' AND here.membership_id IS NOT NULL,
    -- 与 RETIRE 同一口径：在任何公司都没有在用成员关系、没有有效超管任命、只关联成员影子账号
    'can_be_new_person', outcome = 'STOPPED' AND NOT active_elsewhere AND farm.person_fully_stopped(person.user_id));
END
$$;
ALTER FUNCTION farm.member_phone_outcome(uuid, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.member_phone_outcome(uuid, text) FROM PUBLIC;

-- 021 原文
CREATE OR REPLACE FUNCTION farm.add_member_by_phone(
    p_display_name text, p_phone text, p_role text, p_scope_mode text, p_if_stopped text)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  org uuid := farm.company();
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  judged jsonb;
  outcome text;
  person_id uuid;
  member_id uuid;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_role = 'COMPANY_ADMIN' THEN RAISE EXCEPTION 'HUAI_REASON:SUPER_ADMIN_ROLE_RESERVED'; END IF;
  IF p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$'
     OR p_display_name IS NULL OR pg_catalog.btrim(p_display_name) = '' OR pg_catalog.length(pg_catalog.btrim(p_display_name)) > 40
     OR p_role IS NULL OR p_role NOT IN ('MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER',
                                       'SCREEN_VIEWER')
     OR p_scope_mode IS NULL OR p_scope_mode NOT IN ('SCOPED', 'ALL_COMPANY')
     OR (p_if_stopped IS NOT NULL AND p_if_stopped NOT IN ('RESTORE', 'NEW_PERSON')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || p_phone, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.phone = p_phone FOR UPDATE;
  judged := farm.member_phone_outcome(org, p_phone);
  outcome := judged ->> 'outcome';

  IF outcome = 'ACTIVE_HERE' THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_ACTIVE_HERE'; END IF;
  IF outcome = 'STOPPED' AND p_if_stopped IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_STOPPED_CHOICE_REQUIRED';
  END IF;
  IF outcome = 'STOPPED' AND p_if_stopped = 'NEW_PERSON' AND NOT (judged ->> 'can_be_new_person')::boolean THEN
    RAISE EXCEPTION 'HUAI_REASON:NEW_PERSON_NOT_ALLOWED';
  END IF;
  -- 用户决定 6：号码的旧主人从没在本公司待过（只在别家公司待过、都已停用）→ 只有公司超管 / 平台超管能选“是另一个人”
  IF outcome = 'STOPPED' AND p_if_stopped = 'NEW_PERSON' AND judged ->> 'membership_id' IS NULL
     AND NOT farm.current_actor_is_company_permission_owner() AND NOT farm.current_actor_is_platform_super_admin() THEN
    RAISE EXCEPTION 'HUAI_REASON:NEW_PERSON_SUPER_ADMIN_ONLY';
  END IF;

  IF outcome = 'STOPPED' AND p_if_stopped = 'RESTORE' THEN
    person_id := (judged ->> 'user_id')::uuid;
    PERFORM pg_catalog.set_config('farm.actor_id', person_id::text, true);
    UPDATE farm.business_users b SET status = 'ACTIVE', version = b.version + 1
    WHERE b.user_id = person_id AND b.status <> 'ACTIVE';
    PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
    member_id := (judged ->> 'membership_id')::uuid;
    IF member_id IS NOT NULL THEN
      UPDATE farm.company_memberships m
      SET status = 'ACTIVE', role_code = p_role, scope_mode = p_scope_mode, revoked_at = NULL,
          version = m.version + 1
      WHERE m.organization_id = org AND m.membership_id = member_id;
    ELSE
      INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
      VALUES (org, person_id, p_role, p_scope_mode, 'ACTIVE') RETURNING membership_id INTO member_id;
    END IF;
    RETURN jsonb_build_object('membership_id', member_id, 'user_id', person_id, 'outcome', 'RESTORED');
  END IF;

  IF outcome = 'SAME_PERSON' THEN
    person_id := (judged ->> 'user_id')::uuid;
    INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
    VALUES (org, person_id, p_role, p_scope_mode, 'ACTIVE') RETURNING membership_id INTO member_id;
    RETURN jsonb_build_object('membership_id', member_id, 'user_id', person_id, 'outcome', 'ADDED_EXISTING');
  END IF;

  -- NEW，或 STOPPED + NEW_PERSON（先清掉旧人的号码）
  person_id := gen_random_uuid();
  IF outcome = 'STOPPED' THEN
    PERFORM farm.release_person_phone((judged ->> 'user_id')::uuid, person_id, 'RETIRE');
  END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', person_id::text, true);
  INSERT INTO farm.business_users(user_id, display_name, phone)
  VALUES (person_id, pg_catalog.btrim(p_display_name), p_phone);
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
  INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
  VALUES (org, person_id, p_role, p_scope_mode, 'ACTIVE') RETURNING membership_id INTO member_id;
  RETURN jsonb_build_object('membership_id', member_id, 'user_id', person_id,
    'outcome', CASE WHEN outcome = 'STOPPED' THEN 'NEW_PERSON' ELSE 'CREATED' END);
END
$$;
ALTER FUNCTION farm.add_member_by_phone(text, text, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.add_member_by_phone(text, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.add_member_by_phone(text, text, text, text, text) TO huahai_farm_runtime;

-- 011 原文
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

-- 019 原文
CREATE OR REPLACE FUNCTION farm.phone_claim_outcome(target text)
RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me farm.business_users%ROWTYPE;
  other farm.business_users%ROWTYPE;
  me_blank boolean;
  ref record;
  referenced boolean;
BEGIN
  -- 读别人的行依赖属主能绕过行级策略（见 012 文件头）；做不到就拒绝，不在看不全时判定
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF farm.actor() IS NULL OR target IS NULL THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO other FROM farm.business_users b WHERE b.phone = target AND b.user_id <> farm.actor();
  IF NOT FOUND THEN RETURN 'NEW'; END IF;
  IF other.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO me FROM farm.business_users b WHERE b.user_id = farm.actor();
  IF NOT FOUND OR me.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;
  IF farm.person_fully_stopped(other.user_id) THEN RETURN 'RETIRE'; END IF;

  me_blank := me.phone_verified_at IS NULL AND me.linked_admin_user_id IS NULL
    AND EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = me.user_id)
    AND NOT EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = me.user_id)
    AND NOT EXISTS (SELECT 1 FROM farm.company_join_requests j WHERE j.user_id = me.user_id);

  IF EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = other.user_id) THEN
    RETURN CASE WHEN me_blank THEN 'REBIND' ELSE 'CONFLICT' END;
  END IF;
  IF me_blank THEN RETURN 'CLAIM'; END IF;

  -- 以下为 MERGE 候选：对方必须没有历史
  IF other.phone_verified_at IS NOT NULL THEN RETURN 'CONFLICT'; END IF;
  FOR ref IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, a.attname AS column_name
    FROM pg_catalog.pg_constraint k
    JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_catalog.pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
    WHERE k.contype = 'f' AND k.confrelid = 'farm.business_users'::pg_catalog.regclass
      AND pg_catalog.array_length(k.conkey, 1) = 1
      AND (n.nspname, c.relname, a.attname) NOT IN (
        ('farm', 'company_memberships', 'user_id'),
        ('farm', 'wechat_identities', 'user_id'),
        ('farm', 'phone_bind_challenges', 'user_id'))
    ORDER BY 1, 2, 3
  LOOP
    EXECUTE pg_catalog.format('SELECT EXISTS (SELECT 1 FROM %I.%I WHERE %I = $1)',
                              ref.schema_name, ref.table_name, ref.column_name)
      INTO referenced USING other.user_id;
    IF referenced THEN RETURN 'CONFLICT'; END IF;
  END LOOP;

  -- MERGE 结构条件
  IF me.linked_admin_user_id IS NOT NULL AND other.linked_admin_user_id IS NOT NULL THEN RETURN 'CONFLICT'; END IF;
  IF EXISTS (
    SELECT 1 FROM farm.company_memberships a JOIN farm.company_memberships b ON b.organization_id = a.organization_id
    WHERE a.user_id = me.user_id AND b.user_id = other.user_id) THEN
    RETURN 'CONFLICT';
  END IF;
  IF other.linked_admin_user_id IS NOT NULL AND me.linked_admin_user_id IS NULL AND EXISTS (
    SELECT 1 FROM farm.company_permission_owners p WHERE p.user_id = me.user_id AND p.state = 'ACTIVE') THEN
    RETURN 'CONFLICT';
  END IF;
  RETURN 'MERGE';
END
$$;
ALTER FUNCTION farm.phone_claim_outcome(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_claim_outcome(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_claim_outcome(text) TO huahai_farm_runtime;

-- 019 原文
CREATE OR REPLACE FUNCTION farm.release_person_phone(p_user uuid, p_to uuid, p_outcome text)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  person farm.business_users%ROWTYPE;
  removed uuid[];
BEGIN
  IF p_user IS NULL OR p_to IS NULL OR p_outcome NOT IN ('RETIRE') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = p_user FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  -- 只清在所有公司都已停用的人的号码（“是另一个人”与 RETIRE 同一条件，调用方之外再守一道）
  IF NOT farm.person_fully_stopped(p_user) THEN RAISE EXCEPTION 'HUAI_REASON:NEW_PERSON_NOT_ALLOWED'; END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', p_user::text, true);
  SELECT coalesce(pg_catalog.array_agg(w.identity_id ORDER BY w.identity_id), ARRAY[]::uuid[]) INTO removed
  FROM farm.wechat_identities w WHERE w.user_id = p_user;
  DELETE FROM farm.wechat_identities w WHERE w.user_id = p_user;
  UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = p_user AND s.revoked_at IS NULL;
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
  IF person.linked_admin_user_id IS NOT NULL THEN
    PERFORM admin_rpc.release_shadow_phone(person.linked_admin_user_id);
  END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', p_user::text, true);
  UPDATE farm.business_users b SET phone = NULL, phone_verified_at = NULL, linked_admin_user_id = NULL,
    version = b.version + 1
  WHERE b.user_id = p_user;
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
  INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, removed_identity_ids, moved_admin_user_id)
  VALUES (p_outcome, p_user, p_to, removed, person.linked_admin_user_id);
END
$$;
ALTER FUNCTION farm.release_person_phone(uuid, uuid, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.release_person_phone(uuid, uuid, text) FROM PUBLIC;

-- 019 原文
CREATE OR REPLACE FUNCTION farm.unbind_member_wechat(p_membership uuid)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  target uuid;
  removed uuid[];
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  SELECT m.user_id INTO target FROM farm.company_memberships m
  WHERE m.organization_id = farm.company() AND m.membership_id = p_membership;
  IF target IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF target = farm.actor() THEN RAISE EXCEPTION 'HUAI_REASON:CANNOT_CHANGE_SELF'; END IF;
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = target FOR UPDATE;
  -- 用户决定 5：解绑作用于整个人（全部微信、全部小程序会话）；他还在别的公司在用（成员关系或超管任命）时
  -- 只有平台超管能解绑，免得一家公司把人在别家公司的小程序也踢下线
  IF NOT farm.current_actor_is_platform_super_admin() AND (
       EXISTS (SELECT 1 FROM farm.company_memberships m
               WHERE m.user_id = target AND m.organization_id <> farm.company() AND m.status = 'ACTIVE')
    OR EXISTS (SELECT 1 FROM farm.company_permission_owners p
               WHERE p.user_id = target AND p.organization_id <> farm.company() AND p.state = 'ACTIVE')
    OR EXISTS (SELECT 1 FROM farm.business_users b JOIN iam.company_permission_owners o ON o.user_id = b.linked_admin_user_id
               WHERE b.user_id = target AND o.organization_id <> farm.company() AND o.state = 'ACTIVE')) THEN
    RAISE EXCEPTION 'HUAI_REASON:PERSON_ACTIVE_ELSEWHERE';
  END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', target::text, true);
  SELECT coalesce(pg_catalog.array_agg(w.identity_id ORDER BY w.identity_id), ARRAY[]::uuid[]) INTO removed
  FROM farm.wechat_identities w WHERE w.user_id = target;
  DELETE FROM farm.wechat_identities w WHERE w.user_id = target;
  UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = target AND s.revoked_at IS NULL;
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
  IF pg_catalog.cardinality(removed) > 0 THEN
    INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, removed_identity_ids)
    VALUES ('UNBIND', target, target, removed);
  END IF;
  RETURN jsonb_build_object('user_id', target, 'removed', pg_catalog.cardinality(removed));
END
$$;
ALTER FUNCTION farm.unbind_member_wechat(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.unbind_member_wechat(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.unbind_member_wechat(uuid) TO huahai_farm_runtime;

-- 027 原文
CREATE OR REPLACE FUNCTION farm.edit_member_profile(p_membership uuid, p_name text, p_phone text)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  target uuid;
  old_phone text;
  member_status text;
  person farm.business_users%ROWTYPE;
  name_value text := pg_catalog.btrim(p_name);
  name_changed boolean := false;
  phone_changed boolean := false;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_name IS NOT NULL AND (name_value = '' OR pg_catalog.length(name_value) > 40) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF p_phone IS NOT NULL AND p_phone !~ '^\+861[3-9][0-9]{9}$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT m.user_id, m.status INTO target, member_status FROM farm.company_memberships m
  WHERE m.organization_id = farm.company() AND m.membership_id = p_membership;
  IF target IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF target = farm.actor() THEN RAISE EXCEPTION 'HUAI_REASON:CANNOT_CHANGE_SELF'; END IF;
  -- 加锁顺序与 019 一致：手机号（新旧两个号按字典序）→ 人与新号主人的行（按 user_id 顺序）
  SELECT b.phone INTO old_phone FROM farm.business_users b WHERE b.user_id = target;
  IF p_phone IS NOT NULL THEN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || x, 0))
    FROM (SELECT DISTINCT v AS x FROM pg_catalog.unnest(ARRAY[p_phone, old_phone]) v WHERE v IS NOT NULL ORDER BY 1) k;
  END IF;
  PERFORM 1 FROM farm.business_users b
  WHERE b.user_id = target OR (p_phone IS NOT NULL AND b.phone = p_phone) ORDER BY b.user_id FOR UPDATE;
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = target;
  IF p_phone IS NOT NULL AND person.phone IS DISTINCT FROM old_phone THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';  -- 号码刚被别处改过：重新读取再改
  END IF;

  IF p_name IS NOT NULL AND person.display_name IS DISTINCT FROM name_value THEN
    IF NOT farm.current_actor_is_platform_super_admin() AND (
         EXISTS (SELECT 1 FROM farm.company_memberships m
                 WHERE m.user_id = target AND m.organization_id <> farm.company() AND m.status = 'ACTIVE')
      OR EXISTS (SELECT 1 FROM farm.company_permission_owners o
                 WHERE o.user_id = target AND o.organization_id <> farm.company() AND o.state = 'ACTIVE')
      OR EXISTS (SELECT 1 FROM iam.company_permission_owners o
                 WHERE o.user_id = person.linked_admin_user_id AND o.organization_id <> farm.company()
                   AND o.state = 'ACTIVE')) THEN
      RAISE EXCEPTION 'HUAI_REASON:PERSON_ACTIVE_ELSEWHERE';
    END IF;
    name_changed := true;
  END IF;

  IF p_phone IS NOT NULL AND person.phone IS DISTINCT FROM p_phone THEN
    -- 停用 / 移出的人先恢复（恢复时号码已让人的，走 019 的补新号流程）
    IF member_status <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:MEMBER_NOT_ACTIVE'; END IF;
    IF person.phone_verified_at IS NOT NULL OR person.linked_admin_user_id IS NOT NULL
       OR EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = target)
       OR EXISTS (SELECT 1 FROM farm.app_sessions s WHERE s.user_id = target)
       OR EXISTS (SELECT 1 FROM farm.company_memberships m
                  WHERE m.user_id = target AND m.organization_id <> farm.company()) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_LOCKED_AFTER_LOGIN';
    END IF;
    IF farm.member_phone_outcome(farm.company(), p_phone) ->> 'outcome' <> 'NEW' THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
    END IF;
    phone_changed := true;
  END IF;

  IF name_changed OR phone_changed THEN
    -- 与 019 restore_member_phone 一样以本人身份写（人表的行级规则 / 审计按本人记）
    PERFORM pg_catalog.set_config('farm.actor_id', target::text, true);
    UPDATE farm.business_users b
    SET display_name = CASE WHEN name_changed THEN name_value ELSE b.display_name END,
        phone = CASE WHEN phone_changed THEN p_phone ELSE b.phone END,
        phone_verified_at = CASE WHEN phone_changed THEN NULL ELSE b.phone_verified_at END,
        version = b.version + 1
    WHERE b.user_id = target;
    PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
    IF name_changed AND person.linked_admin_user_id IS NOT NULL THEN
      PERFORM admin_rpc.sync_shadow_display_name(person.linked_admin_user_id, name_value);
    END IF;
  END IF;
  RETURN jsonb_build_object('user_id', target, 'name_changed', name_changed, 'phone_changed', phone_changed);
END
$$;
ALTER FUNCTION farm.edit_member_profile(uuid, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.edit_member_profile(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.edit_member_profile(uuid, text, text) TO huahai_farm_runtime;

-- ── 收回 071 的授权（函数由 070 建；070 未执行时跳过） ────────────────────────────
DO $$
BEGIN
  IF to_regprocedure('farm.person_is_active_insurer(uuid)') IS NOT NULL THEN
    REVOKE EXECUTE ON FUNCTION farm.person_is_active_insurer(uuid) FROM huahai_farm_runtime;
    REVOKE EXECUTE ON FUNCTION farm.person_is_active_insurer(uuid) FROM huahai_admin_rpc_owner;
  END IF;
END $$;

COMMIT;
