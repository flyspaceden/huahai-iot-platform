-- 075：保险公司查看授权第 3 期——保险人员扫码登录电脑、保险专用电脑账号、平台预览
--   （计划 docs/plans/INSURER_ACCESS_PHASE3_PLAN_20261129.md Task 1，设计 docs/plans/INSURER_ACCESS_DESIGN_20261128.md
--   §9.3、§12.2 五、§8；第 1 期终审第六节第 6 条）。
--
--   新表：
--   iam.insurer_screen_accounts             保险专用电脑账号登记：admin_user_id（主键 → iam.admin_users）、user_id（唯一 →
--                                           farm.business_users）、created_at。属主与授权照 iam.screen_accounts（022）：
--                                           属主 huahai_admin_rpc_owner，REVOKE PUBLIC，开启并强制行级安全，只有属主策略。
--                                           登记过的账号不会因为人员 / 保险公司停用而退回成普通的“无公司范围账号”，
--                                           电脑端按 admin_rpc.insurer_screen_identity 只放行保险接口。
--   新函数：
--   iam.qr_login_scanner_allowed(person)    能扫码 / 确认的人：iam.qr_login_person_allowed(person)（017，原样），或者这个人
--                                           在用、手机号已验证、且是在用保险公司的在用人员（farm.person_is_active_insurer
--                                           的口径再加“保险公司在用”，免得停用保险公司下的人也被建出电脑账号）。
--                                           属主 huahai_admin_rpc_owner，不授给任何角色（只在下面三个函数里调用）。
--   admin_rpc.ensure_insurer_shadow_account(p_phone, p_phone_hash, p_password_hash) RETURNS uuid
--                                           参数同 admin_rpc.ensure_member_shadow_account。这个手机号对应的人是保险在用人员时：
--                                           没有电脑账号就照 015 新建（sms_ 登录名、VIEWER、iam.phone_identities、回写
--                                           linked_admin_user_id、记审计），不写任何公司范围；已关联的电脑账号须是可用的成员影子
--                                           账号（同 015 判断），否则返回空；然后登记进 iam.insurer_screen_accounts（这个人已有旧登记时
--                                           改登记到现在的账号）。
--                                           不是保险在用人员返回空。属主 huahai_admin_rpc_owner，只授 huahai_admin_login。
--   admin_rpc.insurer_screen_identity(p_admin_user uuid) RETURNS jsonb
--                                           不在 iam.insurer_screen_accounts 里 → NULL；在 → {insurer: {insurer_id, name} | null}
--                                           （保险公司在用、人员在用、业务人员在用才有值）。属主 huahai_admin_rpc_owner，
--                                           只授 huahai_admin_login。
--   farm.insurer_preview(p_insurer uuid) RETURNS jsonb
--                                           平台预览：只有 farm.platform_super_admin = 'true' 且 farm.admin_id 不为空（都由运行时
--                                           在核验电脑会话后写入）时可用，否则 NULL；保险公司不存在或不在用也是 NULL。返回
--                                           {insurer: {insurer_id, name, insurer_member_id: null, alert_push: false}, units: […]}，
--                                           units 的形状和口径与 farm.insurer_visible_units()（072）完全相同，只是保险公司取参数。
--                                           属主 huahai_owner，只授 huahai_farm_runtime。
--   改写（CREATE OR REPLACE，原文逐字保留，签名、属主、授权都不变）：
--   farm.qr_login_scan / farm.qr_login_confirm / admin_rpc.qr_login_poll（017，之后没有迁移重定义过）
--                                           只把调用 iam.qr_login_person_allowed 的地方换成 iam.qr_login_scanner_allowed；
--                                           admin_rpc.qr_login_poll 的 CONFIRMED 返回另加 'insurer'
--                                           （farm.person_is_active_insurer(扫码人)，属主 huahai_admin_rpc_owner 有执行权）：
--                                           电脑端据此在保险在用人员拿不到保险电脑账号时直接拒绝，不回落到旧后台账号。
--   admin_rpc.ensure_member_shadow_account（015，之后没有迁移重定义过；020 里相似的代码不是这个函数）
--                                           末尾加：这个人现在有在用成员关系且不是保险在用人员时，删掉他在
--                                           iam.insurer_screen_accounts 的行（保险人员被停用后又加入养殖公司）。
--   farm.insurer_can_read_unit（074 的版本）只改一处：平台预览那一支再加上 farm.admin_id 不为空。
--
--   已核对：以上改写的函数都不在历史投影函数指纹契约清单里（sql/postgresql/farm/150_history_projection.sql，
--   073 重新批准的也是同一份清单）；不碰 farm.can_read_unit。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；不授 BYPASSRLS。
-- 依赖 015、017、070、072、074。可重复执行。回退：sql/baseline/next/rollback/075_insurer_screen_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：074 必须已执行（下面改写的 farm.insurer_can_read_unit 以 074 的版本为底，回退也写回 074 的原文；
-- 写法同 076 开头的检查）
DO $$
BEGIN
  IF to_regprocedure('farm.insurer_person_stop_sessions(uuid)') IS NULL THEN
    RAISE EXCEPTION '075 被拒绝：074 尚未执行，先执行 074' USING ERRCODE = '55000';
  END IF;
  -- 077 已执行时重跑 075 会把 insurer_screen_identity / insurer_can_read_unit 写回不认大屏幕账号的旧版
  IF to_regclass('iam.insurer_display_accounts') IS NOT NULL THEN
    RAISE EXCEPTION '075 被拒绝：077 已执行，重跑 075 会覆盖 077 的函数' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 表：保险专用电脑账号 ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS iam.insurer_screen_accounts (
  admin_user_id uuid PRIMARY KEY REFERENCES iam.admin_users(user_id),
  user_id uuid NOT NULL UNIQUE REFERENCES farm.business_users(user_id),
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE iam.insurer_screen_accounts OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON TABLE iam.insurer_screen_accounts FROM PUBLIC;
ALTER TABLE iam.insurer_screen_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.insurer_screen_accounts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS insurer_screen_accounts_rpc ON iam.insurer_screen_accounts;
CREATE POLICY insurer_screen_accounts_rpc ON iam.insurer_screen_accounts
  TO huahai_admin_rpc_owner USING (true) WITH CHECK (true);

-- ── 能扫码 / 确认的人：养殖公司在用成员（017 原判断），或保险公司在用人员 ─────────────────────────
CREATE OR REPLACE FUNCTION iam.qr_login_scanner_allowed(person uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT iam.qr_login_person_allowed(person)
    OR (EXISTS (SELECT 1 FROM farm.business_users b
                WHERE b.user_id = person AND b.status = 'ACTIVE' AND b.phone IS NOT NULL
                  AND b.phone_verified_at IS NOT NULL)
        AND EXISTS (SELECT 1 FROM farm.insurer_members m
                    JOIN farm.insurers i ON i.insurer_id = m.insurer_id AND i.status = 'ACTIVE'
                    WHERE m.user_id = person AND m.status = 'ACTIVE'))
$$;
ALTER FUNCTION iam.qr_login_scanner_allowed(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.qr_login_scanner_allowed(uuid) FROM PUBLIC;

-- ── 改写 017：扫码三个函数（原文逐字保留，只换判断函数；poll 的 CONFIRMED 另加 insurer） ─────────────────────────────────────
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
    IF NOT iam.qr_login_scanner_allowed(c.scanned_by) THEN
      UPDATE iam.qr_login_challenges q SET status = 'EXPIRED', finished_at = now() WHERE q.challenge_id = c.challenge_id;
      RETURN pg_catalog.jsonb_build_object('status', 'EXPIRED');
    END IF;
    RETURN pg_catalog.jsonb_build_object('status', 'CONFIRMED', 'display_name', person.display_name,
                                         'phone', person.phone, 'linked_admin_user_id', person.linked_admin_user_id,
                                         'insurer', farm.person_is_active_insurer(person.user_id));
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
  IF me IS NULL OR NOT iam.qr_login_scanner_allowed(me) THEN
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
  IF me IS NULL OR NOT iam.qr_login_scanner_allowed(me) THEN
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

-- ── 改写 015：成员影子账号（原文逐字保留，只在末尾加一段） ──────────────────────────────────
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
  -- 075：现在是养殖公司在用成员、又不是保险在用人员（保险人员被停用后又加入养殖公司）：不再登记为保险电脑账号
  IF NOT farm.person_is_active_insurer(person.user_id) THEN
    DELETE FROM iam.insurer_screen_accounts a WHERE a.user_id = person.user_id;
  END IF;
  RETURN admin_id;
END
$$;
ALTER FUNCTION admin_rpc.ensure_member_shadow_account(text, text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.ensure_member_shadow_account(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.ensure_member_shadow_account(text, text, text) TO huahai_admin_login;

-- ── 改写 074：保险查看上下文能否读这个单元（只改平台预览那一支） ─────────────────────────────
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
           OR (pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'
               AND nullif(pg_catalog.current_setting('farm.admin_id', true), '') IS NOT NULL)))
$$;
ALTER FUNCTION farm.insurer_can_read_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_can_read_unit(uuid)
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

-- ── 登录时按需建保险专用电脑账号（照 015 ensure_member_shadow_account，不写公司范围） ───────────────
CREATE OR REPLACE FUNCTION admin_rpc.ensure_insurer_shadow_account(p_phone text, p_phone_hash text, p_password_hash text)
    RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  person farm.business_users%ROWTYPE;
  admin_id uuid;
  viewer_role uuid;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$'
     OR p_phone_hash IS NULL OR p_phone_hash !~ '^[0-9a-f]{64}$'
     OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 与 011 / 015 / 070 同一把手机号锁：同一手机号串行
  PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || p_phone, 0));

  SELECT * INTO person FROM farm.business_users b WHERE b.phone = p_phone AND b.status = 'ACTIVE' FOR UPDATE;
  IF NOT FOUND OR NOT farm.person_is_active_insurer(person.user_id) THEN
    RETURN NULL;
  END IF;

  admin_id := person.linked_admin_user_id;
  IF admin_id IS NOT NULL THEN
    -- 已关联：只接受可用的成员影子账号；旧后台账号、停用账号一律不动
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
    VALUES (gen_random_uuid(), admin_id::text, 'iam.insurer_screen_account.create', admin_id::text,
            'RECORDED', 'INSURER_SCREEN_ACCOUNT_CREATED');
  END IF;

  -- 这个人有旧登记（例如停用后让号清空了 linked_admin_user_id、又恢复成保险人员）时改登记到现在的账号，
  -- 保证返回的账号一定登记在表里，不会成为普通的“无公司范围账号”
  INSERT INTO iam.insurer_screen_accounts(admin_user_id, user_id) VALUES (admin_id, person.user_id)
  ON CONFLICT (user_id) DO UPDATE SET admin_user_id = EXCLUDED.admin_user_id;
  RETURN admin_id;
END
$$;
ALTER FUNCTION admin_rpc.ensure_insurer_shadow_account(text, text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.ensure_insurer_shadow_account(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.ensure_insurer_shadow_account(text, text, text) TO huahai_admin_login;

-- ── 电脑账号的保险身份 ───────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_screen_identity(p_admin_user uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object('insurer', (
    SELECT pg_catalog.jsonb_build_object('insurer_id', i.insurer_id, 'name', i.name)
    FROM farm.insurer_members m
    JOIN farm.insurers i ON i.insurer_id = m.insurer_id
    JOIN farm.business_users b ON b.user_id = m.user_id
    WHERE m.user_id = a.user_id AND m.status = 'ACTIVE' AND i.status = 'ACTIVE' AND b.status = 'ACTIVE'
    ORDER BY m.insurer_member_id
    LIMIT 1))
  FROM iam.insurer_screen_accounts a
  WHERE a.admin_user_id = p_admin_user
$$;
ALTER FUNCTION admin_rpc.insurer_screen_identity(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_screen_identity(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_screen_identity(uuid) TO huahai_admin_login;

-- ── 平台预览：按这家保险公司此刻的授权列出能看的单元（口径同 072 farm.insurer_visible_units） ─────────
CREATE OR REPLACE FUNCTION farm.insurer_preview(p_insurer uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT i.insurer_id, i.name FROM farm.insurers i
    WHERE i.insurer_id = p_insurer AND i.status = 'ACTIVE'
      AND pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'
      AND nullif(pg_catalog.current_setting('farm.admin_id', true), '') IS NOT NULL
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
ALTER FUNCTION farm.insurer_preview(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_preview(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_preview(uuid) TO huahai_farm_runtime;

COMMIT;
