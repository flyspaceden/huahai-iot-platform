-- 回退 075_insurer_screen：farm.qr_login_scan / farm.qr_login_confirm / admin_rpc.qr_login_poll 还原为 017 的原文
-- （又只认养殖公司在用成员），admin_rpc.ensure_member_shadow_account 还原为 015 的原文，farm.insurer_can_read_unit
-- 还原为 074 的原文（属主与授权不变）；删 farm.insurer_preview(uuid)、admin_rpc.insurer_screen_identity(uuid)、
-- admin_rpc.ensure_insurer_shadow_account(text, text, text)、iam.qr_login_scanner_allowed(uuid) 和表
-- iam.insurer_screen_accounts。
-- 回退会停用全部保险电脑账号：删表之前，表里登记的每个电脑账号 iam.admin_users.status 改为 DISABLED，并用
-- admin_rpc.revoke_user_sessions 作废它全部电脑会话（否则回退后它们是带 VIEWER 角色和短信手机号身份的普通
-- “无公司范围账号”，能用短信验证码登进后台）。账号行、角色、手机号身份、linked_admin_user_id 保留不删。
-- 回退顺序：须先回代码（后台按新表放行保险接口、拒绝其他接口），再执行本脚本；之后才能回退 074。
-- 074 已回退、或 077 还在时拒绝执行。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：077 还在时拒绝（本脚本会删 admin_rpc.insurer_screen_identity，077 的大屏幕账号会退回成
-- 没有公司范围的普通账号），须先回退 077
DO $$
BEGIN
  IF to_regclass('iam.insurer_display_accounts') IS NOT NULL THEN
    RAISE EXCEPTION '075 回退被拒绝：077 仍在库里，先回退 077' USING ERRCODE = '55000';
  END IF;
END $$;

