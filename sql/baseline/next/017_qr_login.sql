-- 电脑后台微信扫码登录（2026-11-24，用户系统简化第二期 Task 1，计划见 docs/plans/USER_SYSTEM_PHASE2_PLAN_20261124.md；
-- 设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md §5.7 / §7.3 / §7.4 / §12-17）：
--   iam.qr_login_challenges   一次性扫码挑战。只存发起浏览器 Cookie 的摘要（browser_hash），不存 Cookie 原值；
--                             短码 8 位（无易混字符），在未结束的挑战里唯一；创建后 120 秒过期。
--                             状态 PENDING → SCANNED → CONFIRMED → CONSUMED，或 CANCELLED / EXPIRED；
--                             所有状态变化都在行锁下原子完成；只有扫到它的人能确认 / 取消。
--                             scanned_by 是 farm.business_users.user_id，故意不建外键（不进入 012 “有历史”的外键扫描）。
--   电脑（匿名，huahai_admin_login）：
--     admin_rpc.qr_login_create(code, browser_hash)          建挑战；短码被未结束的挑战占用时返回 NULL（调用方换码重试）
--     admin_rpc.qr_login_poll(challenge_id, browser_hash)     浏览器摘要不符 → NOT_FOUND；过期 → 标 EXPIRED；
--                                                             CONFIRMED 时返回确认人的手机号 / 关联账号，供签发电脑会话
--     admin_rpc.qr_login_consume(challenge_id, browser_hash, admin_user_id)
--                                                             CONFIRMED 且未过期 → CONSUMED（只成功一次）
--     admin_rpc.qr_login_refuse(challenge_id, browser_hash)  确认人的电脑账号不可用 → CONFIRMED 改 EXPIRED
--   小程序（huahai_farm_runtime，当前人 = farm.actor()）：
--     farm.qr_login_scan(code) / farm.qr_login_confirm(code) / farm.qr_login_cancel(code)
--       当前人须在用、手机号已验证、至少一家在用成员关系，否则 QR_NOT_ALLOWED；
--       挑战已被别人扫 / 过期 / 已用 / 不是本人扫的 → QR_UNAVAILABLE。错误以 {"error": ...} 返回（过期标记随事务提交）。
-- 新对象属主 huahai_admin_rpc_owner（表与函数），新函数 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，
-- admin_rpc.* 只授 huahai_admin_login，farm.qr_login_* 只授 huahai_farm_runtime；不授 BYPASSRLS。
-- 读 farm.business_users / farm.company_memberships 沿用 huahai_admin_rpc_owner 已有的读授权与行级策略
-- （trusted_admin_identity_bridge / company_member_access_lookup），不补授权。可重复执行。
-- 回退：sql/baseline/next/rollback/017_qr_login_down.sql（删函数与挑战表）
BEGIN;

CREATE TABLE IF NOT EXISTS iam.qr_login_challenges (
  challenge_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  short_code text NOT NULL CHECK (short_code ~ '^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{8}$'),
  browser_hash text NOT NULL CHECK (browser_hash ~ '^[0-9a-f]{64}$'),
  status text NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING', 'SCANNED', 'CONFIRMED', 'CONSUMED', 'CANCELLED', 'EXPIRED')),
  scanned_by uuid,
  admin_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  scanned_at timestamptz,
  confirmed_at timestamptz,
  finished_at timestamptz,
  CHECK (expires_at > created_at),
  CHECK (status IN ('PENDING', 'EXPIRED') OR scanned_by IS NOT NULL)
);
ALTER TABLE iam.qr_login_challenges OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON TABLE iam.qr_login_challenges FROM PUBLIC;
CREATE UNIQUE INDEX IF NOT EXISTS qr_login_challenges_live_code
  ON iam.qr_login_challenges (short_code) WHERE status IN ('PENDING', 'SCANNED', 'CONFIRMED');
CREATE INDEX IF NOT EXISTS qr_login_challenges_created ON iam.qr_login_challenges (created_at);

-- 能扫码 / 确认的人：在用、手机号已验证、至少一家在用成员关系
CREATE OR REPLACE FUNCTION iam.qr_login_person_allowed(person uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (
    SELECT 1 FROM farm.business_users b
    WHERE b.user_id = person AND b.status = 'ACTIVE' AND b.phone IS NOT NULL AND b.phone_verified_at IS NOT NULL
      AND EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = b.user_id AND m.status = 'ACTIVE'))
