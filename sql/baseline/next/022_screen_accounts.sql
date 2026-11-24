-- 办公室大屏幕账号（2026-11-24，用户系统简化第六期 Task 2，计划见 docs/plans/USER_SYSTEM_PHASE6_PLAN_20261124.md）：
--   iam.screen_accounts                 一台大屏幕一行：属于哪家公司、名称、对应的电脑登录账号、范围方式（全公司 / 指定基地）、
--                                      状态（ACTIVE / SUSPENDED）、谁建的（farm.business_users）。不是人，不进 farm.business_users，
--                                      不出现在人员名单里。属主 huahai_admin_rpc_owner，ENABLE + FORCE RLS，只有属主策略。
--   对应的电脑登录账号：iam.admin_users（登录名 = 建的人设的账号，密码摘要由 Python hash_admin_password 算好传入，
--                                      须以 $argon2id$ 开头）+ VIEWER 角色 + 本公司 iam.user_organization_scopes
--                                      + iam.function_permission_sets(surface_mode='SCREEN_ONLY')，只能进大屏。
--     能看的基地一律写成 iam.user_station_scopes 行（账号恒为“按基地限定”）：全公司 = 本公司全部基地，
--     之后新建的基地由 iot.stations AFTER INSERT 触发器自动补一行；改范围按 valid_from / valid_until 结束旧行、补新行
--     （iam.enforce_assignment_history 只放行属主 huahai_admin_rpc_owner 以 greatest(now(),valid_from) 结束）。
--   农事侧（只授 huahai_farm_runtime；操作人 = farm.actor()，公司 = farm.company()，不从参数拿）：
--     farm.screen_accounts_list()                                  能看到的大屏幕账号
--     farm.screen_account_create(name, login, password_hash, mode, station_ids)
--     farm.screen_account_update(id, name, mode, station_ids, status)   空参数 = 不改；改范围 / 停用退出它的全部电脑会话
--     farm.screen_account_set_password(id, password_hash)          重设密码并退出它的全部电脑会话
--   谁能管（farm.screen_account_authority，同 019 成员管人判断）：公司超级管理员 / 进入公司的平台超管 → 本公司全部；
--   在用的场长（MANAGER，没有有效任命的 COMPANY_ADMIN 按场长算）→ 只看到、只能改“指定基地且全在本基地”的账号，
--   新建 / 改范围也只能选本基地（不能选全公司）；其他人 → SCOPE_FORBIDDEN。
--   登录名：^[a-z0-9_]{4,32}$，不以 sms_ / released_ 开头，与 iam.admin_users 现有任何登录名（不分大小写）不重复。
--   每次改账号（改名称 / 范围 / 状态、重设密码）都把电脑账号拉回约定状态：SCREEN_ONLY、只有 VIEWER、状态一致。
--   改名称只改 iam.screen_accounts.name，不动电脑账号（电脑账号一改 version 就会让在用的屏幕掉线）。
--   登录：照常走 /auth/login（普通登录名 + 密码，VIEWER 不需要验证器），登录记录走 020 admin_rpc.login_record_create。
-- 新对象属主 huahai_admin_rpc_owner（farm.screen_account_authority 属主 huahai_owner，同 019 判定类函数）；
-- 函数 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，farm.* 只授 huahai_farm_runtime；不授 BYPASSRLS。
-- 补充授权：huahai_admin_rpc_owner 加 iam.user_station_scopes 的 (user_id, station_id, valid_from, granted_by) 列 INSERT。
-- 依赖 015、019（farm.current_actor_is_platform_super_admin）、020（iam.login_record_revoke_sessions、登录记录表）；
-- 不依赖 021。只新增对象，可重复执行。
-- 回退：sql/baseline/next/rollback/022_screen_accounts_down.sql
BEGIN;

-- ── 补充授权 ─────────────────────────────────────────────────────────────────
GRANT INSERT (user_id, station_id, valid_from, granted_by) ON TABLE iam.user_station_scopes TO huahai_admin_rpc_owner;

