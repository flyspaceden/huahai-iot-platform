-- 071：养殖公司与保险公司手机号互斥（保险公司查看授权第 1 期 Task 2，设计见 docs/plans/INSURER_ACCESS_DESIGN_20261128.md）。
--   养殖公司一侧所有加人路径都拒绝“保险公司的在用人员”（farm.person_is_active_insurer，070）的手机号；
--   保险公司一侧的反向检查已在 070 的 admin_rpc.insurer_member_add / insurer_member_update 里。
--
--   改写（CREATE OR REPLACE，原文逐字保留，只加判断；属主、授权与原来一致）：
--   farm.member_phone_outcome(uuid, text)        019：这个人是保险公司在用人员 → outcome='INSURER'、can_be_new_person=false
--                                                （不报编号 / 姓名）。farm.member_phone_check、farm.edit_member_profile 经它自动继承。
--   farm.add_member_by_phone(text×5)             021：outcome='INSURER' → HUAI_REASON:PHONE_NOT_ADDABLE
--   admin_rpc.provision_company_super_admin(…)   011：按手机号找到的人是保险公司在用人员 → HUAI_REASON:PHONE_BELONGS_TO_INSURER
--                                                （admin_rpc.open_company / add_company_super_admin 经它继承）
--   farm.phone_claim_outcome(text)               019（最新原文，012 的版本已被 019 覆盖）：对方是保险公司在用人员且“我”是养殖公司
--                                                在用人员，或“我”是保险公司在用人员且对方是养殖公司在用人员 → CONFLICT
--                                                （farm.claim_person_by_phone 因此抛 PHONE_BELONGS_TO_OTHER，成员关系不会被合并）
--                                                RETIRE（清号让出）不适用于保险公司在用人员：曾在养殖公司、现已全部停用、
--                                                又被平台加为保险人员的人，用新微信认领自己的号时走 CLAIM / REBIND。
--   farm.release_person_phone(uuid, uuid, text)  019：保险公司在用人员 → HUAI_REASON:NEW_PERSON_NOT_ALLOWED（不清号，调用方之外再守一道）
--   farm.unbind_member_wechat(uuid)              019：目标人是保险公司在用人员 → HUAI_REASON:PERSON_ACTIVE_ELSEWHERE（平台超管除外）
--   farm.edit_member_profile(uuid, text, text)   027：改姓名 / 手机号时目标人是保险公司在用人员 → HUAI_REASON:PERSON_ACTIVE_ELSEWHERE
--                                                （平台超管除外）。与“这个人还在别的公司”同一个码和提示，不透露保险身份；
--                                                设计 §8：保险人员的解绑、改姓名只由平台做（曾在本公司、现已全部停用的人会被加为保险人员）。
--                                                已核对：这两个函数不在 farm.history_projection_contract 的契约清单里。
--   “养殖公司的在用人员”统一口径：有成员关系，且 farm.person_fully_stopped(…) 为假。
--
--   新增：
--   farm.guard_insurer_membership()              触发器函数，属主 huahai_owner，SECURITY DEFINER，不授给任何角色；
--   触发器 guard_insurer_membership              farm.company_memberships 上 BEFORE INSERT OR UPDATE OF status, user_id，
--                                                WHEN NEW.status='ACTIVE'（person_fully_stopped 认为“还在用”的唯一状态）。
--                                                新写入 / 改回在用的成员关系属于保险公司在用人员 → HUAI_REASON:PHONE_NOT_ADDABLE。
--                                                已是在用的行再改（status、user_id 都不变）不拦；把在用成员关系改到保险人员名下同样拦。兜底盖住批准加入申请、恢复成员等直接写表的路径。
--                                                判断前取同一把手机号锁 company-super-admin-phone:<手机号>，与 070 加保险人员串行。
--                                                已核对：farm.company_memberships 的触发器与表权限不在
--                                                farm.history_projection_contract（sql/postgresql/farm/150*）的契约清单里。
--   注：019:672 的注释（“只改 user_id：成员表守卫触发器不经过”）对本触发器已过时——071 的触发器含 UPDATE OF user_id，
--       019 认领合并（MERGE）把成员关系改到“我”名下时也会经过它；但保险公司在用人员一方在 farm.phone_claim_outcome
--       里早已判成 CONFLICT，走不到 MERGE，所以这一步不会因本触发器失败。019 原文不改。
--   授权：farm.person_is_active_insurer(uuid) EXECUTE → huahai_farm_runtime（加入申请接口判断）、
--         huahai_admin_rpc_owner（provision_company_super_admin 的属主）。不授 BYPASSRLS。
--
-- 依赖：070（farm.person_is_active_insurer / farm.insurer_members）、011、019、021、027。
-- 只改函数与触发器，不改任何数据；可重复执行。
-- 回退：sql/baseline/next/rollback/071_insurer_phone_exclusive_down.sql（删触发器、恢复七个函数原文、收回授权）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 授权：两个调用方属主能执行判断函数 ─────────────────────────────────────────
GRANT EXECUTE ON FUNCTION farm.person_is_active_insurer(uuid) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.person_is_active_insurer(uuid) TO huahai_admin_rpc_owner;

