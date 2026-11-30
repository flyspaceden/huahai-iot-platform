-- 076：保险公司查看授权第 4 期——给保险公司的人发预警提醒：绑定、订阅额度、发送记录三张平台级表和配套函数
--   （计划 docs/plans/INSURER_ACCESS_PHASE4_PLAN_20261129.md Task 1，设计 docs/plans/INSURER_ACCESS_DESIGN_20261128.md §10、§12.2 六）。
--   保险公司的人不是养殖公司成员：他们的服务号绑定、小程序订阅额度、预警发送记录都单独存在平台级的新表里，
--   不进 farm.alert_channel_bindings / farm.pond_alert_subscriptions / farm.alert_deliveries，也不写 farm.alert_logs，
--   养殖公司在任何页面都看不到保险公司的人。
--
--   表（farm 模式，属主 huahai_owner，不开行级安全，REVOKE ALL FROM PUBLIC 与 huahai_farm_runtime；
--   运行账号读写一律经下面的函数）：
--   farm.insurer_channel_bindings     保险人员的服务号绑定：主键 (user_id, channel)，channel 只能是 WECHAT_OA；
--                                     唯一 (channel, appid, external_id)（一个 openid 只能绑一个人）；subscribed 是否关注
--   farm.insurer_alert_subscriptions  小程序订阅授权结果：主键 (user_id, grant_id, template_id)，grant_id 是客户端
--                                     这次授权的操作编号（重复提交不重复记）；result accept / reject / ban / filter；
--                                     available 剩余次数（accept 记 1，其余记 0）
--   farm.insurer_alert_deliveries     保险接收人的预警发送记录：唯一 (alert_id, user_id, channel, purpose)；
--                                     外键 (organization_id, alert_id) → farm.alerts；credit_grant_id / credit_template_id
--                                     记小程序这次扣的是哪一条订阅额度（失败时还回去）
--
--   保险人员自己用的函数（属主 huahai_owner，只授 huahai_farm_runtime；按 farm.actor() 与 farm.current_insurer() 认人，
--   不是在用保险人员一律 HUAI_REASON:RESOURCE_NOT_FOUND）：
--   farm.insurer_my_channels(p_miniapp_appid, p_template_ids) → {alert_push, oa:{bound, subscribed, bound_at},
--        miniapp_remaining}；miniapp_remaining = 这些模板里 accept 且 available > 0 的额度总数
--        （p_miniapp_appid / p_template_ids 为 NULL 表示不限）
--   farm.insurer_set_alert_push(p_on)        改自己的 alert_push
--   farm.insurer_oa_bind(p_appid, p_openid, p_subscribed)  绑定或换绑自己的；openid 已在别人名下 → {error:"TAKEN"}
--   farm.insurer_oa_unbind()                 删自己的绑定
--   farm.insurer_save_subscription(p_grant, p_appid, p_results)  记一次订阅授权结果 {模板编号: 结果}
--   以上四个写函数返回 farm.insurer_my_channels(…) 的形状（set_alert_push / oa_bind / oa_unbind 不限小程序和模板，
--   save_subscription 限本次的小程序、不限模板）；接口层要按配置的模板重新取时自己再调 insurer_my_channels。
--
--   通知进程用的函数（属主 huahai_owner，只授 huahai_farm_runtime；都先核对预警 / 发送记录属于 farm.company()，
--   不属于什么都不做、返回 0 / [] / NULL）：
--   farm.insurer_alert_enqueue(p_alert, p_purpose)  只处理水质预警和 OPEN / ESCALATE / RECOVER，其余返回 0；
--        OPEN / ESCALATE 的接收人 = 此刻在用的保险公司、在用人员、在用业务人员、alert_push 为真、
--        对这口塘有此刻生效且含 ALERTS 的授权；RECOVER 的接收人 = 这条预警 OPEN 已 SENT（任一通道）的人。
--        每人两行（MINIAPP、WECHAT_OA），ON CONFLICT DO NOTHING，返回新插入的行数
--   farm.insurer_alert_due(p_limit)        本公司到期该发的行（PENDING，或 FAILED 且 attempts < 3 且到了
--        next_attempt_at），严重的在前，[{delivery_id}]；取行前先收尾：超过 30 分钟仍是 SENDING 的行
--        （reserve 之后进程崩溃）改成 FAILED / UNKNOWN_RESULT、next_attempt_at=NULL，不再重试、小程序额度不还
--   farm.insurer_alert_reserve(p_delivery, p_miniapp_appid, p_oa_appid, p_template_id)
--        再判一次资格和预警状态，不该发置 SKIPPED 并返回 {skipped: 原因}（INACTIVE / PUSH_OFF / NO_ACCESS /
--        ALERT_ENDED / NOT_CONFIGURED（该通道 appid 或模板传 NULL，不扣额度）/ NOT_BOUND / NO_CREDIT）；
--        该发置 SENDING、attempts+1，返回 {channel, purpose, to, alert:{…}}；
--        小程序通道在这里扣一个额度；不在到期状态（已在发送中 / 已发 / 已跳过）返回 NULL
--   farm.insurer_alert_finish(p_delivery, p_status, p_reason, p_message_id)  回写 SENT / FAILED（失败 60 秒后重试；
--        p_reason = 'NOT_CONFIGURED' 不设 next_attempt_at，以后不再取到）；小程序失败把额度还回去
--
--   改动的已有函数：
--   farm.runtime_task_scopes   取 042 的定义逐字保留，只在 notifications 分支末尾加一支“这家公司有到期的
--                              insurer_alert_deliveries”（否则失败重试的行等不到下一轮）。属主、SECURITY DEFINER、
--                              search_path、授权（CREATE OR REPLACE 保留）不变。已核对：它不在历史投影函数指纹契约
--                              清单内（sql/postgresql/farm/150_history_projection.sql 及 024 / 073 的重新批准都没有它），
--                              043–073 也没有再重定义过它。
--   admin_rpc.insurer_member_list  取 070 的定义，每个 Member 多两项 alert_push、oa_bound；属主、授权不变。
--   admin_rpc.insurer_member_unbind_wechat  取 074 的定义逐字保留，只在解除微信身份之后加两步：删这个人的
--                              farm.insurer_channel_bindings 行（换了微信，旧微信不再收提醒）；按 linked_admin_user_id
--                              找到他的保险电脑账号（替身账号）并用 admin_rpc.revoke_user_sessions 作废全部电脑会话；
--                              属主、授权不变。
--   补充授权：huahai_admin_rpc_owner 对 farm.insurer_channel_bindings 的 SELECT (user_id, channel)（人员列表算 oa_bound）
--   和 DELETE（后台解除微信绑定时删服务号绑定）。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC。
-- 依赖 005（farm.alerts）、042（runtime_task_scopes 原文）、070（保险公司表、farm.insurer_grant_unit_rows）、
-- 072（farm.current_insurer）、074（admin_rpc.insurer_member_unbind_wechat 原文）；不依赖 075。
-- 不改 farm.can_read_unit，不在历史投影函数指纹契约内。
-- 只加不删已有数据，可重复执行（077 已执行时拒绝重跑，免得把 077 改写的函数写回旧版）。
-- 回退：sql/baseline/next/rollback/076_insurer_alert_push_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：074 必须已执行（下面改写的 admin_rpc.insurer_member_unbind_wechat 调 074 的
-- farm.insurer_person_unbind_wechat；plpgsql 建函数时不校验被调函数，所以在这里先核）
DO $$
BEGIN
  IF to_regprocedure('farm.insurer_person_unbind_wechat(uuid)') IS NULL THEN
    RAISE EXCEPTION '076 被拒绝：074 尚未执行，先执行 074' USING ERRCODE = '55000';
  END IF;
  -- 077 已执行时重跑 076 会把 farm.insurer_alert_finish 写回不认 FAILED_FINAL、不回写已取消关注的旧版
  IF to_regclass('iam.insurer_display_accounts') IS NOT NULL THEN
    RAISE EXCEPTION '076 被拒绝：077 已执行，重跑 076 会覆盖 077 的函数' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 表 ───────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.insurer_channel_bindings (
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    channel text NOT NULL CONSTRAINT insurer_channel_bindings_channel_check CHECK (channel = 'WECHAT_OA'),
    appid text NOT NULL CONSTRAINT insurer_channel_bindings_appid_check CHECK (length(appid) BETWEEN 1 AND 64),
    external_id text NOT NULL
      CONSTRAINT insurer_channel_bindings_external_id_check CHECK (length(external_id) BETWEEN 1 AND 200),
    subscribed boolean NOT NULL DEFAULT true,
    bound_at timestamptz NOT NULL DEFAULT now(),
    checked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, channel),
    CONSTRAINT insurer_channel_bindings_external_key UNIQUE (channel, appid, external_id)
);
COMMENT ON TABLE farm.insurer_channel_bindings IS '保险人员的服务号绑定（平台级，不进养殖公司的 alert_channel_bindings）';