-- ── 表 ───────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS iam.screen_accounts (
  screen_account_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
  admin_user_id uuid NOT NULL UNIQUE REFERENCES iam.admin_users(user_id),
  name text NOT NULL CHECK (btrim(name) <> '' AND char_length(name) <= 32),
  scope_mode text NOT NULL CHECK (scope_mode IN ('ALL_COMPANY', 'STATIONS')),
  status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'SUSPENDED')),
  created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0)
);
ALTER TABLE iam.screen_accounts OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON TABLE iam.screen_accounts FROM PUBLIC;
ALTER TABLE iam.screen_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.screen_accounts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS screen_accounts_rpc ON iam.screen_accounts;
CREATE POLICY screen_accounts_rpc ON iam.screen_accounts
  TO huahai_admin_rpc_owner USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS screen_accounts_org ON iam.screen_accounts (organization_id, created_at);

-- ── 内部：当前人能管哪些大屏幕账号（同 019 current_actor_can_manage_members + Python member_authority） ─────────
-- kind：SUPER（公司超级管理员 / 进入公司的平台超管）/ STATION_MANAGER（在用场长）/ NONE；
-- station_ids：场长的本基地（范围全公司的场长 = 本公司全部基地；只有塘 / 组范围的旧场长为空）。
CREATE OR REPLACE FUNCTION farm.screen_account_authority()
RETURNS TABLE(kind text, station_ids uuid[])
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  member record;
BEGIN
  IF farm.company() IS NULL OR farm.actor() IS NULL THEN
    RETURN QUERY SELECT 'NONE'::text, ARRAY[]::uuid[];
    RETURN;
  END IF;
  IF farm.current_actor_is_company_permission_owner() OR farm.current_actor_is_platform_super_admin() THEN
    RETURN QUERY SELECT 'SUPER'::text,
      coalesce((SELECT pg_catalog.array_agg(s.station_id ORDER BY s.station_id) FROM iot.stations s
                WHERE s.organization_id = farm.company()), ARRAY[]::uuid[]);
    RETURN;
  END IF;
  SELECT m.membership_id, m.scope_mode INTO member
  FROM farm.company_memberships m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.organization_id = farm.company() AND m.user_id = farm.actor()
    AND m.status = 'ACTIVE' AND b.status = 'ACTIVE' AND m.role_code IN ('MANAGER', 'COMPANY_ADMIN');
  IF member.membership_id IS NULL THEN
    RETURN QUERY SELECT 'NONE'::text, ARRAY[]::uuid[];
  ELSIF member.scope_mode = 'ALL_COMPANY' THEN
    RETURN QUERY SELECT 'STATION_MANAGER'::text,
      coalesce((SELECT pg_catalog.array_agg(s.station_id ORDER BY s.station_id) FROM iot.stations s
                WHERE s.organization_id = farm.company()), ARRAY[]::uuid[]);
  ELSE
    RETURN QUERY SELECT 'STATION_MANAGER'::text,
      coalesce((SELECT pg_catalog.array_agg(DISTINCT s.station_id) FROM farm.member_scopes s
                WHERE s.organization_id = farm.company() AND s.membership_id = member.membership_id
                  AND s.station_id IS NOT NULL AND s.valid_from <= now()
                  AND (s.valid_until IS NULL OR s.valid_until > now())), ARRAY[]::uuid[]);
  END IF;
END
$$;
ALTER FUNCTION farm.screen_account_authority() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.screen_account_authority() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_account_authority() TO huahai_admin_rpc_owner;
-- 运行角色也可调用（只返回当前人自己能管的种类与本基地），用于算密码摘要前先拦掉不能管的人
GRANT EXECUTE ON FUNCTION farm.screen_account_authority() TO huahai_farm_runtime;

-- ── 内部：一个电脑账号当前能看的基地（在效的基地范围行） ────────────────────────────────
CREATE OR REPLACE FUNCTION iam.screen_account_stations(p_admin uuid) RETURNS uuid[]
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce(pg_catalog.array_agg(DISTINCT s.station_id), ARRAY[]::uuid[])
  FROM iam.user_station_scopes s
  WHERE s.user_id = p_admin AND s.valid_from <= now() AND (s.valid_until IS NULL OR s.valid_until > now())
