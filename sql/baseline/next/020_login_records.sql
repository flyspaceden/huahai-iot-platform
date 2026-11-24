-- 电脑登录记录与新电脑提醒、退出其他电脑、小程序设置登录密码（2026-11-24，用户系统简化第五期 Task 1，
-- 计划见 docs/plans/USER_SYSTEM_PHASE5_PLAN_20261124.md；设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md
-- §5.7 / §7.3 / §7.4 / §12-12 / §13）：
--   iam.admin_login_records   电脑每次登录成功（扫码 QR / 短信 SMS / 密码 PASSWORD）一条：时间、方式、设备说明
--                             （服务端从浏览器信息解析的结果，如“Chrome · Windows”，不存原文）、IP（inet，读出时遮掩）、
--                             设备标记 Cookie 的摘要、对应会话、是否新电脑（这个账号以前没有同一摘要的记录）、
--                             是否“未看过”（新电脑且不是扫码）。保留 90 天，写入时顺手删过期的。
--                             属主 huahai_admin_rpc_owner，ENABLE + FORCE RLS，只有属主策略；不授任何调用角色直接读写。
--   电脑（huahai_admin_login，以会话令牌摘要证明本人）：
--     admin_rpc.login_record_create(token_hash, method, device_label, ip, device_hash)   签发会话后写记录
--     admin_rpc.my_login_records(token_hash)          本人最近 30 天、最多 20 条（is_current / active）
--     admin_rpc.revoke_my_other_sessions(token_hash)  退出本人其他电脑会话，保留当前这台
--     admin_rpc.my_phone_masked(token_hash)           本人（成员影子账号背后的人）的脱敏手机号；没有关联的人 → NULL
--   小程序（huahai_farm_runtime，当前人 = farm.actor()，电脑账号经 business_users.linked_admin_user_id，
--   且须是 iam.is_member_shadow_account；旧后台账号不在小程序里查看 / 退出 / 设密码）：
--     farm.my_login_alert_count()              没看过的新电脑登录条数
--     farm.my_login_records()                  最近 30 天、最多 20 条，同时把没看过的清零
--     farm.sign_out_my_computers()             退出本人全部电脑会话（不影响小程序会话）
--     farm.set_my_computer_password(phone_hash, password_hash)
--                                              手机号已验证且至少一家在用公司的人：还没有电脑账号先建成员影子账号
--                                              （与 015 admin_rpc.ensure_member_shadow_account 的建账部分相同，同一把手机号锁），
--                                              再设密码并退出这个账号全部电脑会话。phone_hash 只由 Python
--                                              huahai_iot_admin.phone_auth 算（摘要密钥不进库）。错误以 {"error": ...} 返回。
-- 新对象属主 huahai_admin_rpc_owner；函数 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，
-- admin_rpc.* 只授 huahai_admin_login，farm.* 只授 huahai_farm_runtime；不授 BYPASSRLS。读写 farm.business_users /
-- farm.company_memberships / iam 账号与会话表沿用 huahai_admin_rpc_owner 已有的授权与行级策略（015 / 017 同），不补授权。
-- 依赖 015（iam.is_member_shadow_account、admin_rpc.sync_member_shadow_scope）、017（iam.qr_login_person_allowed）。
-- 只新增对象，可重复执行。回退：sql/baseline/next/rollback/020_login_records_down.sql（删函数与登录记录表）
BEGIN;