CREATE TABLE IF NOT EXISTS farm.insurer_alert_subscriptions (
    grant_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    appid text NOT NULL CONSTRAINT insurer_alert_subscriptions_appid_check CHECK (length(appid) BETWEEN 1 AND 64),
    template_id text NOT NULL
      CONSTRAINT insurer_alert_subscriptions_template_check CHECK (length(template_id) BETWEEN 1 AND 128),
    result text NOT NULL
      CONSTRAINT insurer_alert_subscriptions_result_check CHECK (result IN ('accept', 'reject', 'ban', 'filter')),
    available integer NOT NULL DEFAULT 0 CONSTRAINT insurer_alert_subscriptions_available_check CHECK (available >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, grant_id, template_id)
);
CREATE INDEX IF NOT EXISTS insurer_alert_subscriptions_credit_idx
  ON farm.insurer_alert_subscriptions (user_id, appid, template_id, created_at) WHERE available > 0;
COMMENT ON TABLE farm.insurer_alert_subscriptions IS '保险人员的小程序订阅授权结果与剩余次数（平台级）';

CREATE TABLE IF NOT EXISTS farm.insurer_alert_deliveries (
    delivery_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id uuid NOT NULL,
    organization_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    insurer_id uuid NOT NULL REFERENCES farm.insurers(insurer_id),
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    channel text NOT NULL CONSTRAINT insurer_alert_deliveries_channel_check CHECK (channel IN ('MINIAPP', 'WECHAT_OA')),
    purpose text NOT NULL
      CONSTRAINT insurer_alert_deliveries_purpose_check CHECK (purpose IN ('OPEN', 'ESCALATE', 'RECOVER')),
    status text NOT NULL DEFAULT 'PENDING' CONSTRAINT insurer_alert_deliveries_status_check
      CHECK (status IN ('PENDING', 'SENDING', 'SENT', 'FAILED', 'SKIPPED')),
    reason_code text,
    attempts integer NOT NULL DEFAULT 0 CONSTRAINT insurer_alert_deliveries_attempts_check CHECK (attempts >= 0),
    provider_message_id text,
    next_attempt_at timestamptz,
    credit_grant_id uuid,
    credit_template_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT insurer_alert_deliveries_once_key UNIQUE (alert_id, user_id, channel, purpose),
    CONSTRAINT insurer_alert_deliveries_alert_fkey FOREIGN KEY (organization_id, alert_id)
      REFERENCES farm.alerts(organization_id, alert_id)
);
CREATE INDEX IF NOT EXISTS insurer_alert_deliveries_due_idx
  ON farm.insurer_alert_deliveries (organization_id, status, next_attempt_at);
