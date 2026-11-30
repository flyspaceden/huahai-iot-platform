-- 077：保险公司查看授权第 5 期——保险公司的大屏幕账号、保险公司停用即退出、列表剩余天数、提醒回写加固
--   （计划 docs/plans/INSURER_ACCESS_PHASE5_PLAN_20261129.md Task 1，设计 docs/plans/INSURER_ACCESS_DESIGN_20261128.md
--   §4、§7、§12.2 二和五）。
--
--   新表：
--   iam.insurer_display_accounts          保险公司办公室挂墙屏幕的账号登记：display_account_id、insurer_id（→ farm.insurers）、
--                                         admin_user_id（唯一 → iam.admin_users）、name（去空格后非空、≤32 字）、
--                                         status（ACTIVE / SUSPENDED）、created_by（建账号的平台超管的电脑账号）、
--                                         created_at / updated_at / version。不挂任何养殖公司、没有业务人员。
--                                         属主与授权照 iam.screen_accounts（022）：属主 huahai_admin_rpc_owner，REVOKE PUBLIC，
--                                         开启并强制行级安全，只有属主策略。
--   对应的电脑登录账号：iam.admin_users（登录名 / 密码摘要由平台超管设定，摘要须以 $argon2id$ 开头）+ 只有 VIEWER 角色；
--   不写公司范围、基地范围、iam.function_permission_sets，不建 farm.business_users、不写 linked_admin_user_id。
--   它能做什么由 admin_rpc.insurer_screen_identity 认出后在接口层拦截（只放行登录类与保险读接口）。
--
--   平台管理函数（属主 huahai_admin_rpc_owner，只授 huahai_admin_login，开头 admin_rpc.role_settings_actor()；
--   幂等和审计照 070 的 admin_rpc.insurer_*）：
--   admin_rpc.insurer_display_list(p_insurer)                          {items:[DisplayAccount]}
--   admin_rpc.insurer_display_create(p_insurer, p_name, p_login_name, p_password_hash, command_value)
--        登录名 ^[a-z0-9_]{4,32}$、不以 sms_ / released_ 开头（LOGIN_NAME_INVALID），与 iam.admin_users 现有登录名
--        不分大小写不重复（LOGIN_NAME_TAKEN）；保险公司停用中 → INSURER_SUSPENDED
--   admin_rpc.insurer_display_update(p_account, p_patch{name?, status?}, p_expected_version, command_value)
--        停用：电脑账号 DISABLED 并作废会话（SCREEN_ACCOUNT_CHANGED）；恢复：保险公司在用时电脑账号 ACTIVE，
--        保险公司停用中 → INSURER_SUSPENDED；只改名只改登记表名称、不动电脑账号（不掉线）
--   admin_rpc.insurer_display_set_password(p_account, p_password_hash, command_value)   改密码并作废会话（PASSWORD_CHANGED）
--   DisplayAccount = {display_account_id, insurer_id, name, login_name, status, last_login_at, version}
--   （last_login_at 取法同 022 iam.screen_account_item）。密码摘要每次计算都不同，不进幂等请求指纹。
--
--   农事侧：
--   farm.current_insurer_display() RETURNS jsonb   内部：farm.actor() 为空、farm.admin_id 是在用保险公司 ACTIVE 的大屏幕账号、
--                                         电脑账号 ACTIVE 时 {insurer_id, name, display_account_id, display_name}，否则 NULL。
--                                         属主 huahai_admin_rpc_owner（读本表），只授 huahai_owner（下面两个函数的属主）。
--   farm.insurer_display_view() RETURNS jsonb      {insurer:{insurer_id, name, insurer_member_id:null, alert_push:false},
--                                         units:[…]}，units 的形状和口径与 farm.insurer_visible_units()（072）完全相同；
--                                         不是大屏幕账号 → NULL。写法照 075 farm.insurer_preview。属主 huahai_owner，
--                                         只授 huahai_farm_runtime。
--   farm.insurer_oa_mark_unsubscribed(p_user) 内部：把这个人的服务号绑定 subscribed 改成 false、checked_at=now()。
--                                         属主 huahai_owner，不授给任何角色（只在 insurer_alert_finish 里调用）；它引用 076 的表，
--                                         076 回退的依赖守卫因此会在 077 还在时拒绝执行。
--
--   改写（CREATE OR REPLACE，原文逐字保留只加判断，签名、属主、授权都不变；回退恢复原文）：
--   admin_rpc.insurer_screen_identity（075）  原来人的账号那一路的返回加 kind:"PERSON"；不在那张表里时再认
--                                         iam.insurer_display_accounts：{kind:"DISPLAY", insurer:{insurer_id,name}|null,
--                                         display_name}，insurer 只在账号 ACTIVE、电脑账号 ACTIVE、保险公司 ACTIVE 时有值。
--   farm.insurer_can_read_unit（075）        认人条件再加一支：farm.actor() 为空且 farm.admin_id 是这家保险公司
--                                         （farm.insurer_id）在用的大屏幕账号、电脑账号在用。
--   admin_rpc.insurer_update（070）          ACTIVE → SUSPENDED：作废全部在用人员的小程序会话和电脑会话（074 的
--                                         farm.insurer_person_stop_sessions，再按 iam.insurer_screen_accounts 登记的电脑账号
--                                         补作废一次）、全部 ACTIVE 大屏幕账号的电脑账号改 DISABLED
--                                         并作废会话（INSURER_SUSPENDED）；SUSPENDED → ACTIVE：ACTIVE 大屏幕账号的电脑账号
--                                         从 DISABLED 改回 ACTIVE（人的会话不恢复，重新登录即可）。
--   admin_rpc.insurer_json（070）            Insurer 多 next_expiry_in_days：与 next_expiry 同一条授权，算法同
--                                         Grant.expires_in_days（结束日 − 今天，北京时间）；insurer_list / insurer_create /
--                                         insurer_update 的返回因此都带它（insurer_list 本身不改）。
--   farm.insurer_alert_finish（076 最终版）   p_status 多接受 FAILED_FINAL：存成 FAILED、next_attempt_at=NULL（不再取到）；
--                                         p_reason='WECHAT_43004'（已取消关注）时回写这个人的服务号绑定 subscribed=false。
--
--   通用账号管理不能改保险公司管的电脑账号（改名包一层，原函数改名为 <名字>_before_077、原文与属主不变，
--   只收回 huahai_admin_login 的执行权；同名同签名的新函数属主、授权同原函数）：
--   admin_rpc.update_admin_user（改名、改状态）、create_user_role_change_request /
--   create_user_access_change_request（申请改角色、范围）、apply_user_role_change_request（应用改角色和收回角色 / 换范围申请，目标取自申请单）、
--   set_function_permissions（功能权限）——目标账号登记在 iam.insurer_screen_accounts（075，人的账号）或
--   iam.insurer_display_accounts（大屏幕账号）→ INSURER_MANAGED_ACCOUNT（后台 409，提示到“保险公司”页管理）。
--   admin_rpc.page_admin_users（列表）不改，照常显示。判断用内部函数 admin_rpc.insurer_managed_account(uuid)
--   （属主 huahai_admin_rpc_owner，只授 huahai_admin_data_rpc_owner）。
--
--   已核对：以上改写的函数在 076 之后没有迁移重定义过，都不在历史投影函数指纹契约清单里
--   （sql/postgresql/farm/150_history_projection.sql，073 重新批准的也是同一份清单）；不碰 farm.can_read_unit。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；不授 BYPASSRLS。
-- 依赖 016（role_settings_actor）、020（iam.login_record_revoke_sessions）、070、074（farm.insurer_person_stop_sessions）、
-- 075、076。只新增对象、不改已有数据，可重复执行。回退：sql/baseline/next/rollback/077_insurer_display_accounts_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：075、076 必须已执行（下面改写 076 的 farm.insurer_alert_finish；plpgsql 建函数时不校验被调对象，所以在这里先核）
DO $$
BEGIN
  IF to_regprocedure('farm.insurer_alert_finish(uuid,text,text,text)') IS NULL
     OR to_regclass('farm.insurer_channel_bindings') IS NULL THEN
    RAISE EXCEPTION '077 被拒绝：076 尚未执行，先执行 076' USING ERRCODE = '55000';
  END IF;
  -- 075 也必须已执行（下面改写 075 的 insurer_screen_identity，它读 iam.insurer_screen_accounts）
  IF to_regclass('iam.insurer_screen_accounts') IS NULL THEN
    RAISE EXCEPTION '077 被拒绝：075 尚未执行，先执行 075' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 表：保险公司的大屏幕账号 ───────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS iam.insurer_display_accounts (
  display_account_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  insurer_id uuid NOT NULL REFERENCES farm.insurers(insurer_id),
  admin_user_id uuid NOT NULL UNIQUE REFERENCES iam.admin_users(user_id),
  name text NOT NULL CHECK (btrim(name) <> '' AND char_length(name) <= 32),
  status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'SUSPENDED')),
  created_by uuid NOT NULL REFERENCES iam.admin_users(user_id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0)
);
ALTER TABLE iam.insurer_display_accounts OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON TABLE iam.insurer_display_accounts FROM PUBLIC;
ALTER TABLE iam.insurer_display_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.insurer_display_accounts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS insurer_display_accounts_rpc ON iam.insurer_display_accounts;
CREATE POLICY insurer_display_accounts_rpc ON iam.insurer_display_accounts
  TO huahai_admin_rpc_owner USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS insurer_display_accounts_insurer ON iam.insurer_display_accounts (insurer_id, created_at);