CREATE TABLE IF NOT EXISTS iam.admin_login_records (
  login_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL,
  session_id uuid NOT NULL UNIQUE,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  method text NOT NULL CHECK (method IN ('QR', 'SMS', 'PASSWORD')),
  device_label text NOT NULL CHECK (char_length(device_label) BETWEEN 1 AND 64),
  ip inet,
  device_hash text NOT NULL CHECK (device_hash ~ '^[0-9a-f]{64}$'),
  is_new_device boolean NOT NULL,
  alert_unseen boolean NOT NULL DEFAULT false,
  CHECK (NOT alert_unseen OR (is_new_device AND method <> 'QR'))
);
ALTER TABLE iam.admin_login_records OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON TABLE iam.admin_login_records FROM PUBLIC;
ALTER TABLE iam.admin_login_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE iam.admin_login_records FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS admin_login_records_rpc ON iam.admin_login_records;
CREATE POLICY admin_login_records_rpc ON iam.admin_login_records
  TO huahai_admin_rpc_owner USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS admin_login_records_user_time ON iam.admin_login_records (user_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS admin_login_records_user_device ON iam.admin_login_records (user_id, device_hash);
CREATE INDEX IF NOT EXISTS admin_login_records_unseen ON iam.admin_login_records (user_id) WHERE alert_unseen;
CREATE INDEX IF NOT EXISTS admin_login_records_time ON iam.admin_login_records (occurred_at);

-- ── 内部 ─────────────────────────────────────────────────────────────────────
-- IP 遮掩：IPv4 留前两段（112.96.*.*），IPv6 留前两组（2408:8000:*）
CREATE OR REPLACE FUNCTION iam.login_ip_masked(p inet) RETURNS text
    LANGUAGE sql IMMUTABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT CASE
    WHEN p IS NULL THEN NULL
    WHEN pg_catalog.family(p) = 4 THEN
      pg_catalog.split_part(pg_catalog.host(p), '.', 1) || '.' || pg_catalog.split_part(pg_catalog.host(p), '.', 2) || '.*.*'
    ELSE
      pg_catalog.split_part(pg_catalog.host(p), ':', 1) || ':' || pg_catalog.split_part(pg_catalog.host(p), ':', 2) || ':*'
  END
$$;
ALTER FUNCTION iam.login_ip_masked(inet) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.login_ip_masked(inet) FROM PUBLIC;

-- 会话令牌摘要 → 当前有效会话（令牌未轮换 / 未作废，会话未作废未过期）；否则 NULL
CREATE OR REPLACE FUNCTION iam.login_record_current_session(p_token_hash text) RETURNS iam.admin_sessions
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  s iam.admin_sessions%ROWTYPE;
BEGIN
  IF p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN RETURN NULL; END IF;
  SELECT s2.* INTO s FROM iam.admin_session_tokens t JOIN iam.admin_sessions s2 ON s2.session_id = t.session_id
  WHERE t.token_hash = p_token_hash AND t.revoked_at IS NULL AND t.rotated_at IS NULL
    AND s2.revoked_at IS NULL AND s2.idle_expires_at > now() AND s2.absolute_expires_at > now();
  IF NOT FOUND THEN RETURN NULL; END IF;
  RETURN s;
END
$$;
ALTER FUNCTION iam.login_record_current_session(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.login_record_current_session(text) FROM PUBLIC;

-- 一个账号最近 30 天、最多 20 条登录记录（新的在前）；p_current 为当前会话时带 is_current
CREATE OR REPLACE FUNCTION iam.login_record_items(p_user uuid, p_current uuid, p_with_current boolean) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce(pg_catalog.jsonb_agg(item ORDER BY occurred_at DESC, login_id), '[]'::jsonb)
  FROM (
    SELECT r.occurred_at, r.login_id,
           pg_catalog.jsonb_build_object(
             'login_id', r.login_id, 'occurred_at', r.occurred_at, 'method', r.method,
             'device_label', r.device_label, 'ip_masked', iam.login_ip_masked(r.ip),
             'is_new_device', r.is_new_device,
             'active', coalesce(s.revoked_at IS NULL AND s.idle_expires_at > now() AND s.absolute_expires_at > now(), false))
           || CASE WHEN p_with_current THEN pg_catalog.jsonb_build_object('is_current', r.session_id = p_current)
                   ELSE '{}'::jsonb END AS item
    FROM iam.admin_login_records r
    LEFT JOIN iam.admin_sessions s ON s.session_id = r.session_id
    WHERE r.user_id = p_user AND r.occurred_at > now() - interval '30 days'
    ORDER BY r.occurred_at DESC, r.login_id
    LIMIT 20
  ) latest
$$;
ALTER FUNCTION iam.login_record_items(uuid, uuid, boolean) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.login_record_items(uuid, uuid, boolean) FROM PUBLIC;

-- 退出一个账号的电脑会话（p_keep 为保留的当前会话，可空）；写法同 011 set_own_password_without_old
CREATE OR REPLACE FUNCTION iam.login_record_revoke_sessions(p_user uuid, p_keep uuid, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  revoked_count integer;
  changed_at timestamptz := pg_catalog.clock_timestamp();
BEGIN
  UPDATE iam.admin_sessions s SET revoked_at = coalesce(s.revoked_at, greatest(changed_at, s.issued_at)),
    revoke_reason = coalesce(s.revoke_reason, p_reason)
  WHERE s.user_id = p_user AND s.session_id IS DISTINCT FROM p_keep AND s.revoked_at IS NULL;
  GET DIAGNOSTICS revoked_count = ROW_COUNT;
  UPDATE iam.admin_session_tokens t SET revoked_at = coalesce(t.revoked_at, greatest(changed_at, t.issued_at))
  FROM iam.admin_sessions s
  WHERE s.session_id = t.session_id AND s.user_id = p_user AND s.session_id IS DISTINCT FROM p_keep
    AND t.revoked_at IS NULL;
  RETURN revoked_count;
END
$$;
ALTER FUNCTION iam.login_record_revoke_sessions(uuid, uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.login_record_revoke_sessions(uuid, uuid, text) FROM PUBLIC;

-- 小程序当前人的电脑账号：只认成员影子账号；没有 / 旧后台账号 → NULL
CREATE OR REPLACE FUNCTION iam.login_record_member_account(person uuid) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT b.linked_admin_user_id FROM farm.business_users b
  WHERE b.user_id = person AND b.linked_admin_user_id IS NOT NULL
    AND iam.is_member_shadow_account(b.linked_admin_user_id)
$$;
ALTER FUNCTION iam.login_record_member_account(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.login_record_member_account(uuid) FROM PUBLIC;

-- ── 电脑端（只授 huahai_admin_login） ─────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.login_record_create(
  p_token_hash text, p_method text, p_device_label text, p_ip inet, p_device_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  s iam.admin_sessions%ROWTYPE;
  is_new boolean;
  created uuid;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_method IS NULL OR p_method NOT IN ('QR', 'SMS', 'PASSWORD')
     OR p_device_label IS NULL OR char_length(p_device_label) NOT BETWEEN 1 AND 64
     OR p_device_hash IS NULL OR p_device_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 只给刚签发的会话写（持有令牌即证明是这次登录）；同一会话只写一次
  s := iam.login_record_current_session(p_token_hash);
  IF s.session_id IS NULL OR s.issued_at < now() - interval '5 minutes' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED';
  END IF;
  -- 清理 90 天前的记录（同一时刻只一个事务清理）
  IF pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('admin-login-records-cleanup', 0)) THEN
    DELETE FROM iam.admin_login_records r WHERE r.occurred_at < now() - interval '90 days';
  END IF;
  is_new := NOT EXISTS (
    SELECT 1 FROM iam.admin_login_records r WHERE r.user_id = s.user_id AND r.device_hash = p_device_hash);
  INSERT INTO iam.admin_login_records(user_id, session_id, method, device_label, ip, device_hash,
                                      is_new_device, alert_unseen)
  VALUES (s.user_id, s.session_id, p_method, p_device_label, p_ip, p_device_hash,
          is_new, is_new AND p_method <> 'QR')
  ON CONFLICT (session_id) DO NOTHING
  RETURNING login_id INTO created;
  RETURN pg_catalog.jsonb_build_object('login_id', created, 'is_new_device', is_new);
END
$$;
ALTER FUNCTION admin_rpc.login_record_create(text, text, text, inet, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.login_record_create(text, text, text, inet, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.login_record_create(text, text, text, inet, text) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.my_login_records(p_token_hash text) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  s iam.admin_sessions%ROWTYPE;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  s := iam.login_record_current_session(p_token_hash);
  IF s.session_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED'; END IF;
  RETURN pg_catalog.jsonb_build_object('items', iam.login_record_items(s.user_id, s.session_id, true));
END
$$;
ALTER FUNCTION admin_rpc.my_login_records(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.my_login_records(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.my_login_records(text) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.revoke_my_other_sessions(p_token_hash text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  s iam.admin_sessions%ROWTYPE;
  revoked_count integer;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  s := iam.login_record_current_session(p_token_hash);
  IF s.session_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REVOKED'; END IF;
  PERFORM 1 FROM iam.admin_sessions x WHERE x.session_id = s.session_id FOR UPDATE;
  revoked_count := iam.login_record_revoke_sessions(s.user_id, s.session_id, 'SIGNED_OUT_OTHERS');
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
  VALUES (gen_random_uuid(), s.user_id::text, 'auth.session.revoke_others', s.user_id::text,
          'RECORDED', 'AUTH_OTHER_SESSIONS_REVOKED');
  RETURN revoked_count;
END
$$;
ALTER FUNCTION admin_rpc.revoke_my_other_sessions(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.revoke_my_other_sessions(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.revoke_my_other_sessions(text) TO huahai_admin_login;

-- 电脑“我的账号”的手机号行：关联了人的账号显示这个人的脱敏手机号（139****1111，同小程序 phone_binding.mask）
CREATE OR REPLACE FUNCTION admin_rpc.my_phone_masked(p_token_hash text) RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  s iam.admin_sessions%ROWTYPE;
  phone text;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  s := iam.login_record_current_session(p_token_hash);
  IF s.session_id IS NULL THEN RETURN NULL; END IF;
  SELECT b.phone INTO phone FROM farm.business_users b WHERE b.linked_admin_user_id = s.user_id
  ORDER BY b.user_id LIMIT 1;
  IF phone IS NULL OR phone = '' THEN RETURN NULL; END IF;
  RETURN pg_catalog.left(phone, 6) || '****' || pg_catalog.right(phone, 4);
END
$$;
ALTER FUNCTION admin_rpc.my_phone_masked(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.my_phone_masked(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.my_phone_masked(text) TO huahai_admin_login;

-- ── 小程序端（只授 huahai_farm_runtime，当前人 = farm.actor()） ─────────────────────────────
CREATE OR REPLACE FUNCTION farm.my_login_alert_count() RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT count(*)::integer FROM iam.admin_login_records r
  WHERE r.alert_unseen AND r.user_id = iam.login_record_member_account(farm.actor())
$$;
ALTER FUNCTION farm.my_login_alert_count() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.my_login_alert_count() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.my_login_alert_count() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.my_login_records() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  account uuid := iam.login_record_member_account(farm.actor());
BEGIN
  IF account IS NULL THEN
    RETURN pg_catalog.jsonb_build_object('items', '[]'::jsonb);
  END IF;
  UPDATE iam.admin_login_records r SET alert_unseen = false WHERE r.user_id = account AND r.alert_unseen;
  RETURN pg_catalog.jsonb_build_object('items', iam.login_record_items(account, NULL, false));
END
$$;
ALTER FUNCTION farm.my_login_records() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.my_login_records() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.my_login_records() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.sign_out_my_computers() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me uuid := farm.actor();
  account uuid := iam.login_record_member_account(me);
  revoked_count integer;
BEGIN
  IF account IS NULL THEN RETURN 0; END IF;
  revoked_count := iam.login_record_revoke_sessions(account, NULL, 'SIGNED_OUT_FROM_MINIAPP');
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
  VALUES (gen_random_uuid(), account::text, 'auth.session.revoke_all_from_miniapp', account::text,
          'RECORDED', 'AUTH_SESSIONS_REVOKED_FROM_MINIAPP');
  RETURN revoked_count;
END
$$;
ALTER FUNCTION farm.sign_out_my_computers() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.sign_out_my_computers() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.sign_out_my_computers() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.set_my_computer_password(p_phone_hash text, p_password_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me uuid := farm.actor();
  person farm.business_users%ROWTYPE;
  admin_id uuid;
  viewer_role uuid;
  membership record;
  revoked_count integer := 0;
BEGIN
  IF p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%'
     OR (p_phone_hash IS NOT NULL AND p_phone_hash !~ '^[0-9a-f]{64}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 只对手机号已验证、至少一家在用公司的人开放（与扫码登录同一判定）
  IF me IS NULL OR NOT iam.qr_login_person_allowed(me) THEN
    RETURN pg_catalog.jsonb_build_object('error', 'PASSWORD_NOT_ALLOWED');
  END IF;
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = me;
  -- 与 011 开通 / 015 按需建账 / 019 换号同一把手机号锁
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || person.phone, 0));
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = me FOR UPDATE;
  -- 加锁后再核对一次（锁前到锁后之间可能被停用 / 退出公司）：建账号和改密码都以此为准
  IF person.status <> 'ACTIVE' OR person.phone IS NULL OR person.phone_verified_at IS NULL
     OR NOT iam.qr_login_person_allowed(me) THEN
    RETURN pg_catalog.jsonb_build_object('error', 'PASSWORD_NOT_ALLOWED');
  END IF;

  admin_id := person.linked_admin_user_id;
  IF admin_id IS NULL THEN
    -- 还没有电脑账号：建成员影子账号（同 015 admin_rpc.ensure_member_shadow_account 的建账部分）
    IF p_phone_hash IS NULL THEN
      RETURN pg_catalog.jsonb_build_object('error', 'PHONE_HASH_REQUIRED');
    END IF;
    IF EXISTS (SELECT 1 FROM iam.phone_identities i WHERE i.phone_hash = p_phone_hash)
       OR EXISTS (SELECT 1 FROM iam.admin_users u WHERE lower(u.login_name::text) = lower('sms_' || p_phone_hash)) THEN
      RETURN pg_catalog.jsonb_build_object('error', 'PASSWORD_NOT_ALLOWED');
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
    FOR membership IN
      SELECT m.organization_id, bool_or(m.status = 'ACTIVE') AS active
      FROM farm.company_memberships m WHERE m.user_id = person.user_id
      GROUP BY m.organization_id ORDER BY m.organization_id
    LOOP
      PERFORM admin_rpc.sync_member_shadow_scope(admin_id, membership.organization_id, membership.active);
    END LOOP;
  ELSE
    -- 旧后台账号在电脑上改密码；停用的账号不设
    IF NOT iam.is_member_shadow_account(admin_id)
       OR NOT EXISTS (SELECT 1 FROM iam.admin_users u WHERE u.user_id = admin_id AND u.status = 'ACTIVE') THEN
      RETURN pg_catalog.jsonb_build_object('error', 'PASSWORD_NOT_ALLOWED');
    END IF;
    UPDATE iam.admin_users u SET password_hash = p_password_hash, password_changed_at = now(), updated_at = now()
    WHERE u.user_id = admin_id;
    -- 与电脑上改密码一致：这个人的电脑会话全部退出（小程序会话不受影响）
    revoked_count := iam.login_record_revoke_sessions(admin_id, NULL, 'PASSWORD_CHANGED');
  END IF;
  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
  VALUES (gen_random_uuid(), admin_id::text, 'auth.password.set', admin_id::text,
          'RECORDED', 'AUTH_PASSWORD_SET_FROM_MINIAPP');
  RETURN pg_catalog.jsonb_build_object('ok', true, 'revoked', revoked_count);
END
$$;
ALTER FUNCTION farm.set_my_computer_password(text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.set_my_computer_password(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.set_my_computer_password(text, text) TO huahai_farm_runtime;

COMMIT;