COMMENT ON TABLE farm.insurer_alert_deliveries IS
  '保险接收人的预警发送记录（平台级，不进养殖公司的 alert_deliveries，养殖公司看不到）';

ALTER TABLE farm.insurer_channel_bindings OWNER TO huahai_owner;
ALTER TABLE farm.insurer_alert_subscriptions OWNER TO huahai_owner;
ALTER TABLE farm.insurer_alert_deliveries OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.insurer_channel_bindings, farm.insurer_alert_subscriptions, farm.insurer_alert_deliveries
  FROM PUBLIC;
-- 运行账号不能直接读写这三张表
REVOKE ALL ON TABLE farm.insurer_channel_bindings, farm.insurer_alert_subscriptions, farm.insurer_alert_deliveries
  FROM huahai_farm_runtime;
-- 后台人员列表要显示“已绑定服务号”
GRANT SELECT (user_id, channel) ON TABLE farm.insurer_channel_bindings TO huahai_admin_rpc_owner;

-- ── 内部：当前保险人员（不是在用保险人员 → RESOURCE_NOT_FOUND） ───────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_me() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me jsonb := farm.current_insurer();
BEGIN
  IF me IS NULL OR farm.actor() IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN me;
END
$$;
ALTER FUNCTION farm.insurer_me() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_me() FROM PUBLIC;