$$;
ALTER FUNCTION iam.screen_account_stations(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_stations(uuid) FROM PUBLIC;

-- ── 内部：列表 / 单条的返回内容（名称与基地名由 Python 拼） ──────────────────────────────
CREATE OR REPLACE FUNCTION iam.screen_account_item(a iam.screen_accounts) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object(
    'screen_account_id', a.screen_account_id,
    'name', a.name,
    'login_name', (SELECT u.login_name FROM iam.admin_users u WHERE u.user_id = a.admin_user_id),
    'scope_mode', a.scope_mode,
    'station_ids', CASE WHEN a.scope_mode = 'ALL_COMPANY' THEN '[]'::jsonb
                        ELSE pg_catalog.to_jsonb(iam.screen_account_stations(a.admin_user_id)) END,
    'status', a.status,
    'last_login_at', (SELECT max(r.occurred_at) FROM iam.admin_login_records r WHERE r.user_id = a.admin_user_id),
    'version', a.version)
$$;
ALTER FUNCTION iam.screen_account_item(iam.screen_accounts) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_item(iam.screen_accounts) FROM PUBLIC;

-- 场长能不能看到 / 管这个账号：指定基地、至少一个、全在本基地
CREATE OR REPLACE FUNCTION iam.screen_account_manageable(a iam.screen_accounts, p_kind text, p_stations uuid[])
RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT p_kind = 'SUPER' OR (
    p_kind = 'STATION_MANAGER' AND a.scope_mode = 'STATIONS'
    AND pg_catalog.cardinality(iam.screen_account_stations(a.admin_user_id)) > 0
    AND iam.screen_account_stations(a.admin_user_id) <@ coalesce(p_stations, ARRAY[]::uuid[]))
$$;
ALTER FUNCTION iam.screen_account_manageable(iam.screen_accounts, text, uuid[]) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_manageable(iam.screen_accounts, text, uuid[]) FROM PUBLIC;

-- 新范围 → 要写的基地（全公司 = 本公司全部基地）；校验基地属于本公司、场长只能选本基地
CREATE OR REPLACE FUNCTION iam.screen_account_scope_targets(
  p_mode text, p_station_ids uuid[], p_kind text, p_manager_stations uuid[]) RETURNS uuid[]
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  picked uuid[] := coalesce((SELECT pg_catalog.array_agg(DISTINCT v) FROM pg_catalog.unnest(p_station_ids) v
                             WHERE v IS NOT NULL), ARRAY[]::uuid[]);
BEGIN
  IF p_mode = 'ALL_COMPANY' THEN
    IF p_kind <> 'SUPER' THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_OUTSIDE_STATION'; END IF;
    RETURN coalesce((SELECT pg_catalog.array_agg(s.station_id ORDER BY s.station_id) FROM iot.stations s
                     WHERE s.organization_id = farm.company()), ARRAY[]::uuid[]);
  END IF;
  IF p_mode IS DISTINCT FROM 'STATIONS' OR pg_catalog.cardinality(picked) = 0 THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_REQUIRED';
  END IF;
  IF (SELECT count(*) FROM iot.stations s WHERE s.organization_id = farm.company() AND s.station_id = ANY (picked))
     <> pg_catalog.cardinality(picked) THEN
    RAISE EXCEPTION 'HUAI_REASON:STATION_NOT_FOUND';
  END IF;
  IF p_kind <> 'SUPER' AND NOT picked <@ coalesce(p_manager_stations, ARRAY[]::uuid[]) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_OUTSIDE_STATION';
  END IF;
  RETURN picked;
END
$$;
ALTER FUNCTION iam.screen_account_scope_targets(text, uuid[], text, uuid[]) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_scope_targets(text, uuid[], text, uuid[]) FROM PUBLIC;

-- 把账号的基地范围改成 p_targets：不在里面的在效行结束（历史保留），缺的补新行；账号恒为“按基地限定”
CREATE OR REPLACE FUNCTION iam.screen_account_set_stations(p_admin uuid, p_targets uuid[], p_granted_by uuid)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  UPDATE iam.user_station_scopes s SET valid_until = greatest(now(), s.valid_from)
  WHERE s.user_id = p_admin AND NOT (s.station_id = ANY (p_targets))
    AND (s.valid_until IS NULL OR s.valid_until > now())
    AND (s.valid_until IS NULL OR s.valid_until > s.valid_from);
  INSERT INTO iam.user_station_scopes(user_id, station_id, valid_from, granted_by)
  SELECT p_admin, t, now(), p_granted_by FROM pg_catalog.unnest(p_targets) t
  WHERE NOT EXISTS (SELECT 1 FROM iam.user_station_scopes s
                    WHERE s.user_id = p_admin AND s.station_id = t AND s.valid_from <= now()
                      AND (s.valid_until IS NULL OR s.valid_until > now()))
  ON CONFLICT DO NOTHING;
  UPDATE iam.admin_users u SET station_scope_restricted = true
  WHERE u.user_id = p_admin AND NOT u.station_scope_restricted;
END
$$;
ALTER FUNCTION iam.screen_account_set_stations(uuid, uuid[], uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_set_stations(uuid, uuid[], uuid) FROM PUBLIC;

-- 当前人关联的电脑账号（记在 granted_by / updated_by；没有则空）
CREATE OR REPLACE FUNCTION iam.screen_account_actor_admin() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT b.linked_admin_user_id FROM farm.business_users b WHERE b.user_id = farm.actor()
$$;
ALTER FUNCTION iam.screen_account_actor_admin() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_actor_admin() FROM PUBLIC;

-- 取本公司的一个账号并加锁；当前人管不了（场长越界）就当不存在
CREATE OR REPLACE FUNCTION iam.screen_account_for_update(p_id uuid, p_kind text, p_stations uuid[])
RETURNS iam.screen_accounts
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  a iam.screen_accounts%ROWTYPE;
BEGIN
  SELECT * INTO a FROM iam.screen_accounts x
  WHERE x.screen_account_id = p_id AND x.organization_id = farm.company() FOR UPDATE;
  IF a.screen_account_id IS NULL OR NOT iam.screen_account_manageable(a, p_kind, p_stations) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN a;
END
$$;
ALTER FUNCTION iam.screen_account_for_update(uuid, text, uuid[]) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_for_update(uuid, text, uuid[]) FROM PUBLIC;

-- 每次改账号时把电脑账号拉回约定状态（防止别处改动造成漂移）：
--   只看大屏（该账号所有 function_permission_sets 行 SCREEN_ONLY，本公司没有就补）；在效角色只有 VIEWER
--   （缺 VIEWER 补上；有别的在效角色 → SCREEN_ACCOUNT_ROLE_DRIFT 拒绝改动，本属主无权结束角色行，需平台处理）；
--   电脑账号状态与大屏幕账号状态一致（只在不一致时才改，免得 version 变化让在用的屏幕掉线）。
CREATE OR REPLACE FUNCTION iam.screen_account_heal(a iam.screen_accounts, p_granted_by uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  viewer_role uuid;
BEGIN
  IF EXISTS (SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
             WHERE ur.user_id = a.admin_user_id AND r.role_code <> 'VIEWER'
               AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now())) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCREEN_ACCOUNT_ROLE_DRIFT';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
                 WHERE ur.user_id = a.admin_user_id AND r.role_code = 'VIEWER' AND r.status = 'ACTIVE'
                   AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now())) THEN
    SELECT r.role_id INTO viewer_role FROM iam.roles r WHERE r.role_code = 'VIEWER' AND r.status = 'ACTIVE';
    IF viewer_role IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VIEWER_ROLE_MISSING'; END IF;
    INSERT INTO iam.user_roles(user_id, role_id, valid_from, granted_by)
    VALUES (a.admin_user_id, viewer_role, now(), p_granted_by);
  END IF;
  UPDATE iam.function_permission_sets f SET surface_mode = 'SCREEN_ONLY', version = f.version + 1, updated_at = now()
  WHERE f.user_id = a.admin_user_id AND f.surface_mode <> 'SCREEN_ONLY';
  INSERT INTO iam.function_permission_sets(user_id, organization_id, version, surface_mode, grants, updated_by)
  VALUES (a.admin_user_id, a.organization_id, 1, 'SCREEN_ONLY', '[]'::jsonb, coalesce(p_granted_by, a.admin_user_id))
  ON CONFLICT (user_id, organization_id) DO NOTHING;
  UPDATE iam.admin_users u SET status = CASE WHEN a.status = 'ACTIVE' THEN 'ACTIVE' ELSE 'DISABLED' END
  WHERE u.user_id = a.admin_user_id
    AND u.status IS DISTINCT FROM CASE WHEN a.status = 'ACTIVE' THEN 'ACTIVE' ELSE 'DISABLED' END;