-- 回退顺序守卫：074 已回退时拒绝（本脚本会把 074 版 insurer_can_read_unit 写回去，与“074 已回退”不一致）
DO $$
BEGIN
  IF to_regprocedure('farm.insurer_person_stop_sessions(uuid)') IS NULL THEN
    RAISE EXCEPTION '075 回退被拒绝：074 已回退，回退顺序应为 076 → 075 → 074' USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.insurer_preview(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_screen_identity(uuid);
DROP FUNCTION IF EXISTS admin_rpc.ensure_insurer_shadow_account(text, text, text);

-- ── 017 原文：扫码三个函数 ───────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.qr_login_poll(p_challenge_id uuid, p_browser_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  c iam.qr_login_challenges%ROWTYPE;
  person farm.business_users%ROWTYPE;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  SELECT * INTO c FROM iam.qr_login_challenges q
  WHERE q.challenge_id = p_challenge_id AND q.browser_hash = p_browser_hash FOR UPDATE;
  IF NOT FOUND OR p_browser_hash IS NULL THEN
    RETURN pg_catalog.jsonb_build_object('status', 'NOT_FOUND');
  END IF;
  IF c.status IN ('PENDING', 'SCANNED', 'CONFIRMED') AND c.expires_at <= now() THEN
    UPDATE iam.qr_login_challenges q SET status = 'EXPIRED', finished_at = now() WHERE q.challenge_id = c.challenge_id;
    RETURN pg_catalog.jsonb_build_object('status', 'EXPIRED');
  END IF;
  IF c.status = 'PENDING' THEN
    RETURN pg_catalog.jsonb_build_object('status', 'PENDING', 'expires_at', c.expires_at);
  ELSIF c.status = 'CANCELLED' THEN
    RETURN pg_catalog.jsonb_build_object('status', 'CANCELLED');
  ELSIF c.status IN ('SCANNED', 'CONFIRMED') THEN
    SELECT * INTO person FROM farm.business_users b WHERE b.user_id = c.scanned_by;
    IF c.status = 'SCANNED' THEN
      RETURN pg_catalog.jsonb_build_object('status', 'SCANNED', 'display_name', person.display_name,
                                           'expires_at', c.expires_at);
    END IF;
    -- 确认之后才停用 / 退出公司：不再签发会话
    IF NOT iam.qr_login_person_allowed(c.scanned_by) THEN
      UPDATE iam.qr_login_challenges q SET status = 'EXPIRED', finished_at = now() WHERE q.challenge_id = c.challenge_id;
      RETURN pg_catalog.jsonb_build_object('status', 'EXPIRED');
    END IF;
    RETURN pg_catalog.jsonb_build_object('status', 'CONFIRMED', 'display_name', person.display_name,
                                         'phone', person.phone, 'linked_admin_user_id', person.linked_admin_user_id);
  END IF;
  -- CONSUMED / EXPIRED：同一挑战不会第二次签发会话
  RETURN pg_catalog.jsonb_build_object('status', 'EXPIRED');
END
$$;
ALTER FUNCTION admin_rpc.qr_login_poll(uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.qr_login_poll(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.qr_login_poll(uuid, text) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION farm.qr_login_scan(p_code text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me uuid := farm.actor();
  c iam.qr_login_challenges%ROWTYPE;
BEGIN
  IF me IS NULL OR NOT iam.qr_login_person_allowed(me) THEN
    RETURN pg_catalog.jsonb_build_object('error', 'QR_NOT_ALLOWED');
  END IF;
  c := iam.qr_login_live(p_code);
  IF c.challenge_id IS NULL OR NOT (c.status = 'PENDING' OR (c.status = 'SCANNED' AND c.scanned_by = me)) THEN
    RETURN pg_catalog.jsonb_build_object('error', 'QR_UNAVAILABLE');
  END IF;
  IF c.status = 'PENDING' THEN
    UPDATE iam.qr_login_challenges q SET status = 'SCANNED', scanned_by = me, scanned_at = now()
    WHERE q.challenge_id = c.challenge_id;
  END IF;
  RETURN pg_catalog.jsonb_build_object(
    'status', 'SCANNED', 'expires_at', c.expires_at,
    'display_name', (SELECT b.display_name FROM farm.business_users b WHERE b.user_id = me));
END
$$;
ALTER FUNCTION farm.qr_login_scan(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.qr_login_scan(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.qr_login_scan(text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.qr_login_confirm(p_code text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me uuid := farm.actor();
  c iam.qr_login_challenges%ROWTYPE;
BEGIN
  IF me IS NULL OR NOT iam.qr_login_person_allowed(me) THEN
    RETURN pg_catalog.jsonb_build_object('error', 'QR_NOT_ALLOWED');
  END IF;
  c := iam.qr_login_live(p_code);
  IF c.challenge_id IS NULL OR c.status <> 'SCANNED' OR c.scanned_by IS DISTINCT FROM me THEN
    RETURN pg_catalog.jsonb_build_object('error', 'QR_UNAVAILABLE');
  END IF;
  UPDATE iam.qr_login_challenges q SET status = 'CONFIRMED', confirmed_at = now() WHERE q.challenge_id = c.challenge_id;
  RETURN pg_catalog.jsonb_build_object('status', 'CONFIRMED');
END
$$;
ALTER FUNCTION farm.qr_login_confirm(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.qr_login_confirm(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.qr_login_confirm(text) TO huahai_farm_runtime;

-- ── 015 原文：成员影子账号 ─────────────────────────────────────────────────────────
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

-- ── 074 原文 ───────────────────────────────────────────────────────────────────
-- ── 保险查看上下文能否读这个单元（定点查） ───────────────────────────────────────────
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
           OR pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'))
$$;
ALTER FUNCTION farm.insurer_can_read_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_can_read_unit(uuid)
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

DROP FUNCTION IF EXISTS iam.qr_login_scanner_allowed(uuid);

-- ── 停用全部保险电脑账号并作废会话，再删表 ─────────────────────────────────────────────────
DO $$
BEGIN
  IF pg_catalog.to_regclass('iam.insurer_screen_accounts') IS NOT NULL THEN
    UPDATE iam.admin_users u SET status = 'DISABLED'
    FROM iam.insurer_screen_accounts a
    WHERE u.user_id = a.admin_user_id AND u.status <> 'DISABLED';
    PERFORM admin_rpc.revoke_user_sessions(a.admin_user_id, pg_catalog.now()) FROM iam.insurer_screen_accounts a;
    -- 自检：执行者不能绕过 iam.admin_users 的行级安全时上面的 UPDATE 会静默改 0 行（行被藏起来时 NOT EXISTS 为真，
    -- 这里拒绝而不是放过），删表后它们就成了能登录的普通账号
    IF EXISTS (SELECT 1 FROM iam.insurer_screen_accounts a
               WHERE NOT EXISTS (SELECT 1 FROM iam.admin_users u
                                 WHERE u.user_id = a.admin_user_id AND u.status = 'DISABLED')) THEN
      RAISE EXCEPTION '075 回退被拒绝：有保险电脑账号没能停用（执行者须能绕过 iam.admin_users 的行级安全，见部署说明 §10.7.4(d)）'
        USING ERRCODE = '42501';
    END IF;
  END IF;
END
$$;
DROP TABLE IF EXISTS iam.insurer_screen_accounts;

COMMIT;