$$;
ALTER FUNCTION iam.qr_login_person_allowed(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.qr_login_person_allowed(uuid) FROM PUBLIC;

-- ── 电脑端（匿名，只授 huahai_admin_login） ─────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.qr_login_create(p_code text, p_browser_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  created iam.qr_login_challenges%ROWTYPE;
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_code IS NULL OR p_code !~ '^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{8}$'
     OR p_browser_hash IS NULL OR p_browser_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 同码的旧挑战已过期但还没标记时先标掉，让出短码
  UPDATE iam.qr_login_challenges c SET status = 'EXPIRED', finished_at = now()
  WHERE c.short_code = p_code AND c.status IN ('PENDING', 'SCANNED', 'CONFIRMED') AND c.expires_at <= now();
  -- 清理一天前的挑战（同一时刻只一个事务清理，避免互相等待）
  IF pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('qr-login-cleanup', 0)) THEN
    DELETE FROM iam.qr_login_challenges c WHERE c.created_at < now() - interval '1 day';
  END IF;
  INSERT INTO iam.qr_login_challenges(short_code, browser_hash, expires_at)
  VALUES (p_code, p_browser_hash, now() + interval '120 seconds')
  ON CONFLICT (short_code) WHERE status IN ('PENDING', 'SCANNED', 'CONFIRMED') DO NOTHING
  RETURNING * INTO created;
  IF NOT FOUND THEN RETURN NULL; END IF;
  RETURN pg_catalog.jsonb_build_object('challenge_id', created.challenge_id, 'expires_at', created.expires_at);
END
$$;
ALTER FUNCTION admin_rpc.qr_login_create(text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.qr_login_create(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.qr_login_create(text, text) TO huahai_admin_login;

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

CREATE OR REPLACE FUNCTION admin_rpc.qr_login_consume(p_challenge_id uuid, p_browser_hash text, p_admin_user_id uuid)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  IF p_admin_user_id IS NULL THEN RETURN false; END IF;
  UPDATE iam.qr_login_challenges q
  SET status = 'CONSUMED', admin_user_id = p_admin_user_id, finished_at = now()
  WHERE q.challenge_id = p_challenge_id AND q.browser_hash = p_browser_hash
    AND q.status = 'CONFIRMED' AND q.expires_at > now();
  RETURN FOUND;
END
$$;
ALTER FUNCTION admin_rpc.qr_login_consume(uuid, text, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.qr_login_consume(uuid, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.qr_login_consume(uuid, text, uuid) TO huahai_admin_login;

-- 确认人的电脑账号不可用（永久拒绝）：CONFIRMED → EXPIRED，之后轮询不再反复尝试建账号
CREATE OR REPLACE FUNCTION admin_rpc.qr_login_refuse(p_challenge_id uuid, p_browser_hash text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF session_user <> 'huahai_admin_login' THEN
    RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN';
  END IF;
  UPDATE iam.qr_login_challenges q SET status = 'EXPIRED', finished_at = now()
  WHERE q.challenge_id = p_challenge_id AND q.browser_hash = p_browser_hash AND q.status = 'CONFIRMED';
  RETURN FOUND;
END
$$;
ALTER FUNCTION admin_rpc.qr_login_refuse(uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.qr_login_refuse(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.qr_login_refuse(uuid, text) TO huahai_admin_login;

-- ── 小程序端（只授 huahai_farm_runtime，当前人 = farm.actor()） ─────────────────────────────
-- 按短码锁住未结束的挑战；已过期的顺手标 EXPIRED 并当作没有
CREATE OR REPLACE FUNCTION iam.qr_login_live(p_code text) RETURNS iam.qr_login_challenges
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  c iam.qr_login_challenges%ROWTYPE;
BEGIN
  SELECT * INTO c FROM iam.qr_login_challenges q
  WHERE q.short_code = pg_catalog.upper(p_code) AND q.status IN ('PENDING', 'SCANNED', 'CONFIRMED') FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF c.expires_at <= now() THEN
    UPDATE iam.qr_login_challenges q SET status = 'EXPIRED', finished_at = now() WHERE q.challenge_id = c.challenge_id;
    RETURN NULL;
  END IF;
  RETURN c;
END
$$;
ALTER FUNCTION iam.qr_login_live(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.qr_login_live(text) FROM PUBLIC;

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

CREATE OR REPLACE FUNCTION farm.qr_login_cancel(p_code text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me uuid := farm.actor();
  c iam.qr_login_challenges%ROWTYPE;
BEGIN
  IF me IS NULL THEN
    RETURN pg_catalog.jsonb_build_object('error', 'QR_NOT_ALLOWED');
  END IF;
  c := iam.qr_login_live(p_code);
  IF c.challenge_id IS NULL OR c.status <> 'SCANNED' OR c.scanned_by IS DISTINCT FROM me THEN
    RETURN pg_catalog.jsonb_build_object('error', 'QR_UNAVAILABLE');
  END IF;
  UPDATE iam.qr_login_challenges q SET status = 'CANCELLED', finished_at = now() WHERE q.challenge_id = c.challenge_id;
  RETURN pg_catalog.jsonb_build_object('status', 'CANCELLED');
END
$$;
ALTER FUNCTION farm.qr_login_cancel(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.qr_login_cancel(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.qr_login_cancel(text) TO huahai_farm_runtime;

COMMIT;
