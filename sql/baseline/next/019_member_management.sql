-- 场长管本基地的人（2026-11-24，用户系统简化第四期 Task 1，计划见 docs/plans/USER_SYSTEM_PHASE4_PLAN_20261124.md，
-- 设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md §5.6–§5.9）：
--   farm.company_join_requests.station_id   加入申请选基地（可空：旧版小程序不带基地，只到公司超级管理员）；
--                                          (organization_id, station_id) 复合外键到 iot.stations，保证基地属于该公司
--   farm.public_join_stations(org)          公开申请可选的基地（公司 ACTIVE 且开放申请时的 ACTIVE 基地）
--   farm.join_request_station_name(req)     申请人本人 / 本公司看申请的基地名（申请人不是成员时看不到 iot.stations）
--   farm.member_phone_check(phone)          添加人员前按手机号判定 NEW / SAME_PERSON / ACTIVE_HERE / STOPPED（只读）
--   farm.add_member_by_phone(...)           添加人员：建人 / 复用人 / 恢复 / “是另一个人”（职责与越界由 Python 闸门先查）
--   farm.release_person_phone(user,to,why)  内部：清掉一个人的手机号、手机号验证、微信绑定、小程序会话与电脑登录手机号，
--                                          并解除他与旧电脑账号的关联（旧账号留档、不能再登录；以后恢复补新号再登录时另建），历史全留
--   admin_rpc.release_shadow_phone(admin)   内部：删电脑手机号身份、短信登录名改为 released_<编号>、作废电脑会话
--   farm.restore_member_phone(membership,phone) 恢复的人原手机号已让给新的人时，补一个新号（只接受 NEW）
--   farm.unbind_member_wechat(membership)   解除本公司某人的微信绑定（删微信身份、作废小程序会话；不动手机号与电脑登录）；
--                                          这个人还在别的公司在用时只有平台超管能解绑（用户决定 5，PERSON_ACTIVE_ELSEWHERE）
--   farm.current_actor_is_platform_super_admin()  当前人关联的电脑账号是在任平台超级管理员（内部）
--   farm.company_member_identity_flags()    本公司成员是否绑着微信、是否关联旧后台账号、号码是否已让给新的人（人员名单用）
--   farm.phone_claim_outcome / farm.claim_person_by_phone  CREATE OR REPLACE：新增 RETIRE——号码的旧主人在用但
--                                          全部成员关系都已停用、没有任何有效超管任命 → 清掉旧主人的号码，当前人按 NEW 处理
--   admin_rpc.sync_shadow_phone(admin,hash) 内部：换号后同步电脑手机号身份与登录名 sms_<新摘要>，作废该账号电脑会话
--   farm.change_own_phone(phone,hash)       小程序本人换手机号（NEW / MERGE / RETIRE，其余 PHONE_BELONGS_TO_OTHER），同步电脑登录
--   admin_rpc.phone_identity('change_phone') CREATE OR REPLACE：验证器只在 iam.mfa_required() 为真时要求；
--                                          账号关联了人时同一事务改 farm.business_users.phone 与登录名 sms_<新摘要>
--   farm.sync_shadow_display_name(user) / admin_rpc.sync_shadow_display_name  小程序姓名（微信昵称）同步到成员影子账号显示名
--   farm.person_claim_events.outcome         放宽：加 RETIRE（号码让给新的人）、UNBIND（解除微信绑定）
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，只授实际调用角色；
-- farm.* 属主 huahai_owner，admin_rpc.* 属主 huahai_admin_rpc_owner。不授 BYPASSRLS。
-- 读别人的行依赖属主能绕过行级策略（同 012）：判定类函数开头检查，做不到报 CLAIM_UNAVAILABLE。
-- 跨人写入在函数内 set_config('farm.actor_id', <要写的人>, true) 后写、写完切回（同 012）。
-- 号码相关写入与开通公司 / 认领共用同一把手机号咨询锁 company-super-admin-phone:<phone>（011）。
-- 补充授权：huahai_farm_runtime 加 company_join_requests.station_id 列 INSERT；huahai_admin_rpc_owner 加
--   iam.admin_users.login_name / display_name 列 UPDATE、farm.business_users.phone / phone_verified_at 列 UPDATE。
-- 依赖 010（iam.mfa_required）、011、012、015（iam.is_member_shadow_account）；不依赖 017（第二期扫码）与 018（主线：停用成员撤会话）；只加或放宽、可重复执行。
-- 回退：sql/baseline/next/rollback/019_member_management_down.sql
BEGIN;

-- ── 补充授权 ─────────────────────────────────────────────────────────────────
GRANT UPDATE (login_name, display_name) ON TABLE iam.admin_users TO huahai_admin_rpc_owner;
GRANT UPDATE (phone, phone_verified_at) ON TABLE farm.business_users TO huahai_admin_rpc_owner;

-- ── 加入申请选基地 ─────────────────────────────────────────────────────────────
ALTER TABLE farm.company_join_requests ADD COLUMN IF NOT EXISTS station_id uuid;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint
                 WHERE conname = 'company_join_requests_station_fkey'
                   AND conrelid = 'farm.company_join_requests'::pg_catalog.regclass) THEN
    ALTER TABLE farm.company_join_requests ADD CONSTRAINT company_join_requests_station_fkey
      FOREIGN KEY (organization_id, station_id) REFERENCES iot.stations(organization_id, station_id);
  END IF;
END
$$;
CREATE INDEX IF NOT EXISTS company_join_requests_station_idx
  ON farm.company_join_requests (organization_id, station_id, status);