END
$$;
ALTER FUNCTION iam.screen_account_heal(iam.screen_accounts, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_account_heal(iam.screen_accounts, uuid) FROM PUBLIC;

-- 全公司的大屏幕账号：本公司新建基地时自动补一行基地范围
CREATE OR REPLACE FUNCTION iam.screen_accounts_new_station() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  INSERT INTO iam.user_station_scopes(user_id, station_id, valid_from)
  SELECT a.admin_user_id, NEW.station_id, now() FROM iam.screen_accounts a
  WHERE a.organization_id = NEW.organization_id AND a.scope_mode = 'ALL_COMPANY'
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END
$$;
ALTER FUNCTION iam.screen_accounts_new_station() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.screen_accounts_new_station() FROM PUBLIC;
DROP TRIGGER IF EXISTS screen_accounts_new_station ON iot.stations;
CREATE TRIGGER screen_accounts_new_station AFTER INSERT ON iot.stations
  FOR EACH ROW EXECUTE FUNCTION iam.screen_accounts_new_station();

-- ── 农事侧（只授 huahai_farm_runtime） ─────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.screen_accounts_list() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  auth record;
BEGIN
  SELECT * INTO auth FROM farm.screen_account_authority();
  IF auth.kind = 'NONE' THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  RETURN pg_catalog.jsonb_build_object('items', coalesce((
    SELECT pg_catalog.jsonb_agg(iam.screen_account_item(a) ORDER BY a.created_at, a.screen_account_id)
    FROM iam.screen_accounts a
    WHERE a.organization_id = farm.company() AND iam.screen_account_manageable(a, auth.kind, auth.station_ids)),
    '[]'::jsonb));
END
$$;
ALTER FUNCTION farm.screen_accounts_list() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.screen_accounts_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_accounts_list() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.screen_account_create(
  p_name text, p_login_name text, p_password_hash text, p_scope_mode text, p_station_ids uuid[]) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  auth record;
  targets uuid[];
  viewer_role uuid;
  actor_admin uuid := iam.screen_account_actor_admin();
  admin_id uuid;
  created iam.screen_accounts%ROWTYPE;
BEGIN
  SELECT * INTO auth FROM farm.screen_account_authority();
  IF auth.kind = 'NONE' THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%'
     OR p_name IS NULL OR btrim(p_name) = '' OR char_length(p_name) > 32 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF p_login_name IS NULL OR p_login_name !~ '^[a-z0-9_]{4,32}$'
     OR p_login_name LIKE 'sms\_%' OR p_login_name LIKE 'released\_%' THEN
    RAISE EXCEPTION 'HUAI_REASON:LOGIN_NAME_INVALID';
  END IF;
  targets := iam.screen_account_scope_targets(p_scope_mode, p_station_ids, auth.kind, auth.station_ids);
  IF EXISTS (SELECT 1 FROM iam.admin_users u WHERE lower(u.login_name::text) = p_login_name) THEN
    RAISE EXCEPTION 'HUAI_REASON:LOGIN_NAME_TAKEN';
  END IF;
  SELECT r.role_id INTO viewer_role FROM iam.roles r WHERE r.role_code = 'VIEWER' AND r.status = 'ACTIVE';
  IF viewer_role IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VIEWER_ROLE_MISSING'; END IF;

  BEGIN
    INSERT INTO iam.admin_users(login_name, display_name, password_hash, status)
    VALUES (p_login_name, btrim(p_name), p_password_hash, 'ACTIVE')
    RETURNING user_id INTO admin_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:LOGIN_NAME_TAKEN';
  END;
  INSERT INTO iam.user_roles(user_id, role_id, valid_from, granted_by)
  VALUES (admin_id, viewer_role, now(), actor_admin);
  INSERT INTO iam.user_organization_scopes(user_id, organization_id, valid_from, granted_by)
  VALUES (admin_id, farm.company(), now(), actor_admin);
  INSERT INTO iam.function_permission_sets(user_id, organization_id, version, surface_mode, grants, updated_by)
  VALUES (admin_id, farm.company(), 1, 'SCREEN_ONLY', '[]'::jsonb, coalesce(actor_admin, admin_id));
  INSERT INTO iam.screen_accounts(organization_id, admin_user_id, name, scope_mode, created_by)
  VALUES (farm.company(), admin_id, btrim(p_name), p_scope_mode, farm.actor())
  RETURNING * INTO created;
  PERFORM iam.screen_account_set_stations(admin_id, targets, actor_admin);
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code, organization_id)
  VALUES (gen_random_uuid(), farm.actor()::text, 'iam.screen_account.create', admin_id::text,
          'RECORDED', 'SCREEN_ACCOUNT_CREATED', farm.company());
  RETURN iam.screen_account_item(created);