-- ── 添加人员时手机号的判定（019 原文，新增 INSURER） ────────────────────────────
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
  -- 071：保险公司的在用人员——养殖公司一侧不能添加（不报姓名、不报编号，防止借手机号探保险公司的人）
  IF farm.person_is_active_insurer(person.user_id) THEN
    RETURN jsonb_build_object('outcome', 'INSURER', 'stopped_here', false, 'can_be_new_person', false);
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

-- ── 添加人员（021 原文，新增 INSURER → PHONE_NOT_ADDABLE） ─────────────────────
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
  -- 071：保险公司的在用人员不能加进养殖公司
  IF outcome = 'INSURER' THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_NOT_ADDABLE'; END IF;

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

-- ── 开通 / 添加公司超级管理员（011 原文，新增 PHONE_BELONGS_TO_INSURER） ───────────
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
    -- 071：保险公司的在用人员不能设为养殖公司超级管理员
    IF farm.person_is_active_insurer(person.user_id) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_INSURER';
    END IF;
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

-- ── 认领判定（019 原文，新增养殖公司 / 保险公司互斥 → CONFLICT） ─────────────────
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
  -- 071：养殖公司的在用人员（有成员关系且不是“在所有公司都已停用”）与保险公司的在用人员不能互相认领 / 合并
  IF farm.person_is_active_insurer(other.user_id)
     AND EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = farm.actor())
     AND NOT farm.person_fully_stopped(farm.actor()) THEN
    RETURN 'CONFLICT';
  END IF;
  IF farm.person_is_active_insurer(farm.actor())
     AND EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = other.user_id)
     AND NOT farm.person_fully_stopped(other.user_id) THEN
    RETURN 'CONFLICT';
  END IF;
  IF other.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO me FROM farm.business_users b WHERE b.user_id = farm.actor();
  IF NOT FOUND OR me.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;
  -- 071：保险公司在用人员即使在所有养殖公司都已停用，也不清号让出（走 CLAIM / REBIND 认领回本人）
  IF farm.person_fully_stopped(other.user_id) AND NOT farm.person_is_active_insurer(other.user_id) THEN
    RETURN 'RETIRE';
  END IF;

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

-- ── 清号（019 原文，新增：保险公司在用人员不清号） ──────────────────────────────────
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
  -- 071：保险公司的在用人员不清号（他没有在用的养殖公司成员关系，但号码仍是保险公司在用的人）
  IF farm.person_is_active_insurer(p_user) THEN RAISE EXCEPTION 'HUAI_REASON:NEW_PERSON_NOT_ALLOWED'; END IF;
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

-- ── 兜底：成员关系写成在用时，人不能是保险公司在用人员 ─────────────────────────────
CREATE OR REPLACE FUNCTION farm.guard_insurer_membership()
RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  person_phone text;
BEGIN
  IF NEW.status IS DISTINCT FROM 'ACTIVE' THEN RETURN NEW; END IF;
  -- 已经是在用的行（只改职责 / 范围等）不是“成为在用人员”，不拦；把在用成员关系挪到别人名下（改 user_id）要查
  IF TG_OP = 'UPDATE' AND OLD.status = 'ACTIVE' AND OLD.user_id = NEW.user_id THEN RETURN NEW; END IF;
  -- 与 070 加保险人员同一把手机号锁：判断到提交之间，这个人不会同时被加成保险人员
  SELECT b.phone INTO person_phone FROM farm.business_users b WHERE b.user_id = NEW.user_id;
  IF person_phone IS NOT NULL THEN
    PERFORM pg_catalog.pg_advisory_xact_lock(
      pg_catalog.hashtextextended('company-super-admin-phone:' || person_phone, 0));
  END IF;
  IF farm.person_is_active_insurer(NEW.user_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_NOT_ADDABLE';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.guard_insurer_membership() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.guard_insurer_membership() FROM PUBLIC;

DROP TRIGGER IF EXISTS guard_insurer_membership ON farm.company_memberships;
CREATE TRIGGER guard_insurer_membership
  BEFORE INSERT OR UPDATE OF status, user_id ON farm.company_memberships
  FOR EACH ROW WHEN (NEW.status = 'ACTIVE') EXECUTE FUNCTION farm.guard_insurer_membership();

-- ── 解除微信绑定（019 原文，新增：保险公司在用人员只有平台能解绑） ───────────────────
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
               WHERE b.user_id = target AND o.organization_id <> farm.company() AND o.state = 'ACTIVE')
    -- 071：保险公司在用人员的解绑只由平台做（报同一个码，不透露保险身份）
    OR farm.person_is_active_insurer(target)) THEN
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

-- ── 改姓名 / 手机号（027 原文，新增：保险公司在用人员只有平台能改） ───────────────────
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
                   AND o.state = 'ACTIVE')
      -- 071：保险公司在用人员的姓名只由平台改（报同一个码，不透露保险身份）
      OR farm.person_is_active_insurer(target)) THEN
      RAISE EXCEPTION 'HUAI_REASON:PERSON_ACTIVE_ELSEWHERE';
    END IF;
    name_changed := true;
  END IF;

  IF p_phone IS NOT NULL AND person.phone IS DISTINCT FROM p_phone THEN
    -- 071：保险公司在用人员的手机号养殖公司不能改（报同一个码，不透露保险身份）
    IF NOT farm.current_actor_is_platform_super_admin() AND farm.person_is_active_insurer(target) THEN
      RAISE EXCEPTION 'HUAI_REASON:PERSON_ACTIVE_ELSEWHERE';
    END IF;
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

COMMIT;