-- ── 内部：返回形状（按人算，不做身份判断；只给下面的函数用） ─────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_channels_json(p_user uuid, p_miniapp_appid text, p_template_ids text[])
RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'alert_push', coalesce((SELECT m.alert_push FROM farm.insurer_members m
                            WHERE m.user_id = p_user AND m.status = 'ACTIVE'
                            ORDER BY m.insurer_member_id LIMIT 1), false),
    'oa', coalesce((SELECT jsonb_build_object('bound', true, 'subscribed', b.subscribed, 'bound_at', b.bound_at)
                    FROM farm.insurer_channel_bindings b WHERE b.user_id = p_user AND b.channel = 'WECHAT_OA'),
                   jsonb_build_object('bound', false, 'subscribed', false, 'bound_at', NULL)),
    'miniapp_remaining', (SELECT coalesce(sum(s.available), 0)::integer FROM farm.insurer_alert_subscriptions s
                          WHERE s.user_id = p_user AND s.result = 'accept' AND s.available > 0
                            AND (p_miniapp_appid IS NULL OR s.appid = p_miniapp_appid)
                            AND (p_template_ids IS NULL OR s.template_id = ANY (p_template_ids))))
$$;
ALTER FUNCTION farm.insurer_channels_json(uuid, text, text[]) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_channels_json(uuid, text, text[]) FROM PUBLIC;

-- ── 保险人员自己用的函数 ──────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_my_channels(p_miniapp_appid text, p_template_ids text[]) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM farm.insurer_me();
  RETURN farm.insurer_channels_json(farm.actor(), p_miniapp_appid, p_template_ids);