GRANT INSERT (station_id) ON TABLE farm.company_join_requests TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.public_join_stations(p_org uuid)
RETURNS TABLE(station_id uuid, name text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT s.station_id, s.name
  FROM iot.stations s
  JOIN iot.organizations o ON o.organization_id = s.organization_id AND o.status = 'ACTIVE'
  JOIN farm.company_directory_settings d ON d.organization_id = s.organization_id AND d.public_join_enabled
  WHERE s.organization_id = p_org AND s.status = 'ACTIVE'
  ORDER BY s.name, s.station_id
$$;
ALTER FUNCTION farm.public_join_stations(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.public_join_stations(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.public_join_stations(uuid) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.join_request_station_name(p_request uuid)
RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT s.name
  FROM farm.company_join_requests q
  JOIN iot.stations s ON s.organization_id = q.organization_id AND s.station_id = q.station_id
  WHERE q.request_id = p_request AND (q.user_id = farm.actor() OR q.organization_id = farm.company())
$$;
ALTER FUNCTION farm.join_request_station_name(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.join_request_station_name(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.join_request_station_name(uuid) TO huahai_farm_runtime;

-- ── 认领记录放宽：RETIRE（号码让给新的人）、UNBIND（解除微信绑定） ─────────────────────
--   RETIRE：from_user_id = 被清掉号码的旧主人，to_user_id = 之后拿到这个号码的人，
--           moved_admin_user_id = 被放出并解除关联的旧电脑账号（没有则空；留档用，账号不再归任何人）
--   UNBIND：from_user_id = to_user_id = 被解除微信的人，removed_identity_ids = 删掉的微信身份
ALTER TABLE farm.person_claim_events DROP CONSTRAINT IF EXISTS person_claim_events_outcome_check;
ALTER TABLE farm.person_claim_events ADD CONSTRAINT person_claim_events_outcome_check
  CHECK (outcome IN ('CLAIM', 'REBIND', 'MERGE', 'RETIRE', 'UNBIND'));

-- ── 内部：当前人是平台超级管理员（进入公司操作；按关联电脑账号的在任角色判定，不信会话里的开关） ─────────
CREATE OR REPLACE FUNCTION farm.current_actor_is_platform_super_admin()
RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (
    SELECT 1 FROM farm.business_users b
    JOIN iam.user_roles ur ON ur.user_id = b.linked_admin_user_id
    JOIN iam.roles r ON r.role_id = ur.role_id
    WHERE b.user_id = farm.actor() AND b.status = 'ACTIVE'
      AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
$$;
ALTER FUNCTION farm.current_actor_is_platform_super_admin() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_actor_is_platform_super_admin() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_actor_is_platform_super_admin() TO huahai_owner;

-- ── 内部：当前人能不能管人（公司超级管理员 / 进入公司的平台超管，或本公司在用的场长） ─────────
-- 场长 = 在用成员关系、职责 MANAGER（没有有效任命的 COMPANY_ADMIN 职责按场长算，同 effective_permissions）。
-- 只是“能不能调用”的门槛；“本基地 / 能管谁”由 Python 闸门 member_authority 在同一事务内判定。
CREATE OR REPLACE FUNCTION farm.current_actor_can_manage_members()
RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT farm.company() IS NOT NULL AND farm.actor() IS NOT NULL AND (
    farm.current_actor_is_company_permission_owner()
    OR EXISTS (
      SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b ON b.user_id = m.user_id
      WHERE m.organization_id = farm.company() AND m.user_id = farm.actor() AND m.status = 'ACTIVE'
        AND b.status = 'ACTIVE' AND m.role_code IN ('MANAGER', 'COMPANY_ADMIN')))
$$;
ALTER FUNCTION farm.current_actor_can_manage_members() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.current_actor_can_manage_members() FROM PUBLIC;

-- ── 内部：这个人在所有公司都已停用（号码可以让给新的人，设计 §5.9 / §12-15） ─────────────────
-- 人仍 ACTIVE、至少有一条成员关系且全部不是 ACTIVE、在任何公司都没有有效超管任命（微信侧 / iam 侧），
-- 关联的电脑账号只能是成员影子账号（旧后台账号一律不算，宁可冲突也不清掉）。
CREATE OR REPLACE FUNCTION farm.person_fully_stopped(p_user uuid)
RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (
    SELECT 1 FROM farm.business_users b
    WHERE b.user_id = p_user AND b.status = 'ACTIVE'
      AND EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = b.user_id)
      AND NOT EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = b.user_id AND m.status = 'ACTIVE')
      AND NOT EXISTS (SELECT 1 FROM farm.company_permission_owners p WHERE p.user_id = b.user_id AND p.state = 'ACTIVE')
      AND (b.linked_admin_user_id IS NULL OR (
        iam.is_member_shadow_account(b.linked_admin_user_id)
        AND NOT EXISTS (SELECT 1 FROM iam.company_permission_owners o
                        WHERE o.user_id = b.linked_admin_user_id AND o.state = 'ACTIVE'))))
$$;
ALTER FUNCTION farm.person_fully_stopped(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.person_fully_stopped(uuid) FROM PUBLIC;

-- ── 内部：添加人员时手机号的判定（规则见计划“添加人员时手机号已存在”表） ───────────────────
--   NEW          没有这个手机号的人
--   ACTIVE_HERE  本公司已有在用成员关系（人也在用）
--   STOPPED      本公司有停用的成员关系，或这个人在所有公司都已停用 / 人已停用；
--                can_be_new_person = 他在所有公司都已停用（farm.person_fully_stopped：没有在用成员关系、没有有效超管任命、
--                没有关联旧后台账号；否则号码仍被在用的人占着，只能恢复）
--   SAME_PERSON  本公司没有成员关系，且他在别家公司在用（或从没加入过任何公司）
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

-- 添加人员前的只读判定（公司超级管理员 / 平台超管进入公司 / 在用场长；其他会话 SCOPE_FORBIDDEN，防止任意会话探号）
CREATE OR REPLACE FUNCTION farm.member_phone_check(p_phone text)
RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  RETURN farm.member_phone_outcome(farm.company(), p_phone);
END
$$;
ALTER FUNCTION farm.member_phone_check(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.member_phone_check(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.member_phone_check(text) TO huahai_farm_runtime;

-- ── 内部：电脑登录手机号放出（“是另一个人” / RETIRE） ─────────────────────────────────
-- 删该账号的手机号身份；短信账号的登录名 sms_<旧摘要> 改为 released_<账号编号>（旧号再也登录不到这个账号，
-- 新的人用这个号短信登录时可按需建自己的影子账号）；作废该账号全部电脑会话。
CREATE OR REPLACE FUNCTION admin_rpc.release_shadow_phone(p_admin uuid)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF p_admin IS NULL THEN RETURN; END IF;
  -- 只放出成员影子账号的号码；旧后台账号（admin 等）的手机号身份与会话一律不动
  IF NOT iam.is_member_shadow_account(p_admin) THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER'; END IF;
  DELETE FROM iam.phone_identities i WHERE i.user_id = p_admin;
  UPDATE iam.admin_users u SET login_name = 'released_' || pg_catalog.replace(p_admin::text, '-', '')
  WHERE u.user_id = p_admin AND u.login_name::text ~ '^sms_[0-9a-f]{64}$';
  PERFORM admin_rpc.revoke_user_sessions(p_admin, pg_catalog.clock_timestamp());
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
  VALUES (gen_random_uuid(), p_admin::text, 'iam.phone_identity.release', p_admin::text, 'RECORDED',
          'PHONE_RELEASED_TO_NEW_PERSON');
END
$$;
ALTER FUNCTION admin_rpc.release_shadow_phone(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.release_shadow_phone(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.release_shadow_phone(uuid) TO huahai_owner;

-- ── 内部：清掉一个人的号码（历史全留，人仍在用，之后可凭新手机号恢复） ───────────────────────
-- 清 phone / phone_verified_at，删全部微信身份、作废全部小程序会话，放出电脑登录手机号；写一行认领记录。
-- 同时清 linked_admin_user_id：放出后的旧账号（released_…）不再是成员影子账号，留着关联会让这个人
-- 恢复并补新号后电脑登录被拒（ensure_member_shadow_account 对“已关联但不是影子账号”返回空），
-- 名单里也会被当成“关联旧后台账号”、再停用时也不能再让号。清掉后下次用新号短信 / 扫码登录电脑按需另建影子账号；
-- 旧账号 id 记在认领记录 moved_admin_user_id 里。先放出再清关联（release_shadow_phone 要按关联认出影子账号）。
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

-- ── 添加人员（按手机号；职责 / 范围 / 越界由 Python 闸门先查，范围行由调用方随后整体替换） ─────────
-- 返回 {membership_id, user_id, outcome}，outcome：CREATED / ADDED_EXISTING / RESTORED / NEW_PERSON。
-- 拒绝：COMPANY_ADMIN → SUPER_ADMIN_ROLE_RESERVED；ACTIVE_HERE → PHONE_ACTIVE_HERE；
--   STOPPED 未选择 → PHONE_STOPPED_CHOICE_REQUIRED；对方别家在用却选 NEW_PERSON → NEW_PERSON_NOT_ALLOWED。
--   旧主人从没在本公司待过、却由场长选 NEW_PERSON → NEW_PERSON_SUPER_ADMIN_ONLY（用户决定 6）。
-- RESTORE：本公司有关系则恢复它（按本次填的职责与范围方式，用户决定 1），没有则加入；人已停用的一并恢复。
-- NEW_PERSON：先清掉旧人的号码（release_person_phone，历史全留）再新建一个人。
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
     OR p_role IS NULL OR p_role NOT IN ('MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER')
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

-- ── 恢复时补手机号（§5.9 最后一行：原号码已让给新的人，恢复必须同时填一个新号） ─────────────────
-- 目标须是当前公司的成员、不是自己、所属的人当前没有手机号；新号按添加人员同一判定，只接受 NEW，
-- 否则 PHONE_BELONGS_TO_OTHER。写入的号码未验证（本人下次用它验证时认领回自己）。“本基地”由 Python 闸门先查。
CREATE OR REPLACE FUNCTION farm.restore_member_phone(p_membership uuid, p_phone text)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  target uuid;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT m.user_id INTO target FROM farm.company_memberships m
  WHERE m.organization_id = farm.company() AND m.membership_id = p_membership;
  IF target IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF target = farm.actor() THEN RAISE EXCEPTION 'HUAI_REASON:CANNOT_CHANGE_SELF'; END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || p_phone, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = target OR b.phone = p_phone ORDER BY b.user_id FOR UPDATE;
  IF EXISTS (SELECT 1 FROM farm.business_users b WHERE b.user_id = target AND b.phone IS NOT NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF farm.member_phone_outcome(farm.company(), p_phone) ->> 'outcome' <> 'NEW' THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
  END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', target::text, true);
  UPDATE farm.business_users b SET phone = p_phone, phone_verified_at = NULL, version = b.version + 1
  WHERE b.user_id = target;
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
END
$$;
ALTER FUNCTION farm.restore_member_phone(uuid, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.restore_member_phone(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.restore_member_phone(uuid, text) TO huahai_farm_runtime;

-- ── 解除微信绑定（手机丢了） ─────────────────────────────────────────────────────
-- 目标须是当前公司的成员、不是自己；删该人全部微信身份、作废其全部小程序会话；不动手机号与电脑登录。
-- 本来没绑 → removed=0（幂等）。“本基地”由 Python 闸门先查。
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

-- ── 人员名单用：本公司成员是否绑着微信、是否关联旧后台账号（非成员影子账号）、
--    手机号是否已让给新的人（曾选“是另一个人”/ RETIRE 且现在没有手机号 → 恢复时要补新号） ─────────
CREATE OR REPLACE FUNCTION farm.company_member_identity_flags()
RETURNS TABLE(user_id uuid, wechat_bound boolean, legacy_admin boolean, phone_released boolean)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  -- 读别人的微信身份与认领记录依赖属主能绕过行级策略（同 012）；做不到就拒绝，不返回看不全的结果
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  -- 只给能管人的会话（公司超管 / 进入公司的平台超管 / 在用场长；与 members.read 同一批人）
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  RETURN QUERY
  SELECT m.user_id,
         EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = m.user_id),
         b.linked_admin_user_id IS NOT NULL AND NOT iam.is_member_shadow_account(b.linked_admin_user_id),
         b.phone IS NULL AND EXISTS (SELECT 1 FROM farm.person_claim_events e
                                     WHERE e.from_user_id = m.user_id AND e.outcome = 'RETIRE')
  FROM farm.company_memberships m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.organization_id = farm.company();
END
$$;
ALTER FUNCTION farm.company_member_identity_flags() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_member_identity_flags() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_member_identity_flags() TO huahai_farm_runtime;

-- ── 认领判定（012 原文，新增 RETIRE；其余分支不变） ─────────────────────────────────
--   RETIRE   对方在用，但在所有公司都已停用（farm.person_fully_stopped）→ 清掉对方号码，当前人按 NEW 处理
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

-- 认领执行（012 原文，新增 RETIRE：清掉对方号码后按 NEW 返回当前人，由调用方继续写手机号）
CREATE OR REPLACE FUNCTION farm.claim_person_by_phone(target text)
RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id uuid := farm.actor();
  previous_company text := pg_catalog.current_setting('farm.organization_id', true);
  other farm.business_users%ROWTYPE;
  outcome text;
  moved farm.wechat_identities[];
  removed uuid[];
  moved_memberships uuid[] := ARRAY[]::uuid[];
  membership record;
BEGIN
  -- 读别人的行依赖属主能绕过行级策略（见 012 文件头）；做不到就拒绝，不在看不全时判定
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF me_id IS NULL OR target IS NULL OR target !~ '^\+861[3-9][0-9]{9}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 短信证明：当前人刚用过（已消费）这个号码的验证码
  IF NOT EXISTS (
    SELECT 1 FROM farm.phone_bind_challenges c
    WHERE c.user_id = me_id AND c.phone = target AND c.consumed_at IS NOT NULL
      AND c.consumed_at >= pg_catalog.transaction_timestamp() - interval '2 minutes') THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_PROOF_REQUIRED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || target, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = me_id OR b.phone = target ORDER BY b.user_id FOR UPDATE;

  outcome := farm.phone_claim_outcome(target);
  IF outcome = 'NEW' THEN RETURN me_id; END IF;
  IF outcome NOT IN ('CLAIM', 'REBIND', 'MERGE', 'RETIRE') THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
  END IF;
  SELECT * INTO STRICT other FROM farm.business_users b WHERE b.phone = target AND b.user_id <> me_id;

  IF outcome = 'RETIRE' THEN
    -- 旧主人在所有公司都已停用：清掉他的号码（历史全留），当前人按新号码处理
    PERFORM farm.release_person_phone(other.user_id, me_id, 'RETIRE');
    RETURN me_id;
  END IF;

  IF outcome IN ('CLAIM', 'REBIND') THEN
    -- 当前人（空白）：取出微信身份后删除（身份行策略只允许写本人行，故先删后以对方身份插入）、作废会话、退役
    SELECT coalesce(pg_catalog.array_agg(w), ARRAY[]::farm.wechat_identities[]) INTO moved
    FROM farm.wechat_identities w WHERE w.user_id = me_id;
    IF pg_catalog.cardinality(moved) = 0 THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER'; END IF;
    DELETE FROM farm.wechat_identities w WHERE w.user_id = me_id;
    UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = me_id AND s.revoked_at IS NULL;
    UPDATE farm.business_users b SET status = 'DISABLED', phone = NULL, version = b.version + 1
    WHERE b.user_id = me_id;

    -- 对方：一个人同一时间只绑一个微信——删原有微信身份、作废全部会话，挂上当前微信，记为已验证
    PERFORM pg_catalog.set_config('farm.actor_id', other.user_id::text, true);
    SELECT coalesce(pg_catalog.array_agg(w.identity_id ORDER BY w.identity_id), ARRAY[]::uuid[]) INTO removed
    FROM farm.wechat_identities w WHERE w.user_id = other.user_id;
    DELETE FROM farm.wechat_identities w WHERE w.user_id = other.user_id;
    UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = other.user_id AND s.revoked_at IS NULL;
    INSERT INTO farm.wechat_identities(identity_id, user_id, appid, openid, unionid, created_at, last_login_at)
    SELECT m.identity_id, other.user_id, m.appid, m.openid, m.unionid, m.created_at, m.last_login_at
    FROM pg_catalog.unnest(moved) m;
    UPDATE farm.business_users b SET phone_verified_at = now(), version = b.version + 1
    WHERE b.user_id = other.user_id;
    PERFORM pg_catalog.set_config('farm.actor_id', me_id::text, true);
    INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, moved_identity_ids, removed_identity_ids)
    VALUES (outcome, me_id, other.user_id,
      ARRAY(SELECT m.identity_id FROM pg_catalog.unnest(moved) m ORDER BY m.identity_id), removed);
    RETURN other.user_id;
  END IF;

  -- MERGE：对方（无历史的空壳）先退役并让出手机号、影子账号，再把成员关系逐家移给当前人
  PERFORM pg_catalog.set_config('farm.actor_id', other.user_id::text, true);
  UPDATE farm.business_users b SET status = 'DISABLED', phone = NULL, linked_admin_user_id = NULL,
    version = b.version + 1
  WHERE b.user_id = other.user_id;
  UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = other.user_id AND s.revoked_at IS NULL;
  FOR membership IN
    SELECT m.membership_id, m.organization_id FROM farm.company_memberships m
    WHERE m.user_id = other.user_id ORDER BY m.organization_id
  LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', membership.organization_id::text, true);
    -- 只改 user_id：成员表守卫触发器（只在 role_code / status 变化时触发）不经过
    UPDATE farm.company_memberships m SET user_id = me_id, version = m.version + 1
    WHERE m.membership_id = membership.membership_id;
    moved_memberships := moved_memberships || membership.membership_id;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
  PERFORM pg_catalog.set_config('farm.actor_id', me_id::text, true);
  UPDATE farm.business_users b SET phone = target, phone_verified_at = now(),
    linked_admin_user_id = coalesce(other.linked_admin_user_id, b.linked_admin_user_id), version = b.version + 1
  WHERE b.user_id = me_id;
  INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, moved_membership_ids, moved_admin_user_id)
  VALUES ('MERGE', other.user_id, me_id, moved_memberships, other.linked_admin_user_id);
  RETURN me_id;
END
$$;
ALTER FUNCTION farm.claim_person_by_phone(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.claim_person_by_phone(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.claim_person_by_phone(text) TO huahai_farm_runtime;

-- ── 内部：换号后同步电脑登录（手机号身份 + 短信登录名），作废该账号电脑会话 ─────────────────
-- 新号的手机号身份 / 登录名已属别的账号 → PHONE_IDENTITY_CONFLICT（整个事务回滚，号码不变）。
-- 只有登录名恰为 sms_<64 位十六进制> 的短信账号才改登录名；旧后台账号（admin 等）只改手机号身份。
CREATE OR REPLACE FUNCTION admin_rpc.sync_shadow_phone(p_admin uuid, p_phone_hash text)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  old_hash text;
  login text;
BEGIN
  IF p_admin IS NULL OR p_phone_hash IS NULL OR p_phone_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 小程序的短信证明只能改成员影子账号；旧后台账号的手机号身份只能在电脑上本人换
  IF NOT iam.is_member_shadow_account(p_admin) THEN RAISE EXCEPTION 'HUAI_REASON:LEGACY_ADMIN_PHONE'; END IF;
  IF EXISTS (SELECT 1 FROM iam.phone_identities i WHERE i.phone_hash = p_phone_hash AND i.user_id <> p_admin) THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_IDENTITY_CONFLICT';
  END IF;
  SELECT u.login_name::text INTO login FROM iam.admin_users u WHERE u.user_id = p_admin FOR UPDATE;
  IF login IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT i.phone_hash INTO old_hash FROM iam.phone_identities i WHERE i.user_id = p_admin;
  IF old_hash IS NULL THEN
    INSERT INTO iam.phone_identities(phone_hash, user_id, password_disabled) VALUES (p_phone_hash, p_admin, false);
  ELSIF old_hash <> p_phone_hash THEN
    UPDATE iam.phone_identities i SET phone_hash = p_phone_hash WHERE i.user_id = p_admin;
  END IF;
  IF login ~ '^sms_[0-9a-f]{64}$' AND login <> 'sms_' || p_phone_hash THEN
    IF EXISTS (SELECT 1 FROM iam.admin_users u
               WHERE pg_catalog.lower(u.login_name::text) = 'sms_' || p_phone_hash AND u.user_id <> p_admin) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_IDENTITY_CONFLICT';
    END IF;
    UPDATE iam.admin_users u SET login_name = 'sms_' || p_phone_hash WHERE u.user_id = p_admin;
  END IF;
  UPDATE iam.phone_challenges c SET consumed = true WHERE c.phone_hash IN (old_hash, p_phone_hash);
  PERFORM admin_rpc.revoke_user_sessions(p_admin, pg_catalog.clock_timestamp());
  INSERT INTO iam.phone_auth_audit(user_id, action) VALUES (p_admin, 'PHONE_CHANGED');
  RETURN jsonb_build_object('admin_user_id', p_admin);
END
$$;
ALTER FUNCTION admin_rpc.sync_shadow_phone(uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sync_shadow_phone(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sync_shadow_phone(uuid, text) TO huahai_owner;

-- ── 小程序本人换手机号 ───────────────────────────────────────────────────────────
-- 操作人 = farm.actor()；短信证明同 claim_person_by_phone（本人 2 分钟内用过 p_phone 的验证码）。
-- 关联了旧后台账号（非成员影子账号）的人不在小程序换号 → LEGACY_ADMIN_PHONE（不动该账号的手机号身份）。
-- 按 §5.7“不是空白时”表：NEW → 直接改；MERGE（对方是无历史的预建空壳）→ 合并；RETIRE（对方全部停用）→ 清掉对方号码后改；
-- CLAIM / REBIND / CONFLICT → PHONE_BELONGS_TO_OTHER。改 phone / phone_verified_at；关联了电脑账号时同步电脑登录
-- （p_phone_hash 只由 Python huahai_iot_admin.phone_auth 计算，摘要密钥不进库）。返回 {outcome}。
CREATE OR REPLACE FUNCTION farm.change_own_phone(p_phone text, p_phone_hash text)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id uuid := farm.actor();
  me farm.business_users%ROWTYPE;
  outcome text;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF me_id IS NULL OR p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$'
     OR p_phone_hash IS NULL OR p_phone_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM farm.phone_bind_challenges c
    WHERE c.user_id = me_id AND c.phone = p_phone AND c.consumed_at IS NOT NULL
      AND c.consumed_at >= pg_catalog.transaction_timestamp() - interval '2 minutes') THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_PROOF_REQUIRED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || p_phone, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = me_id OR b.phone = p_phone ORDER BY b.user_id FOR UPDATE;
  SELECT * INTO me FROM farm.business_users b WHERE b.user_id = me_id;
  IF NOT FOUND OR me.status <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_REQUIRED'; END IF;
  IF me.linked_admin_user_id IS NOT NULL AND NOT iam.is_member_shadow_account(me.linked_admin_user_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:LEGACY_ADMIN_PHONE';  -- 关联旧后台账号的人到电脑后台“我的账号”里换
  END IF;

  IF me.phone IS NOT DISTINCT FROM p_phone THEN
    outcome := 'UNCHANGED';
  ELSE
    outcome := farm.phone_claim_outcome(p_phone);
    IF outcome NOT IN ('NEW', 'MERGE', 'RETIRE') THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
    END IF;
    IF outcome IN ('MERGE', 'RETIRE') THEN
      PERFORM farm.claim_person_by_phone(p_phone);
    END IF;
  END IF;
  UPDATE farm.business_users b SET phone = p_phone, phone_verified_at = now(), version = b.version + 1
  WHERE b.user_id = me_id;
  SELECT * INTO me FROM farm.business_users b WHERE b.user_id = me_id;
  IF me.linked_admin_user_id IS NOT NULL THEN
    PERFORM admin_rpc.sync_shadow_phone(me.linked_admin_user_id, p_phone_hash);
  END IF;
  RETURN jsonb_build_object('outcome', outcome);
END
$$;
ALTER FUNCTION farm.change_own_phone(text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.change_own_phone(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.change_own_phone(text, text) TO huahai_farm_runtime;

-- ── 姓名同步到成员影子账号（小程序首登 / 认领 / 换绑 / 合并用微信昵称作姓名时，电脑上显示同一个名字） ─────
-- 只改成员影子账号（iam.is_member_shadow_account）；旧后台账号的显示名不动。
CREATE OR REPLACE FUNCTION admin_rpc.sync_shadow_display_name(p_admin uuid, p_name text)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF p_admin IS NULL OR p_name IS NULL OR pg_catalog.btrim(p_name) = '' THEN RETURN; END IF;
  IF NOT iam.is_member_shadow_account(p_admin) THEN RETURN; END IF;
  UPDATE iam.admin_users u SET display_name = pg_catalog.btrim(p_name)
  WHERE u.user_id = p_admin AND u.display_name IS DISTINCT FROM pg_catalog.btrim(p_name);
END
$$;
ALTER FUNCTION admin_rpc.sync_shadow_display_name(uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sync_shadow_display_name(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sync_shadow_display_name(uuid, text) TO huahai_owner;

-- 小程序入口：只能同步本人，或本事务里刚由本人认领 / 换绑到的那个人（person_claim_events 本事务的记录）
CREATE OR REPLACE FUNCTION farm.sync_shadow_display_name(p_user uuid)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  person farm.business_users%ROWTYPE;
BEGIN
  IF p_user IS NULL OR farm.actor() IS NULL THEN RETURN; END IF;
  IF p_user <> farm.actor() AND NOT EXISTS (
    SELECT 1 FROM farm.person_claim_events e
    WHERE e.from_user_id = farm.actor() AND e.to_user_id = p_user AND e.outcome IN ('CLAIM', 'REBIND')
      AND e.created_at = pg_catalog.now()) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
  END IF;
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = p_user;
  IF person.linked_admin_user_id IS NOT NULL THEN
    PERFORM admin_rpc.sync_shadow_display_name(person.linked_admin_user_id, person.display_name);
  END IF;
END
$$;
ALTER FUNCTION farm.sync_shadow_display_name(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.sync_shadow_display_name(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.sync_shadow_display_name(uuid) TO huahai_farm_runtime;

-- ── 电脑本人换手机号（010 原文，只改 change_phone 分支三处，见文件头） ─────────────────────────
-- 1) 验证器挑战外包 iam.mfa_required()；2) 账号关联了人 → 同一事务改 farm.business_users.phone / phone_verified_at
--   （p->>'phone' 明文必填，Python 已核对其摘要等于验证码记录的摘要；新号已属别的人 → PHONE_BELONGS_TO_OTHER）；
-- 3) 短信账号登录名改为 sms_<新摘要>。注意：错误以 jsonb 返回（与原函数一致），已消费的验证码证明随本事务提交。
CREATE OR REPLACE FUNCTION admin_rpc.phone_identity(op text, p jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam', 'admin_rpc'
    AS $_$
DECLARE uid uuid; inv uuid; cr iam.change_requests%ROWTYPE; tok iam.phone_onboarding%ROWTYPE;
 direct_pending boolean:=false; before_mfa jsonb; activation_before jsonb; direct_command jsonb; ok boolean; proof uuid; rows jsonb; resolved jsonb; old_phone text; used_stepup text; actor uuid; cred iam.admin_mfa_credentials%ROWTYPE;
 linked_person uuid; new_phone text; login text;
BEGIN
 PERFORM pg_advisory_xact_lock(776428195);
 IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN jsonb_build_object('error','REQUEST_INVALID'); END IF;
 IF op IN ('begin','change_phone') THEN
 IF coalesce(p->>'proof_id','')!~'^[0-9a-f-]{36}$' THEN
 RETURN jsonb_build_object('error','PHONE_PROOF_REQUIRED'); END IF;
 UPDATE iam.phone_proofs SET consumed=true WHERE proof_id=(p->>'proof_id')::uuid
 AND NOT consumed AND expires_at>clock_timestamp() AND phone_hash=p->>'phone_hash'
 AND purpose=CASE WHEN op='begin' THEN 'LOGIN' ELSE 'CHANGE_PHONE' END
 AND (op='change_phone' OR browser_hash=p->>'browser_hash') RETURNING proof_id INTO proof;
 IF proof IS NULL THEN RETURN jsonb_build_object('error','PHONE_PROOF_REQUIRED'); END IF;
 END IF;
 IF op='lookup' THEN
 actor:=iam.require_capability('iam.user.create');
 IF actor<>(p->>'actor_id')::uuid THEN RETURN jsonb_build_object('error','ROLE_FORBIDDEN'); END IF;
 SELECT user_id INTO uid FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash';
 RETURN jsonb_build_object('user_id',uid,'organization_id',(SELECT c.organization_id FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid ORDER BY i.expires_at DESC LIMIT 1));
 END IF;
 IF op='change_phone' THEN
 resolved:=admin_rpc.resolve_session(p->>'session_hash',clock_timestamp());
 uid:=(resolved->'user'->>'user_id')::uuid;
 IF resolved->>'state' IS DISTINCT FROM 'ACTIVE' OR uid IS NULL OR uid IS DISTINCT FROM (p->>'user_id')::uuid THEN
 RETURN jsonb_build_object('error','AUTH_SESSION_REQUIRED'); END IF;
 -- 019：验证器只在全局开关要求时才要（iam.mfa_required()，默认不要求）
 IF iam.mfa_required() AND (coalesce(resolved->'user'->>'mfa_status'='ENROLLED',false) OR EXISTS(SELECT 1 FROM iam.user_roles ur
 JOIN iam.roles rr USING(role_id) WHERE ur.user_id=uid AND ur.valid_from<=clock_timestamp()
 AND (ur.valid_until IS NULL OR ur.valid_until>clock_timestamp())
 AND rr.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR')))
 THEN
 IF NOT EXISTS(SELECT 1 FROM iam.mfa_challenges WHERE challenge_hash=p->>'mfa_challenge_hash'
 AND user_id=uid AND consumed_at IS NOT NULL AND consumed_at>=clock_timestamp()-interval '60 seconds'
 AND expires_at>clock_timestamp()) THEN RETURN jsonb_build_object('error','AUTH_MFA_REQUIRED'); END IF;
 INSERT INTO iam.phone_used_stepups VALUES(p->>'mfa_challenge_hash') ON CONFLICT DO NOTHING
 RETURNING challenge_hash INTO used_stepup;
 IF used_stepup IS NULL THEN RETURN jsonb_build_object('error','AUTH_MFA_REQUIRED'); END IF;
 END IF;
 IF EXISTS(SELECT 1 FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash' AND user_id<>uid) THEN
 RETURN jsonb_build_object('error','PHONE_IDENTITY_CONFLICT'); END IF;
 -- 019：先查短信登录名冲突（之后的写入不会因它半途返回）
 SELECT u.login_name::text INTO login FROM iam.admin_users u WHERE u.user_id=uid;
 IF login~'^sms_[0-9a-f]{64}$' AND login<>'sms_'||(p->>'phone_hash') AND EXISTS(SELECT 1 FROM iam.admin_users u
  WHERE pg_catalog.lower(u.login_name::text)='sms_'||(p->>'phone_hash') AND u.user_id<>uid) THEN
 RETURN jsonb_build_object('error','PHONE_IDENTITY_CONFLICT'); END IF;
 -- 019：账号关联了人 → 同一事务改农事手机号（明文由上游按已核对的摘要匹配后传入）；新号已属别的人则拒绝
 SELECT b.user_id INTO linked_person FROM farm.business_users b WHERE b.linked_admin_user_id=uid;
 IF linked_person IS NOT NULL THEN
 new_phone:=p->>'phone';
 IF new_phone IS NULL OR new_phone!~'^\+861[3-9][0-9]{9}$' THEN RETURN jsonb_build_object('error','PHONE_REQUIRED'); END IF;
 PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:'||new_phone,0));
 IF EXISTS(SELECT 1 FROM farm.business_users b WHERE b.phone=new_phone AND b.user_id<>linked_person) THEN
 RETURN jsonb_build_object('error','PHONE_BELONGS_TO_OTHER'); END IF;
 UPDATE farm.business_users b SET phone=new_phone,phone_verified_at=now(),version=b.version+1 WHERE b.user_id=linked_person;
 END IF;
 -- 019：短信账号登录名跟着换成 sms_<新摘要>（旧号不能再登录；冲突已在前面查过）
 IF login~'^sms_[0-9a-f]{64}$' AND login<>'sms_'||(p->>'phone_hash') THEN
 UPDATE iam.admin_users u SET login_name='sms_'||(p->>'phone_hash') WHERE u.user_id=uid;
 END IF;
 SELECT phone_hash INTO old_phone FROM iam.phone_identities WHERE user_id=uid;
 IF old_phone IS NULL THEN
 INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(p->>'phone_hash',uid,false);
 ELSE UPDATE iam.phone_identities SET phone_hash=p->>'phone_hash' WHERE user_id=uid; END IF;
 UPDATE iam.phone_onboarding SET consumed=true WHERE user_id=uid;
 UPDATE iam.phone_challenges SET consumed=true WHERE phone_hash IN (old_phone,p->>'phone_hash');
 PERFORM admin_rpc.revoke_user_sessions(uid,clock_timestamp());
 INSERT INTO iam.phone_auth_audit(user_id,action) VALUES(uid,'PHONE_CHANGED');
 RETURN '{}'::jsonb;
 END IF;
 IF op='invite' THEN
 actor:=iam.require_capability('iam.user.create');
 IF actor<>(p->>'actor_id')::uuid THEN RETURN jsonb_build_object('error','ROLE_FORBIDDEN'); END IF;
 uid:=(p->>'user_id')::uuid;
 SELECT * INTO cr FROM iam.change_requests WHERE request_id=(p->>'change_request_id')::uuid;
 IF cr.request_id IS NULL OR cr.created_by<>actor OR cr.object_id<>uid::text
 OR cr.organization_id IS DISTINCT FROM (p->>'organization_id')::uuid THEN
 RETURN jsonb_build_object('error','INVITATION_CHANGE_INVALID'); END IF;
 IF EXISTS(SELECT 1 FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid AND c.organization_id IS DISTINCT FROM cr.organization_id) THEN RETURN jsonb_build_object('error','PHONE_PLATFORM_REVIEW_REQUIRED'); END IF;
 INSERT INTO iam.phone_identities(phone_hash,user_id) VALUES(p->>'phone_hash',uid) ON CONFLICT DO NOTHING;
 IF NOT EXISTS(SELECT 1 FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash' AND user_id=uid) THEN
 RETURN jsonb_build_object('error','PHONE_IDENTITY_CONFLICT'); END IF;
 INSERT INTO iam.phone_invitations(phone_hash,user_id,change_request_id,expires_at)
 VALUES(p->>'phone_hash',uid,cr.request_id,to_timestamp((p->>'expires_at')::double precision))
 ON CONFLICT(change_request_id) DO UPDATE SET change_request_id=EXCLUDED.change_request_id
 RETURNING invitation_id INTO inv;
 RETURN jsonb_build_object('invitation_id',inv,'user_id',uid,'change_request_id',cr.request_id,
  'authorization_mode',CASE WHEN iam.admin_can_self_approve(actor) THEN 'AFTER_PHONE_VERIFICATION' ELSE 'APPROVAL_REQUIRED' END);
 ELSIF op='begin' THEN
 SELECT user_id INTO uid FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash';
 IF uid IS NULL THEN RETURN jsonb_build_object('error','PHONE_NOT_AUTHORIZED'); END IF;
 INSERT INTO iam.phone_onboarding(token_hash,browser_hash,user_id)
 VALUES(p->>'token_hash',p->>'browser_hash',uid);
 RETURN jsonb_build_object('user_id',uid,'status','ONBOARDING_REQUIRED');
 END IF;
 SELECT * INTO tok FROM iam.phone_onboarding WHERE token_hash=p->>'token_hash'
 AND browser_hash=p->>'browser_hash' AND NOT consumed AND expires_at>clock_timestamp() FOR UPDATE;
 IF tok.token_hash IS NULL THEN RETURN jsonb_build_object('error','ONBOARDING_EXPIRED'); END IF;
 uid:=tok.user_id;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=uid AND status IN ('PENDING','ACTIVE')) THEN
 RETURN jsonb_build_object('error','PHONE_ACCOUNT_UNAVAILABLE'); END IF;
 IF op='accept' THEN
 UPDATE iam.phone_invitations SET accepted_at=coalesce(accepted_at,clock_timestamp())
 WHERE invitation_id=(p->>'invitation_id')::uuid AND user_id=uid AND expires_at>clock_timestamp()
 AND EXISTS(SELECT 1 FROM iam.change_requests c WHERE c.request_id=change_request_id
 AND c.status NOT IN ('CANCELLED','EXPIRED','REJECTED','FAILED')) RETURNING invitation_id INTO inv;
 IF inv IS NULL THEN RETURN jsonb_build_object('error','INVITATION_UNAVAILABLE'); END IF;
 END IF;
 SELECT EXISTS(SELECT 1 FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id
 WHERE i.user_id=uid AND i.accepted_at IS NOT NULL AND c.status='APPLIED')
 OR EXISTS(SELECT 1 FROM iam.phone_identities WHERE user_id=uid AND NOT password_disabled) INTO ok;
 -- Only a proved phone holder may complete the named admin's frozen role intent.
 SELECT c.* INTO cr FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id
 WHERE i.user_id=uid AND i.accepted_at IS NOT NULL AND i.expires_at>clock_timestamp()
   AND c.status='DRAFT' AND c.expires_at>clock_timestamp()
   AND c.created_by=c.intended_applier_id AND iam.admin_can_self_approve(c.created_by)
 ORDER BY i.accepted_at DESC,i.invitation_id LIMIT 1;
 IF cr.request_id IS NOT NULL THEN
   direct_pending:=cr.payload->>'role_code' IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR')
     AND NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=uid AND (NOT iam.mfa_required() OR mfa_status='ENROLLED'));
   direct_command:=jsonb_build_object('actor_id',cr.created_by,'route_key','iam.phone.accept.direct',
     'request_hash',cr.payload_hash,'audit_event',jsonb_build_object('trace_id',gen_random_uuid(),
       'occurred_at',clock_timestamp(),'reason_code','NAMED_ADMIN_PHONE_ROLE_DIRECT',
       'organization_id',cr.organization_id));
   IF op='accept' AND NOT direct_pending THEN
     PERFORM admin_rpc.complete_named_admin_role_request(cr.request_id,transaction_timestamp(),direct_command);
     PERFORM admin_rpc.activate_named_admin_phone_user(uid,cr.request_id,direct_command);
     ok:=true;
   END IF;
 END IF;
 -- Existing IAM role application/activation remains the sole authority for account state.
 IF op IN ('mfa_start','mfa_pending','mfa_confirm','consume') AND NOT ok
   AND NOT (direct_pending AND op<>'consume') THEN
 RETURN jsonb_build_object('error','ONBOARDING_REQUIRED'); END IF;
 IF op IN ('accept','mfa_start','mfa_confirm') THEN
 INSERT INTO iam.phone_auth_audit(user_id,action) VALUES(uid,upper(op)); END IF;
 IF op='consume' THEN UPDATE iam.phone_onboarding SET consumed=true WHERE token_hash=tok.token_hash;
 ELSIF op IN ('mfa_start','mfa_pending','mfa_confirm') THEN
 SELECT * INTO cred FROM iam.admin_mfa_credentials WHERE user_id=uid AND revoked_at IS NULL FOR UPDATE;
 IF cred.confirmed_at IS NOT NULL THEN RETURN jsonb_build_object('error','MFA_ENROLLMENT_EXISTS'); END IF;
 IF op='mfa_start' THEN
 UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() WHERE credential_id=cred.credential_id;
 INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version)
 VALUES(uid,decode(p->>'ciphertext','hex'),p->>'key_version');
 RETURN '{}'::jsonb;
 ELSIF op='mfa_pending' THEN
 RETURN jsonb_build_object('ciphertext',encode(cred.secret_ciphertext,'hex'),'key_version',cred.key_version,
 'enrollment_id',cred.credential_id);
 ELSE
 UPDATE iam.phone_onboarding SET mfa_attempts=mfa_attempts+1 WHERE token_hash=tok.token_hash;
 IF tok.mfa_attempts>=5 OR p->>'counter' IS NULL OR cred.credential_id IS NULL
 OR cred.credential_id::text IS DISTINCT FROM p->>'enrollment_id' THEN
 RETURN jsonb_build_object('error','AUTH_MFA_CODE_INVALID'); END IF;
 UPDATE iam.admin_mfa_credentials SET confirmed_at=clock_timestamp(),last_accepted_counter=(p->>'counter')::bigint
 WHERE credential_id=cred.credential_id;
 IF direct_pending THEN before_mfa:=admin_rpc.named_admin_role_target(cr.request_id,false,false); END IF;
 UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=uid;
 PERFORM admin_rpc.revoke_user_sessions(uid,clock_timestamp());
 IF direct_pending THEN
   -- Rebind only the MFA change just proved in this transaction, never unrelated edits.
   PERFORM admin_rpc.rebind_named_admin_phone_mfa(cr.request_id,before_mfa);
   PERFORM admin_rpc.complete_named_admin_role_request(cr.request_id,transaction_timestamp(),direct_command);
   PERFORM admin_rpc.activate_named_admin_phone_user(uid,cr.request_id,direct_command);
   ok:=true; direct_pending:=false;
 END IF;
 END IF;
 ELSIF op NOT IN ('status','accept') THEN RAISE EXCEPTION 'unsupported identity operation';
 END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('invitation_id',i.invitation_id,
 'change_request_id',i.change_request_id,'accepted',i.accepted_at IS NOT NULL,'status',c.status)),'[]')
 INTO rows FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid;
 RETURN jsonb_build_object('user_id',uid,'authorized',ok,'invitations',rows,
   'pending_mfa_required',direct_pending,'mfa_enrollment_authorized',ok OR direct_pending);
END $_$;
ALTER FUNCTION admin_rpc.phone_identity(text,jsonb) OWNER TO huahai_admin_rpc_owner;

COMMIT;