-- ── 内部：返回形状 ─────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION iam.insurer_display_item(a iam.insurer_display_accounts) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object(
    'display_account_id', a.display_account_id,
    'insurer_id', a.insurer_id,
    'name', a.name,
    'login_name', (SELECT u.login_name FROM iam.admin_users u WHERE u.user_id = a.admin_user_id),
    'status', a.status,
    'last_login_at', (SELECT max(r.occurred_at) FROM iam.admin_login_records r WHERE r.user_id = a.admin_user_id),
    'version', a.version)
$$;
ALTER FUNCTION iam.insurer_display_item(iam.insurer_display_accounts) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.insurer_display_item(iam.insurer_display_accounts) FROM PUBLIC;

-- ── 内部：当前电脑会话是不是在用的保险大屏幕账号（farm.admin_id 由运行时在核验电脑会话后写入） ─────────
CREATE OR REPLACE FUNCTION farm.current_insurer_display() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object('insurer_id', i.insurer_id, 'name', i.name,
                                       'display_account_id', d.display_account_id, 'display_name', d.name)
  FROM iam.insurer_display_accounts d
  JOIN iam.admin_users u ON u.user_id = d.admin_user_id
  JOIN farm.insurers i ON i.insurer_id = d.insurer_id
  WHERE farm.actor() IS NULL
    AND d.admin_user_id = nullif(pg_catalog.current_setting('farm.admin_id', true), '')::uuid
    AND d.status = 'ACTIVE' AND u.status = 'ACTIVE' AND i.status = 'ACTIVE'