END
$$;
ALTER FUNCTION farm.insurer_my_channels(text, text[]) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_my_channels(text, text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_my_channels(text, text[]) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_set_alert_push(p_on boolean) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me jsonb := farm.insurer_me();
BEGIN
  IF p_on IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  UPDATE farm.insurer_members m SET alert_push = p_on, updated_by = farm.actor(), updated_at = now()
  WHERE m.insurer_member_id = (me ->> 'insurer_member_id')::uuid AND m.alert_push IS DISTINCT FROM p_on;
  RETURN farm.insurer_channels_json(farm.actor(), NULL, NULL);
END
$$;
ALTER FUNCTION farm.insurer_set_alert_push(boolean) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_set_alert_push(boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_set_alert_push(boolean) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_oa_bind(p_appid text, p_openid text, p_subscribed boolean) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_appid text := btrim(coalesce(p_appid, ''));
  v_openid text := btrim(coalesce(p_openid, ''));
BEGIN
  PERFORM farm.insurer_me();
  actor := farm.actor();
  IF length(v_appid) NOT BETWEEN 1 AND 64 OR length(v_openid) NOT BETWEEN 1 AND 200 OR p_subscribed IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 同一个 openid 的并发绑定串行化，先判后写
  PERFORM pg_advisory_xact_lock(hashtextextended('insurer-oa-bind:' || v_appid || ':' || v_openid, 0));
  IF EXISTS (SELECT 1 FROM farm.insurer_channel_bindings b WHERE b.channel = 'WECHAT_OA' AND b.appid = v_appid
             AND b.external_id = v_openid AND b.user_id <> actor) THEN
    RETURN jsonb_build_object('error', 'TAKEN');
  END IF;
  INSERT INTO farm.insurer_channel_bindings AS b (user_id, channel, appid, external_id, subscribed, bound_at, checked_at)
  VALUES (actor, 'WECHAT_OA', v_appid, v_openid, p_subscribed, now(), now())
  ON CONFLICT (user_id, channel) DO UPDATE
    SET appid = EXCLUDED.appid, external_id = EXCLUDED.external_id, subscribed = EXCLUDED.subscribed,
        bound_at = CASE WHEN b.appid = EXCLUDED.appid AND b.external_id = EXCLUDED.external_id
                        THEN b.bound_at ELSE EXCLUDED.bound_at END,
        checked_at = EXCLUDED.checked_at;
  RETURN farm.insurer_channels_json(actor, NULL, NULL);
END
$$;
ALTER FUNCTION farm.insurer_oa_bind(text, text, boolean) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_oa_bind(text, text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_oa_bind(text, text, boolean) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_oa_unbind() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM farm.insurer_me();
  DELETE FROM farm.insurer_channel_bindings b WHERE b.user_id = farm.actor() AND b.channel = 'WECHAT_OA';
  RETURN farm.insurer_channels_json(farm.actor(), NULL, NULL);
END
$$;
ALTER FUNCTION farm.insurer_oa_unbind() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_oa_unbind() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_oa_unbind() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_save_subscription(p_grant uuid, p_appid text, p_results jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  v_appid text := btrim(coalesce(p_appid, ''));
BEGIN
  PERFORM farm.insurer_me();
  IF p_grant IS NULL OR length(v_appid) NOT BETWEEN 1 AND 64 OR jsonb_typeof(p_results) IS DISTINCT FROM 'object'
     OR (SELECT count(*) FROM jsonb_object_keys(p_results)) NOT BETWEEN 1 AND 20
     OR EXISTS (SELECT 1 FROM jsonb_each(p_results) e
                WHERE length(e.key) NOT BETWEEN 1 AND 128 OR jsonb_typeof(e.value) <> 'string'
                   OR (e.value #>> '{}') NOT IN ('accept', 'reject', 'ban', 'filter')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  INSERT INTO farm.insurer_alert_subscriptions (grant_id, user_id, appid, template_id, result, available)
  SELECT p_grant, farm.actor(), v_appid, e.key, e.value #>> '{}',
         CASE WHEN e.value #>> '{}' = 'accept' THEN 1 ELSE 0 END
  FROM jsonb_each(p_results) e
  ON CONFLICT (user_id, grant_id, template_id) DO NOTHING;
  RETURN farm.insurer_channels_json(farm.actor(), v_appid, NULL);
END
$$;
ALTER FUNCTION farm.insurer_save_subscription(uuid, text, jsonb) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_save_subscription(uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_save_subscription(uuid, text, jsonb) TO huahai_farm_runtime;

-- ── 内部：这个人此刻能不能收到这口塘的预警提醒（返回 NULL 表示能，否则返回原因） ─────────────────
CREATE OR REPLACE FUNCTION farm.insurer_alert_block_reason(p_insurer uuid, p_user uuid, p_unit uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT CASE
    WHEN NOT EXISTS (SELECT 1 FROM farm.insurer_members m
                     JOIN farm.insurers i ON i.insurer_id = m.insurer_id AND i.status = 'ACTIVE'
                     JOIN farm.business_users b ON b.user_id = m.user_id AND b.status = 'ACTIVE'
                     WHERE m.insurer_id = p_insurer AND m.user_id = p_user AND m.status = 'ACTIVE') THEN 'INACTIVE'
    WHEN NOT EXISTS (SELECT 1 FROM farm.insurer_members m
                     WHERE m.insurer_id = p_insurer AND m.user_id = p_user AND m.alert_push) THEN 'PUSH_OFF'
    WHEN NOT EXISTS (SELECT 1 FROM farm.insurer_grant_unit_rows(p_insurer) r
                     WHERE r.unit_id = p_unit AND 'ALERTS' = ANY (r.categories)
                       AND r.valid_from <= now() AND now() < r.valid_until) THEN 'NO_ACCESS'
  END
$$;
ALTER FUNCTION farm.insurer_alert_block_reason(uuid, uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_block_reason(uuid, uuid, uuid) FROM PUBLIC;

-- ── 通知进程用的函数 ──────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_alert_enqueue(p_alert uuid, p_purpose text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  a farm.alerts%ROWTYPE;
  n integer;
BEGIN
  IF p_purpose IS NULL OR p_purpose NOT IN ('OPEN', 'ESCALATE', 'RECOVER') OR farm.company() IS NULL THEN
    RETURN 0;
  END IF;
  SELECT * INTO a FROM farm.alerts x
  WHERE x.alert_id = p_alert AND x.organization_id = farm.company() AND x.kind = 'WATER' AND x.unit_id IS NOT NULL;
  IF NOT FOUND THEN RETURN 0; END IF;

  WITH people AS (
    SELECT DISTINCT m.insurer_id, m.user_id
    FROM farm.insurer_members m
    WHERE p_purpose IN ('OPEN', 'ESCALATE') AND m.status = 'ACTIVE'
      AND farm.insurer_alert_block_reason(m.insurer_id, m.user_id, a.unit_id) IS NULL
    UNION
    SELECT DISTINCT d.insurer_id, d.user_id
    FROM farm.insurer_alert_deliveries d
    WHERE p_purpose = 'RECOVER' AND d.alert_id = a.alert_id AND d.organization_id = a.organization_id
      AND d.purpose = 'OPEN' AND d.status = 'SENT'
  ), ins AS (
    INSERT INTO farm.insurer_alert_deliveries (alert_id, organization_id, unit_id, insurer_id, user_id, channel, purpose)
    SELECT a.alert_id, a.organization_id, a.unit_id, p.insurer_id, p.user_id, ch.channel, p_purpose
    FROM people p CROSS JOIN (VALUES ('MINIAPP'), ('WECHAT_OA')) AS ch(channel)
    ON CONFLICT (alert_id, user_id, channel, purpose) DO NOTHING
    RETURNING 1)
  SELECT count(*)::integer INTO n FROM ins;
  RETURN n;
END
$$;
ALTER FUNCTION farm.insurer_alert_enqueue(uuid, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_enqueue(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_enqueue(uuid, text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_alert_due(p_limit integer) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF farm.company() IS NULL THEN RETURN '[]'::jsonb; END IF;
  -- 收尾：reserve 之后进程没回写（超过 30 分钟仍是 SENDING）→ 结果未知，记 FAILED / UNKNOWN_RESULT，
  -- 不再重试（宁可漏发也不重复发）；小程序额度不还（微信可能已经扣了）
  UPDATE farm.insurer_alert_deliveries d
  SET status = 'FAILED', reason_code = 'UNKNOWN_RESULT', next_attempt_at = NULL,
      credit_grant_id = NULL, credit_template_id = NULL, updated_at = now()
  WHERE d.organization_id = farm.company() AND d.status = 'SENDING'
    AND d.updated_at <= now() - interval '30 minutes';
  RETURN (
    SELECT coalesce(jsonb_agg(jsonb_build_object('delivery_id', x.delivery_id) ORDER BY x.critical DESC,
                              x.created_at, x.delivery_id), '[]'::jsonb)
    FROM (SELECT d.delivery_id, d.created_at, a.severity = 'CRITICAL' AS critical
          FROM farm.insurer_alert_deliveries d
          JOIN farm.alerts a ON a.organization_id = d.organization_id AND a.alert_id = d.alert_id
          WHERE d.organization_id = farm.company()
            AND (d.status = 'PENDING'
                 OR (d.status = 'FAILED' AND d.attempts < 3 AND d.next_attempt_at <= now()))
          ORDER BY a.severity = 'CRITICAL' DESC, d.created_at, d.delivery_id
          LIMIT greatest(least(coalesce(p_limit, 50), 500), 1)) x);
END
$$;
ALTER FUNCTION farm.insurer_alert_due(integer) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_due(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_due(integer) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_alert_reserve(
    p_delivery uuid, p_miniapp_appid text, p_oa_appid text, p_template_id text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  d farm.insurer_alert_deliveries%ROWTYPE;
  a farm.alerts%ROWTYPE;
  reason text;
  v_to text;
  credit farm.insurer_alert_subscriptions%ROWTYPE;
BEGIN
  IF farm.company() IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO d FROM farm.insurer_alert_deliveries x
  WHERE x.delivery_id = p_delivery AND x.organization_id = farm.company()
    AND (x.status = 'PENDING' OR (x.status = 'FAILED' AND x.attempts < 3 AND x.next_attempt_at <= now()))
  FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT * INTO a FROM farm.alerts x WHERE x.organization_id = d.organization_id AND x.alert_id = d.alert_id;

  reason := farm.insurer_alert_block_reason(d.insurer_id, d.user_id, d.unit_id);
  IF reason IS NULL AND d.purpose IN ('OPEN', 'ESCALATE') AND a.condition <> 'ACTIVE' THEN
    reason := 'ALERT_ENDED';
  END IF;
  -- 通道没配置（通知进程传 NULL）：记 NOT_CONFIGURED，不扣额度，以后不再取到
  IF reason IS NULL AND ((d.channel = 'WECHAT_OA' AND p_oa_appid IS NULL)
      OR (d.channel = 'MINIAPP' AND (p_miniapp_appid IS NULL OR p_template_id IS NULL))) THEN
    reason := 'NOT_CONFIGURED';
  END IF;
  IF reason IS NULL AND d.channel = 'WECHAT_OA' THEN
    SELECT b.external_id INTO v_to FROM farm.insurer_channel_bindings b
    WHERE b.user_id = d.user_id AND b.channel = 'WECHAT_OA' AND b.appid = p_oa_appid AND b.subscribed;
    IF v_to IS NULL THEN reason := 'NOT_BOUND'; END IF;
  ELSIF reason IS NULL AND d.channel = 'MINIAPP' THEN
    SELECT w.openid INTO v_to FROM farm.wechat_identities w
    WHERE w.user_id = d.user_id AND w.appid = p_miniapp_appid
    ORDER BY w.last_login_at DESC NULLS LAST, w.created_at DESC LIMIT 1;
    IF v_to IS NULL THEN
      reason := 'NOT_BOUND';
    ELSE
      SELECT * INTO credit FROM farm.insurer_alert_subscriptions s
      WHERE s.user_id = d.user_id AND s.appid = p_miniapp_appid AND s.template_id = p_template_id
        AND s.result = 'accept' AND s.available > 0
      ORDER BY s.created_at, s.grant_id LIMIT 1
      FOR UPDATE;
      IF NOT FOUND THEN
        reason := 'NO_CREDIT';
      ELSE
        UPDATE farm.insurer_alert_subscriptions s SET available = s.available - 1
        WHERE s.user_id = credit.user_id AND s.grant_id = credit.grant_id AND s.template_id = credit.template_id;
      END IF;
    END IF;
  END IF;

  IF reason IS NOT NULL THEN
    UPDATE farm.insurer_alert_deliveries x
    SET status = 'SKIPPED', reason_code = reason, next_attempt_at = NULL, updated_at = now()
    WHERE x.delivery_id = d.delivery_id;
    RETURN jsonb_build_object('skipped', reason);
  END IF;

  UPDATE farm.insurer_alert_deliveries x
  SET status = 'SENDING', attempts = x.attempts + 1, reason_code = NULL, next_attempt_at = NULL, updated_at = now(),
      credit_grant_id = CASE WHEN d.channel = 'MINIAPP' THEN credit.grant_id END,
      credit_template_id = CASE WHEN d.channel = 'MINIAPP' THEN credit.template_id END
  WHERE x.delivery_id = d.delivery_id;
  RETURN jsonb_build_object(
    'channel', d.channel, 'purpose', d.purpose, 'to', v_to,
    'alert', (SELECT jsonb_build_object(
                'alert_id', a.alert_id, 'unit_id', a.unit_id,
                'organization_name', o.name, 'station_name', s.name, 'unit_name', u.name,
                'metric_code', a.metric_code, 'severity', a.severity, 'last_value', a.last_value,
                'opened_at', a.opened_at, 'critical_since', a.critical_since, 'recovered_at', a.recovered_at)
              FROM farm.production_units u
              JOIN iot.stations s ON s.station_id = u.station_id
              JOIN iot.organizations o ON o.organization_id = u.organization_id
              WHERE u.unit_id = a.unit_id AND u.organization_id = a.organization_id));
END
$$;
ALTER FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_alert_finish(
    p_delivery uuid, p_status text, p_reason text, p_message_id text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  d farm.insurer_alert_deliveries%ROWTYPE;
BEGIN
  IF p_status IS NULL OR p_status NOT IN ('SENT', 'FAILED') THEN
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
  UPDATE farm.insurer_alert_deliveries x
  SET status = 'FAILED', reason_code = left(p_reason, 64), provider_message_id = left(p_message_id, 200),
      next_attempt_at = CASE WHEN p_reason = 'NOT_CONFIGURED' THEN NULL ELSE now() + interval '60 seconds' END,
      credit_grant_id = NULL, credit_template_id = NULL, updated_at = now()
  WHERE x.delivery_id = d.delivery_id;
END
$$;
ALTER FUNCTION farm.insurer_alert_finish(uuid, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_finish(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_finish(uuid, text, text, text) TO huahai_farm_runtime;

-- ── 任务公司范围：042 定义逐字保留，只在 notifications 分支末尾加保险发送记录一支 ─────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine')
  OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 32
  OR (p_after_company IS NULL AND p_after_station IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 RETURN QUERY
 SELECT o.organization_id,w.station_id FROM iot.organizations o
 LEFT JOIN farm.alert_weather_sources w ON p_task='weather' AND w.organization_id=o.organization_id
  AND w.provider='TENCENT_LOCATION'
 WHERE o.status='ACTIVE'
 AND (EXISTS(SELECT 1 FROM farm.site_settings s WHERE s.organization_id=o.organization_id
             AND s.farm_enabled_at IS NOT NULL)
      OR EXISTS(SELECT 1 FROM farm.quality_report_jobs j WHERE j.organization_id=o.organization_id)
      OR EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id))
 AND (p_after_company IS NULL OR (o.organization_id,coalesce(w.station_id,'00000000-0000-0000-0000-000000000000'::uuid))
       >(p_after_company,coalesce(p_after_station,'00000000-0000-0000-0000-000000000000'::uuid)))
 AND CASE p_task
  WHEN 'weather' THEN w.station_id IS NOT NULL AND EXISTS(
   SELECT 1 FROM iot.stations s WHERE s.station_id=w.station_id AND s.organization_id=o.organization_id
     AND s.status='ACTIVE')
  WHEN 'quality-reports' THEN EXISTS(SELECT 1 FROM farm.quality_report_jobs j
    JOIN farm.quality_reports r USING(organization_id,report_id) WHERE j.organization_id=o.organization_id
    AND j.target_generation=r.expected_generation AND
     (j.status='PENDING' OR j.status IN('RUNNING','FAILED') AND j.lease_until<=clock_timestamp())
    AND NOT(r.report_type='BATCH' AND r.latest_version IS NULL AND EXISTS(
      SELECT 1 FROM iot.production_batches b WHERE b.batch_id=r.batch_id AND b.status='ACTIVE')))
  WHEN 'lab-documents' THEN EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id
    AND (j.status='PENDING' OR j.status='RUNNING' AND j.lease_until<=clock_timestamp())
    AND (j.preflight_retry_at IS NULL OR j.preflight_retry_at<=clock_timestamp()))
  WHEN 'notifications' THEN
    EXISTS(SELECT 1 FROM farm.alert_logs l WHERE l.organization_id=o.organization_id AND l.planned_at IS NULL)
    OR EXISTS(SELECT 1 FROM farm.alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='SENDING' OR (d.status='PENDING'
           AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=clock_timestamp()))))
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id
      AND a.condition='ACTIVE' AND a.severity='CRITICAL' AND a.handling='NONE'
      AND ((a.remind_count<3 AND coalesce(a.last_remind_at,a.opened_at)<=clock_timestamp()-interval '30 minutes')
        OR (a.notified_manager_at IS NULL
            AND coalesce(a.critical_since,a.opened_at)<=clock_timestamp()-interval '30 minutes')))
    -- 076：有到期的保险接收人发送记录（待发，或失败未满 3 次且到了重试时间），或超过 30 分钟的 SENDING 待收尾
    OR EXISTS(SELECT 1 FROM farm.insurer_alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='PENDING' OR (d.status='FAILED' AND d.attempts<3 AND d.next_attempt_at<=clock_timestamp())
        OR (d.status='SENDING' AND d.updated_at<=clock_timestamp()-interval '30 minutes')))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

-- ── 后台人员列表：070 定义，每个 Member 多 alert_push、oa_bound ────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_list(p_insurer_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.insurer_member_json(m.insurer_member_id)
                       || jsonb_build_object('alert_push', m.alert_push,
                            'oa_bound', EXISTS (SELECT 1 FROM farm.insurer_channel_bindings cb
                                                WHERE cb.user_id = m.user_id AND cb.channel = 'WECHAT_OA'))
                     ORDER BY m.status = 'ACTIVE' DESC, b.display_name, m.insurer_member_id)
    FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
    WHERE m.insurer_id = p_insurer_id), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_list(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_list(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_list(uuid) TO huahai_admin_login;

-- ── 后台解除微信绑定：074 定义逐字保留，只加“删这个人的服务号绑定” ──────────────────────────
-- 平台解除微信绑定通常是换了微信，旧微信不该再收保险预警提醒；属主、授权不变。
GRANT DELETE ON TABLE farm.insurer_channel_bindings TO huahai_admin_rpc_owner;
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_unbind_wechat(p_member_id uuid, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  member farm.insurer_members%ROWTYPE;
  v_phone text;
  before_value jsonb;
  result jsonb;
  v_admin uuid;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_member_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.member.unbind_wechat', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.member.unbind_wechat', key_hash,
    encode(public.digest(jsonb_build_object('member_id', p_member_id)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 先取手机号锁再锁行（与 insurer_member_add / update 同一顺序）
  SELECT b.phone INTO v_phone FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.insurer_member_id = p_member_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_phone IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || v_phone, 0));
  END IF;
  SELECT * INTO member FROM farm.insurer_members m WHERE m.insurer_member_id = p_member_id FOR UPDATE;
  before_value := admin_rpc.insurer_member_json(p_member_id);
  PERFORM farm.insurer_person_unbind_wechat(member.user_id);
  DELETE FROM farm.insurer_channel_bindings cb WHERE cb.user_id = member.user_id;
  -- 之前扫码登录的保险电脑会话一并作废（换了微信，旧微信扫出来的电脑会话不再有效）：
  -- 照 074 farm.insurer_person_stop_sessions 按 linked_admin_user_id 找账号、只认替身账号
  SELECT b.linked_admin_user_id INTO v_admin FROM farm.business_users b WHERE b.user_id = member.user_id;
  IF v_admin IS NOT NULL AND iam.is_member_shadow_account(v_admin) THEN
    PERFORM admin_rpc.revoke_user_sessions(v_admin, pg_catalog.now());
  END IF;

  result := admin_rpc.insurer_member_json(p_member_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.member.unbind_wechat', key_hash, command_value,
    'insurer_member', p_member_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.member.unbind_wechat', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) TO huahai_admin_login;

COMMIT;