END
$$;
ALTER FUNCTION farm.screen_account_create(text, text, text, text, uuid[]) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.screen_account_create(text, text, text, text, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_account_create(text, text, text, text, uuid[]) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.screen_account_update(
  p_id uuid, p_name text, p_scope_mode text, p_station_ids uuid[], p_status text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  auth record;
  a iam.screen_accounts%ROWTYPE;
  targets uuid[];
  sign_out boolean := false;
BEGIN
  SELECT * INTO auth FROM farm.screen_account_authority();
  IF auth.kind = 'NONE' THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF (p_name IS NOT NULL AND (btrim(p_name) = '' OR char_length(p_name) > 32))
     OR (p_status IS NOT NULL AND p_status NOT IN ('ACTIVE', 'SUSPENDED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  a := iam.screen_account_for_update(p_id, auth.kind, auth.station_ids);
  -- 什么都不改：不动版本、不记审计
  IF p_name IS NULL AND p_scope_mode IS NULL AND p_status IS NULL THEN
    RETURN iam.screen_account_item(a);
  END IF;
  IF p_scope_mode IS NOT NULL THEN
    targets := iam.screen_account_scope_targets(p_scope_mode, p_station_ids, auth.kind, auth.station_ids);
    PERFORM iam.screen_account_set_stations(a.admin_user_id, targets, iam.screen_account_actor_admin());
    a.scope_mode := p_scope_mode;
    sign_out := true;
  END IF;
  IF p_status IS NOT NULL AND p_status <> a.status THEN
    -- 停用 / 恢复：电脑账号状态由下面 screen_account_heal 同步；停用的账号登录与会话校验都不放行
    a.status := p_status;
    sign_out := sign_out OR p_status = 'SUSPENDED';
  END IF;
  IF p_name IS NOT NULL THEN a.name := btrim(p_name); END IF;
  UPDATE iam.screen_accounts x SET name = a.name, scope_mode = a.scope_mode, status = a.status,
    updated_at = now(), version = x.version + 1
  WHERE x.screen_account_id = a.screen_account_id
  RETURNING * INTO a;
  PERFORM iam.screen_account_heal(a, iam.screen_account_actor_admin());
  IF sign_out THEN
    PERFORM iam.login_record_revoke_sessions(a.admin_user_id, NULL, 'SCREEN_ACCOUNT_CHANGED');
  END IF;
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code, organization_id)
  VALUES (gen_random_uuid(), farm.actor()::text, 'iam.screen_account.update', a.admin_user_id::text,
          'RECORDED', CASE WHEN p_status = 'SUSPENDED' THEN 'SCREEN_ACCOUNT_SUSPENDED'
                           WHEN p_scope_mode IS NOT NULL THEN 'SCREEN_ACCOUNT_SCOPE_CHANGED'
                           ELSE 'SCREEN_ACCOUNT_UPDATED' END, farm.company());
  RETURN iam.screen_account_item(a);
END
$$;
ALTER FUNCTION farm.screen_account_update(uuid, text, text, uuid[], text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.screen_account_update(uuid, text, text, uuid[], text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_account_update(uuid, text, text, uuid[], text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.screen_account_set_password(p_id uuid, p_password_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  auth record;
  a iam.screen_accounts%ROWTYPE;
BEGIN
  SELECT * INTO auth FROM farm.screen_account_authority();
  IF auth.kind = 'NONE' THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  a := iam.screen_account_for_update(p_id, auth.kind, auth.station_ids);
  PERFORM iam.screen_account_heal(a, iam.screen_account_actor_admin());
  UPDATE iam.admin_users u SET password_hash = p_password_hash, password_changed_at = now()
  WHERE u.user_id = a.admin_user_id;
  PERFORM iam.login_record_revoke_sessions(a.admin_user_id, NULL, 'PASSWORD_CHANGED');
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code, organization_id)
  VALUES (gen_random_uuid(), farm.actor()::text, 'iam.screen_account.password', a.admin_user_id::text,
          'RECORDED', 'SCREEN_ACCOUNT_PASSWORD_RESET', farm.company());
  RETURN iam.screen_account_item(a);
END
$$;
ALTER FUNCTION farm.screen_account_set_password(uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.screen_account_set_password(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_account_set_password(uuid, text) TO huahai_farm_runtime;

COMMIT;