$$;
ALTER FUNCTION farm.current_insurer_display() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_insurer_display() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_insurer_display() TO huahai_owner;

-- ── 内部：服务号返回“已取消关注”时回写保险人员的服务号绑定 ────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_oa_mark_unsubscribed(p_user uuid) RETURNS void
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  UPDATE farm.insurer_channel_bindings b SET subscribed = false, checked_at = now()
  WHERE b.user_id = p_user AND b.channel = 'WECHAT_OA'
$$;
ALTER FUNCTION farm.insurer_oa_mark_unsubscribed(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_oa_mark_unsubscribed(uuid) FROM PUBLIC;

-- ── 平台管理：大屏幕账号 ─────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_display_list(p_insurer uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF p_insurer IS NULL OR NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(iam.insurer_display_item(a) ORDER BY a.created_at, a.display_account_id)
    FROM iam.insurer_display_accounts a WHERE a.insurer_id = p_insurer), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_display_list(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_display_list(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_display_list(uuid) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_display_create(
    p_insurer uuid, p_name text, p_login_name text, p_password_hash text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_name text := btrim(coalesce(p_name, ''));
  key_hash character(64);
  cached jsonb;
  v_status text;
  viewer_role uuid;
  admin_id uuid;
  created iam.insurer_display_accounts%ROWTYPE;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_insurer IS NULL OR v_name = '' OR char_length(v_name) > 32
     OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF p_login_name IS NULL OR p_login_name !~ '^[a-z0-9_]{4,32}$'
     OR p_login_name LIKE 'sms\_%' OR p_login_name LIKE 'released\_%' THEN
    RAISE EXCEPTION 'HUAI_REASON:LOGIN_NAME_INVALID';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.display.create', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.display.create', key_hash,
    encode(public.digest(jsonb_build_object('insurer_id', p_insurer, 'name', v_name,
      'login_name', p_login_name)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 与停用保险公司（insurer_update 锁这一行）串行
  SELECT i.status INTO v_status FROM farm.insurers i WHERE i.insurer_id = p_insurer FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_status <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:INSURER_SUSPENDED'; END IF;
  IF EXISTS (SELECT 1 FROM iam.admin_users u WHERE lower(u.login_name::text) = p_login_name) THEN
    RAISE EXCEPTION 'HUAI_REASON:LOGIN_NAME_TAKEN';
  END IF;
  SELECT r.role_id INTO viewer_role FROM iam.roles r WHERE r.role_code = 'VIEWER' AND r.status = 'ACTIVE';
  IF viewer_role IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VIEWER_ROLE_MISSING'; END IF;

  BEGIN
    INSERT INTO iam.admin_users(login_name, display_name, password_hash, status)
    VALUES (p_login_name, v_name, p_password_hash, 'ACTIVE')
    RETURNING user_id INTO admin_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:LOGIN_NAME_TAKEN';
  END;
  INSERT INTO iam.user_roles(user_id, role_id, valid_from, granted_by) VALUES (admin_id, viewer_role, now(), actor);
  INSERT INTO iam.insurer_display_accounts(insurer_id, admin_user_id, name, created_by)
  VALUES (p_insurer, admin_id, v_name, actor)
  RETURNING * INTO created;
  result := iam.insurer_display_item(created);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.display.create', key_hash, command_value,
    'insurer_display_account', created.display_account_id, NULL, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.display.create', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_display_create(uuid, text, text, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_display_create(uuid, text, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_display_create(uuid, text, text, text, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_display_update(
    p_account uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  v_insurer uuid;
  v_insurer_status text;
  a iam.insurer_display_accounts%ROWTYPE;
  v_name text;
  v_status text;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_account IS NULL OR p_expected_version IS NULL OR jsonb_typeof(p_patch) IS DISTINCT FROM 'object'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_patch) k WHERE k NOT IN ('name', 'status'))
     OR (p_patch ? 'name' AND (jsonb_typeof(p_patch -> 'name') <> 'string' OR btrim(p_patch ->> 'name') = ''
                               OR char_length(btrim(p_patch ->> 'name')) > 32))
     OR (p_patch ? 'status' AND coalesce(p_patch ->> 'status', '') NOT IN ('ACTIVE', 'SUSPENDED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.display.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.display.update', key_hash,
    encode(public.digest(jsonb_build_object('display_account_id', p_account, 'patch', p_patch,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 先锁保险公司（与 insurer_update 同一顺序：保险公司 → 大屏幕账号），再锁账号
  SELECT x.insurer_id INTO v_insurer FROM iam.insurer_display_accounts x WHERE x.display_account_id = p_account;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT i.status INTO v_insurer_status FROM farm.insurers i WHERE i.insurer_id = v_insurer FOR SHARE;
  SELECT * INTO a FROM iam.insurer_display_accounts x WHERE x.display_account_id = p_account FOR UPDATE;
  IF a.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  v_name := CASE WHEN p_patch ? 'name' THEN btrim(p_patch ->> 'name') ELSE a.name END;
  v_status := coalesce(p_patch ->> 'status', a.status);
  IF p_patch ? 'status' AND v_status = 'ACTIVE' AND v_insurer_status IS DISTINCT FROM 'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_SUSPENDED';
  END IF;
  before_value := iam.insurer_display_item(a);

  UPDATE iam.insurer_display_accounts x
  SET name = v_name, status = v_status, version = x.version + 1, updated_at = now()
  WHERE x.display_account_id = a.display_account_id
  RETURNING * INTO a;
  -- 只改名不动电脑账号：iam.admin_users 每次 UPDATE 都由 admin_users_version_guard 让 version+1，
  -- resolve_session 见 user_version 不一致就以 USER_CHANGED 作废会话，在用的屏幕会掉线（连 display_name 也不同步）
  IF p_patch ? 'status' AND v_status = 'SUSPENDED' THEN
    UPDATE iam.admin_users u SET status = 'DISABLED' WHERE u.user_id = a.admin_user_id AND u.status <> 'DISABLED';
    PERFORM iam.login_record_revoke_sessions(a.admin_user_id, NULL, 'SCREEN_ACCOUNT_CHANGED');
  ELSIF p_patch ? 'status' AND v_status = 'ACTIVE' THEN
    UPDATE iam.admin_users u SET status = 'ACTIVE' WHERE u.user_id = a.admin_user_id AND u.status <> 'ACTIVE';
  END IF;
  result := iam.insurer_display_item(a);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.display.update', key_hash, command_value,
    'insurer_display_account', a.display_account_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.display.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_display_update(uuid, jsonb, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_display_update(uuid, jsonb, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_display_update(uuid, jsonb, bigint, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_display_set_password(
    p_account uuid, p_password_hash text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  a iam.insurer_display_accounts%ROWTYPE;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_account IS NULL OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.display.password', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.display.password', key_hash,
    encode(public.digest(jsonb_build_object('display_account_id', p_account)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO a FROM iam.insurer_display_accounts x WHERE x.display_account_id = p_account FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  UPDATE iam.admin_users u SET password_hash = p_password_hash, password_changed_at = now()
  WHERE u.user_id = a.admin_user_id;
  PERFORM iam.login_record_revoke_sessions(a.admin_user_id, NULL, 'PASSWORD_CHANGED');
  result := iam.insurer_display_item(a);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.display.password', key_hash, command_value,
    'insurer_display_account', a.display_account_id, NULL, result, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.display.password', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_display_set_password(uuid, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_display_set_password(uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_display_set_password(uuid, text, jsonb) TO huahai_admin_login;

-- ── 改写 075：电脑账号的保险身份（人的账号加 kind:"PERSON"，再认大屏幕账号） ───────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_screen_identity(p_admin_user uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce((
  SELECT pg_catalog.jsonb_build_object('kind', 'PERSON', 'insurer', (
    SELECT pg_catalog.jsonb_build_object('insurer_id', i.insurer_id, 'name', i.name)
    FROM farm.insurer_members m
    JOIN farm.insurers i ON i.insurer_id = m.insurer_id
    JOIN farm.business_users b ON b.user_id = m.user_id
    WHERE m.user_id = a.user_id AND m.status = 'ACTIVE' AND i.status = 'ACTIVE' AND b.status = 'ACTIVE'
    ORDER BY m.insurer_member_id
    LIMIT 1))
  FROM iam.insurer_screen_accounts a
  WHERE a.admin_user_id = p_admin_user
  ), (
  -- 077：保险公司的大屏幕账号
  SELECT pg_catalog.jsonb_build_object('kind', 'DISPLAY', 'display_name', d.name, 'insurer',
    CASE WHEN d.status = 'ACTIVE' AND u.status = 'ACTIVE' AND i.status = 'ACTIVE'
         THEN pg_catalog.jsonb_build_object('insurer_id', i.insurer_id, 'name', i.name) END)
  FROM iam.insurer_display_accounts d
  JOIN iam.admin_users u ON u.user_id = d.admin_user_id
  JOIN farm.insurers i ON i.insurer_id = d.insurer_id
  WHERE d.admin_user_id = p_admin_user))
$$;
ALTER FUNCTION admin_rpc.insurer_screen_identity(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_screen_identity(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_screen_identity(uuid) TO huahai_admin_login;

-- ── 改写 075：保险查看上下文能否读这个单元（认人条件加大屏幕账号一支） ─────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_can_read_unit(target uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (
    SELECT 1
    FROM farm.production_units u
    JOIN iot.stations s ON s.station_id = u.station_id AND s.organization_id = u.organization_id
     AND s.status = 'ACTIVE'
    JOIN iot.organizations o ON o.organization_id = u.organization_id
     AND o.status = 'ACTIVE' AND o.business_type = 'AQUACULTURE'
    JOIN farm.insurers i ON i.insurer_id = nullif(pg_catalog.current_setting('farm.insurer_id', true), '')::uuid
     AND i.status = 'ACTIVE'
    WHERE u.unit_id = target AND u.status = 'ACTIVE'
      AND (EXISTS (SELECT 1 FROM farm.insurer_grant_units gu
                   JOIN farm.insurer_grants g ON g.grant_id = gu.grant_id
                   WHERE gu.unit_id = u.unit_id AND g.insurer_id = i.insurer_id
                     AND g.organization_id = u.organization_id AND g.scope_mode = 'UNITS' AND g.status = 'ACTIVE'
                     AND g.valid_from <= now() AND now() < g.valid_until)
        OR EXISTS (SELECT 1 FROM farm.insurer_grant_stations gs
                   JOIN farm.insurer_grants g ON g.grant_id = gs.grant_id
                   WHERE gs.station_id = u.station_id AND g.insurer_id = i.insurer_id
                     AND g.organization_id = u.organization_id AND g.scope_mode = 'STATIONS' AND g.status = 'ACTIVE'
                     AND g.valid_from <= now() AND now() < g.valid_until))
      AND (EXISTS (SELECT 1 FROM farm.insurer_members m
                   WHERE m.insurer_id = i.insurer_id AND m.user_id = farm.actor() AND m.status = 'ACTIVE')
           OR (pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'
               AND nullif(pg_catalog.current_setting('farm.admin_id', true), '') IS NOT NULL)
           -- 077：这家保险公司在用的大屏幕账号（没有业务人员，按 farm.admin_id 认）
           OR (farm.actor() IS NULL
               AND (farm.current_insurer_display() ->> 'insurer_id')::uuid = i.insurer_id)))
$$;
ALTER FUNCTION farm.insurer_can_read_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_can_read_unit(uuid)
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

-- ── 大屏幕账号能看的单元（口径同 072 farm.insurer_visible_units，写法同 075 farm.insurer_preview） ─────────
CREATE OR REPLACE FUNCTION farm.insurer_display_view() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT (x.d ->> 'insurer_id')::uuid AS insurer_id, x.d ->> 'name' AS name
    FROM (SELECT farm.current_insurer_display() AS d) x
    WHERE x.d IS NOT NULL
  ), live AS (
    SELECT r.* FROM me CROSS JOIN LATERAL farm.insurer_grant_unit_rows(me.insurer_id) r
    WHERE r.valid_from <= now() AND now() < r.valid_until
  ), units AS (
    SELECT l.unit_id, l.organization_id, l.station_id, max(l.valid_until) AS valid_until,
      (SELECT pg_catalog.jsonb_agg(c.code ORDER BY c.ord)
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                         'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories))) AS categories
    FROM live l GROUP BY l.unit_id, l.organization_id, l.station_id
  )
  SELECT pg_catalog.jsonb_build_object(
    'insurer', pg_catalog.jsonb_build_object('insurer_id', me.insurer_id, 'name', me.name,
                                             'insurer_member_id', NULL, 'alert_push', false),
    'units', (
      SELECT coalesce(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
          'organization_id', o.organization_id, 'organization_name', o.name,
          'station_id', s.station_id, 'station_name', s.name,
          'unit_id', u.unit_id, 'name', u.name, 'code', u.code, 'unit_type', u.unit_type,
          'categories', x.categories,
          'valid_until', pg_catalog.to_char((x.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1, 'YYYY-MM-DD'))
        ORDER BY o.name, o.organization_id, s.name, s.station_id, u.name, u.unit_id), '[]'::jsonb)
      FROM units x
      JOIN farm.production_units u ON u.unit_id = x.unit_id
      JOIN iot.stations s ON s.station_id = x.station_id
      JOIN iot.organizations o ON o.organization_id = x.organization_id))
  FROM me
$$;
ALTER FUNCTION farm.insurer_display_view() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_display_view() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_display_view() TO huahai_farm_runtime;

-- ── 改写 070：Insurer 返回形状（多 next_expiry_in_days；列表、新建、修改返回同一份） ──────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_json(p_insurer uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'insurer_id', i.insurer_id, 'name', i.name, 'status', i.status, 'note', i.note, 'version', i.version,
    'member_count', (SELECT count(*) FROM farm.insurer_members m
                     WHERE m.insurer_id = i.insurer_id AND m.status = 'ACTIVE'),
    'grant_count', (SELECT count(*) FROM farm.insurer_grants g
                    WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()),
    'unit_count', (SELECT count(DISTINCT r.unit_id) FROM farm.insurer_grant_unit_rows(i.insurer_id) r
                   WHERE r.valid_until > now()),
    'next_expiry', (SELECT to_char(min((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1), 'YYYY-MM-DD')
                    FROM farm.insurer_grants g
                    WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()),
    -- 077：与 next_expiry 同一条授权；算法同 Grant.expires_in_days（结束日 − 今天，北京时间）
    'next_expiry_in_days', (SELECT min((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1)
                                   - (now() AT TIME ZONE 'Asia/Shanghai')::date
                            FROM farm.insurer_grants g
                            WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()))
  FROM farm.insurers i WHERE i.insurer_id = p_insurer
$$;
ALTER FUNCTION admin_rpc.insurer_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_json(uuid) FROM PUBLIC;

-- ── 改写 070：改保险公司（停用即退出、恢复后大屏幕账号能重新登录） ─────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_update(
    p_insurer_id uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.insurers%ROWTYPE;
  v_name text;
  v_note text;
  v_status text;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_insurer_id IS NULL OR p_expected_version IS NULL OR jsonb_typeof(p_patch) IS DISTINCT FROM 'object'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_patch) k WHERE k NOT IN ('name', 'note', 'status'))
     OR (p_patch ? 'name' AND (jsonb_typeof(p_patch -> 'name') <> 'string' OR btrim(p_patch ->> 'name') = ''))
     OR (p_patch ? 'note' AND jsonb_typeof(p_patch -> 'note') NOT IN ('string', 'null'))
     OR (p_patch ? 'status' AND coalesce(p_patch ->> 'status', '') NOT IN ('ACTIVE', 'SUSPENDED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.update', key_hash,
    encode(public.digest(jsonb_build_object('insurer_id', p_insurer_id, 'patch', p_patch,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.insurers i WHERE i.insurer_id = p_insurer_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  v_name := CASE WHEN p_patch ? 'name' THEN btrim(p_patch ->> 'name') ELSE item.name END;
  v_note := CASE WHEN p_patch ? 'note' THEN nullif(btrim(coalesce(p_patch ->> 'note', '')), '') ELSE item.note END;
  v_status := coalesce(p_patch ->> 'status', item.status);
  before_value := admin_rpc.insurer_json(p_insurer_id);

  BEGIN
    UPDATE farm.insurers i
    SET name = v_name, note = v_note, status = v_status, version = i.version + 1, updated_by = actor, updated_at = now()
    WHERE i.insurer_id = p_insurer_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_NAME_TAKEN';
  END;
  -- 077：停用 → 它的人（小程序会话和电脑会话）和大屏幕账号立即退出；恢复 → 大屏幕账号能重新登录（人的会话不恢复）
  IF item.status = 'ACTIVE' AND v_status = 'SUSPENDED' THEN
    PERFORM farm.insurer_person_stop_sessions(m.user_id) FROM farm.insurer_members m
    WHERE m.insurer_id = p_insurer_id AND m.status = 'ACTIVE' ORDER BY m.user_id;
    -- 登记过的保险电脑账号不再是影子账号时 stop_sessions 不管它：按登记再作废一次
    PERFORM iam.login_record_revoke_sessions(a.admin_user_id, NULL, 'INSURER_SUSPENDED')
    FROM iam.insurer_screen_accounts a JOIN farm.insurer_members m ON m.user_id = a.user_id
    WHERE m.insurer_id = p_insurer_id AND m.status = 'ACTIVE' ORDER BY a.admin_user_id;
    UPDATE iam.admin_users u SET status = 'DISABLED' FROM iam.insurer_display_accounts d
    WHERE d.insurer_id = p_insurer_id AND d.status = 'ACTIVE' AND u.user_id = d.admin_user_id
      AND u.status <> 'DISABLED';
    PERFORM iam.login_record_revoke_sessions(d.admin_user_id, NULL, 'INSURER_SUSPENDED')
    FROM iam.insurer_display_accounts d WHERE d.insurer_id = p_insurer_id ORDER BY d.admin_user_id;
  ELSIF item.status = 'SUSPENDED' AND v_status = 'ACTIVE' THEN
    UPDATE iam.admin_users u SET status = 'ACTIVE' FROM iam.insurer_display_accounts d
    WHERE d.insurer_id = p_insurer_id AND d.status = 'ACTIVE' AND u.user_id = d.admin_user_id
      AND u.status = 'DISABLED';
  END IF;
  result := admin_rpc.insurer_json(p_insurer_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.update', key_hash, command_value, 'insurer', p_insurer_id,
    NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb) TO huahai_admin_login;

-- ── 改写 076：回写发送结果（FAILED_FINAL 不再重试；已取消关注回写服务号绑定） ──────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_alert_finish(
    p_delivery uuid, p_status text, p_reason text, p_message_id text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  d farm.insurer_alert_deliveries%ROWTYPE;
BEGIN
  IF p_status IS NULL OR p_status NOT IN ('SENT', 'FAILED', 'FAILED_FINAL') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF farm.company() IS NULL THEN RETURN; END IF;
  SELECT * INTO d FROM farm.insurer_alert_deliveries x
  WHERE x.delivery_id = p_delivery AND x.organization_id = farm.company() AND x.status = 'SENDING'
  FOR UPDATE;
  IF NOT FOUND THEN RETURN; END IF;

  IF p_status = 'SENT' THEN
    UPDATE farm.insurer_alert_deliveries x
    SET status = 'SENT', reason_code = NULL, provider_message_id = left(p_message_id, 200), next_attempt_at = NULL,
        updated_at = now()
    WHERE x.delivery_id = d.delivery_id;
    RETURN;
  END IF;

  -- 小程序发送失败：把这次扣掉的订阅额度还回去
  IF d.channel = 'MINIAPP' AND d.credit_grant_id IS NOT NULL THEN
    UPDATE farm.insurer_alert_subscriptions s SET available = s.available + 1
    WHERE s.user_id = d.user_id AND s.grant_id = d.credit_grant_id AND s.template_id = d.credit_template_id;
  END IF;
  -- 077：FAILED_FINAL（重试也不会成功的失败）存成 FAILED、不设 next_attempt_at，以后不再取到
  UPDATE farm.insurer_alert_deliveries x
  SET status = 'FAILED', reason_code = left(p_reason, 64), provider_message_id = left(p_message_id, 200),
      next_attempt_at = CASE WHEN p_reason = 'NOT_CONFIGURED' OR p_status = 'FAILED_FINAL' THEN NULL
                             ELSE now() + interval '60 seconds' END,
      credit_grant_id = NULL, credit_template_id = NULL, updated_at = now()
  WHERE x.delivery_id = d.delivery_id;
  -- 077：服务号返回 43004（已取消关注）：回写这个人的服务号绑定
  IF p_reason = 'WECHAT_43004' AND d.channel = 'WECHAT_OA' THEN
    PERFORM farm.insurer_oa_mark_unsubscribed(d.user_id);
  END IF;
END
$$;
ALTER FUNCTION farm.insurer_alert_finish(uuid, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_finish(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_finish(uuid, text, text, text) TO huahai_farm_runtime;

-- ── 通用账号管理不能改保险公司管的电脑账号（人的账号 075、大屏幕账号 077） ─────────────────────────
-- 内部：这个电脑账号是不是登记在 iam.insurer_screen_accounts 或 iam.insurer_display_accounts
CREATE OR REPLACE FUNCTION admin_rpc.insurer_managed_account(p_admin_user uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (SELECT 1 FROM iam.insurer_screen_accounts a WHERE a.admin_user_id = p_admin_user)
      OR EXISTS (SELECT 1 FROM iam.insurer_display_accounts d WHERE d.admin_user_id = p_admin_user)
$$;
ALTER FUNCTION admin_rpc.insurer_managed_account(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_managed_account(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_managed_account(uuid) TO huahai_admin_data_rpc_owner;

-- 原函数改名为 <名字>_before_077（原文、属主不变，收回 huahai_admin_login 的执行权），同名同签名的新函数
-- 先判目标账号，是保险公司管的 → INSURER_MANAGED_ACCOUNT，否则原样转给原函数。写法同
-- sql/postgresql/permissions/003 对 iam.iam_actor_can_manage 的改名包一层。已改名时跳过（可重复执行）。
DO $$
DECLARE
  f record;
BEGIN
  FOR f IN SELECT * FROM (VALUES
    ('update_admin_user', 'uuid, bigint, text, text, jsonb'),
    ('create_user_role_change_request', 'uuid, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb'),
    ('create_user_access_change_request',
     'uuid, text, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb'),
    ('apply_user_role_change_request', 'uuid, uuid, character, timestamptz, jsonb'),
    ('set_function_permissions', 'uuid, uuid, bigint, jsonb, text, text, uuid')) v(name, args)
  LOOP
    IF to_regprocedure(format('admin_rpc.%s_before_077(%s)', f.name, f.args)) IS NULL THEN
      EXECUTE format('ALTER FUNCTION admin_rpc.%I(%s) RENAME TO %I', f.name, f.args, f.name || '_before_077');
    END IF;
    EXECUTE format('REVOKE ALL ON FUNCTION admin_rpc.%I(%s) FROM PUBLIC, huahai_admin_login',
                   f.name || '_before_077', f.args);
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.update_admin_user(
    identifier uuid, expected_version bigint, display_value text, status_value text, command_value jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF admin_rpc.insurer_managed_account(identifier) THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_MANAGED_ACCOUNT';
  END IF;
  RETURN admin_rpc.update_admin_user_before_077(identifier, expected_version, display_value, status_value,
                                                command_value);
END
$$;
ALTER FUNCTION admin_rpc.update_admin_user(uuid, bigint, text, text, jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.update_admin_user(uuid, bigint, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.update_admin_user(uuid, bigint, text, text, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.create_user_role_change_request(
    identifier uuid, role_code_value text, organization_ids uuid[], station_ids uuid[],
    valid_until_value timestamptz, reason_value text, base_version_value bigint, expires_at_value timestamptz,
    command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF admin_rpc.insurer_managed_account(identifier) THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_MANAGED_ACCOUNT';
  END IF;
  RETURN admin_rpc.create_user_role_change_request_before_077(identifier, role_code_value, organization_ids,
    station_ids, valid_until_value, reason_value, base_version_value, expires_at_value, command_value);
END
$$;
ALTER FUNCTION admin_rpc.create_user_role_change_request(
  uuid, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.create_user_role_change_request(
  uuid, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_user_role_change_request(
  uuid, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.create_user_access_change_request(
    identifier uuid, operation_value text, role_code_value text, organization_ids uuid[], station_ids uuid[],
    valid_until_value timestamptz, reason_value text, base_version_value bigint, expires_at_value timestamptz,
    command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF admin_rpc.insurer_managed_account(identifier) THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_MANAGED_ACCOUNT';
  END IF;
  RETURN admin_rpc.create_user_access_change_request_before_077(identifier, operation_value, role_code_value,
    organization_ids, station_ids, valid_until_value, reason_value, base_version_value, expires_at_value,
    command_value);
END
$$;
ALTER FUNCTION admin_rpc.create_user_access_change_request(
  uuid, text, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.create_user_access_change_request(
  uuid, text, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_user_access_change_request(
  uuid, text, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb) TO huahai_admin_login;

-- 应用已批准的申请：目标账号取自申请单（077 之前建的申请单也挡）。原函数既应用改角色申请
-- （iam.role.assign / admin_user），也应用 iam.access.maintain / admin_user_access（REVOKE_ROLE、REPLACE_SCOPES），
-- 两种的 object_id 都是账号 id
CREATE OR REPLACE FUNCTION admin_rpc.apply_user_role_change_request(
    identifier uuid, actor_value uuid, supplied_payload_hash character, occurred_at timestamptz,
    command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM iam.change_requests r
             WHERE r.request_id = identifier AND r.object_type IN ('admin_user', 'admin_user_access')
               AND admin_rpc.insurer_managed_account(r.object_id::uuid)) THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_MANAGED_ACCOUNT';
  END IF;
  RETURN admin_rpc.apply_user_role_change_request_before_077(identifier, actor_value, supplied_payload_hash,
                                                             occurred_at, command_value);
END
$$;
ALTER FUNCTION admin_rpc.apply_user_role_change_request(uuid, uuid, character, timestamptz, jsonb)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.apply_user_role_change_request(uuid, uuid, character, timestamptz, jsonb)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.apply_user_role_change_request(uuid, uuid, character, timestamptz, jsonb)
  TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.set_function_permissions(
    target uuid, org uuid, expected bigint, new_grants jsonb, new_surface text, change_reason text, command uuid)
    RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF admin_rpc.insurer_managed_account(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_MANAGED_ACCOUNT';
  END IF;
  RETURN admin_rpc.set_function_permissions_before_077(target, org, expected, new_grants, new_surface,
                                                       change_reason, command);
END
$$;
ALTER FUNCTION admin_rpc.set_function_permissions(uuid, uuid, bigint, jsonb, text, text, uuid)
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.set_function_permissions(uuid, uuid, bigint, jsonb, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.set_function_permissions(uuid, uuid, bigint, jsonb, text, text, uuid)
  TO huahai_admin_login;

COMMIT;
