-- 114：AI 收费第二期（开通与额度）——面积核定、报价、订单、赠送、试用、公司会员总览
--   （计划 docs/plans/AI_BILLING_PHASE2_PLAN_20261209 Task 2；设计 docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md
--   第 7、8 节；算法与接口形状见计划“共用约定 B / D”）。
--
--   只加函数，用 113 建好的表；另有两处小的表改动（可重复执行）：
--     billing.refunds 加 command_id（退款的幂等键，每系统唯一，部分唯一索引）；
--     billing.grant_batches 新表：赠送的 command_id → batch_id、影响公司数（批量赠送重复请求不重做，影响 0 家也记）。
--   内部函数（不授权给任何角色）：
--     _local_date / _day_end（北京日期 ↔ 当天 24 点）、_end_date（到期日）、_week_start / _week_end、
--     _active_entitlements（此刻有效权益，按对象去重取额度最高的一条）、_base_points（本周基础额度）、
--     _ledger（取每周账，没有就建；base_points 抬到 greatest，并锁住这一行）、_lock_tenant（公司行没有就建，再锁）、
--     _expire_orders（保留期已过的待确认订单改成已取消，不用定时任务）、_ids、_order_uuid、_object_item、
--     _order_item、_membership（会员状态与到期）、_percent（本周已用百分比，只读）、_tenant_item、
--     _covers（付费期起止）、_quote（报价）、_trial（试用开始 / 补进试用）。
--   接口（SECURITY DEFINER，只授 huahai_billing_service，只认管理令牌）：
--     admin_objects / admin_object_save / admin_quote / admin_order_create / admin_orders / admin_order_confirm /
--     admin_order_cancel / admin_order_refund / admin_grant / admin_tenants / admin_tenant。
--   新错误码：BILLING_NOT_VERIFIED（所选对象没核定）；沿用 BILLING_NOT_FOUND、BILLING_CONFLICT。
--   锁顺序固定：订单 → tenants → week_ledger（建单、确认、赠送、核定都照这个顺序）。
--
-- 前置检查：113 已执行（billing.orders 存在），否则拒绝。可重复执行。
-- 回退：sql/baseline/next/rollback/114_billing_membership_down.sql（删本迁移的函数、grant_batches 和 refunds.command_id）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  IF to_regclass('billing.orders') IS NULL THEN
    RAISE EXCEPTION '114 被拒绝：billing.orders 不存在（113_billing_entitlement_tables 未执行）' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 表的小改动 ─────────────────────────────────────────────────────────────────────
ALTER TABLE billing.refunds ADD COLUMN IF NOT EXISTS command_id text;
ALTER TABLE billing.refunds DROP CONSTRAINT IF EXISTS refunds_command_check;
ALTER TABLE billing.refunds ADD CONSTRAINT refunds_command_check
    CHECK (command_id IS NULL OR command_id ~ '^[A-Za-z0-9_.:-]{1,128}$');
CREATE UNIQUE INDEX IF NOT EXISTS refunds_command_key ON billing.refunds (system_code, command_id)
    WHERE command_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS billing.grant_batches (
    system_code text NOT NULL,
    command_id text NOT NULL,
    batch_id uuid NOT NULL,
    scope text NOT NULL,
    kind text NOT NULL,
    affected integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT grant_batches_pkey PRIMARY KEY (system_code, command_id),
    CONSTRAINT grant_batches_batch_key UNIQUE (batch_id),
    CONSTRAINT grant_batches_command_check CHECK (command_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT grant_batches_scope_check CHECK (scope IN ('TENANT', 'ALL_ACTIVE')),
    CONSTRAINT grant_batches_kind_check CHECK (kind IN ('OBJECT_DAYS', 'WEEK_POINTS', 'WEEK_RATIO', 'EXTEND_DAYS',
                                                        'RESET')),
    CONSTRAINT grant_batches_affected_check CHECK (affected >= 0)
);

-- ── 日期与周 ───────────────────────────────────────────────────────────────────────
-- 北京日期
CREATE OR REPLACE FUNCTION billing._local_date(p_at timestamptz) RETURNS date
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT (p_at AT TIME ZONE 'Asia/Shanghai')::date
$$;

-- 某个北京日期的 24 点（= 下一天 0 点）
CREATE OR REPLACE FUNCTION billing._day_end(p_day date) RETURNS timestamptz
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT (p_day + 1)::timestamp AT TIME ZONE 'Asia/Shanghai'
$$;

-- 到期日：p_from 所在月加 p_months 个月，日取 least(p_anchor, 当月最后一天)
CREATE OR REPLACE FUNCTION billing._end_date(p_from date, p_months integer, p_anchor integer) RETURNS date
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_first date; v_last integer;
BEGIN
  IF p_from IS NULL OR p_months IS NULL OR p_months < 0 OR p_anchor IS NULL OR p_anchor NOT BETWEEN 1 AND 31 THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_first := (make_date(extract(year FROM p_from)::integer, extract(month FROM p_from)::integer, 1)
              + make_interval(months => p_months))::date;
  v_last := extract(day FROM (v_first + interval '1 month' - interval '1 day'))::integer;
  RETURN v_first + (least(p_anchor, v_last) - 1);
END $$;

-- 所在周的周一（北京时间）
CREATE OR REPLACE FUNCTION billing._week_start(p_at timestamptz) RETURNS date
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT date_trunc('week', p_at AT TIME ZONE 'Asia/Shanghai')::date
$$;

-- 这一周结束的时刻（下周一 0 点）
CREATE OR REPLACE FUNCTION billing._week_end(p_week date) RETURNS timestamptz
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT (p_week + 7)::timestamp AT TIME ZONE 'Asia/Shanghai'
$$;

-- ── 权益与每周账 ───────────────────────────────────────────────────────────────────
-- 某一时刻有效的权益，按对象去重：同一对象取 单元数 × 每单元每周额度 最大的一条
CREATE OR REPLACE FUNCTION billing._active_entitlements(p_system text, p_tenant text, p_at timestamptz)
    RETURNS SETOF billing.entitlements LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT DISTINCT ON (e.object_id) e.*
  FROM billing.entitlements e
  WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.revoked_at IS NULL
    AND e.starts_at <= p_at AND e.ends_at > p_at
  ORDER BY e.object_id, e.units * e.weekly_points_per_unit DESC, e.ends_at DESC, e.entitlement_id
$$;

-- 某一时刻的基础额度（点）
CREATE OR REPLACE FUNCTION billing._base_points(p_system text, p_tenant text, p_at timestamptz) RETURNS numeric
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT coalesce(sum(a.units * a.weekly_points_per_unit), 0)
  FROM billing._active_entitlements(p_system, p_tenant, p_at) a
$$;

-- 取一周的账（没有就建），base_points 抬到 greatest(已有, 新算)，周内只增不减；返回时这一行已锁住。
-- 新算的时刻：本周取现在；过去的周取那周最后一刻；将来的周取那周开始。
CREATE OR REPLACE FUNCTION billing._ledger(p_system text, p_tenant text, p_week date) RETURNS billing.week_ledger
    LANGUAGE plpgsql SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_at timestamptz; v_base numeric; r billing.week_ledger;
BEGIN
  v_at := greatest(p_week::timestamp AT TIME ZONE 'Asia/Shanghai',
                   least(clock_timestamp(), billing._week_end(p_week) - interval '1 microsecond'));
  v_base := round(billing._base_points(p_system, p_tenant, v_at), 4);
  INSERT INTO billing.week_ledger AS l (system_code, tenant_id, week_start, base_points)
  VALUES (p_system, p_tenant, p_week, v_base)
  ON CONFLICT (system_code, tenant_id, week_start) DO UPDATE
    SET base_points = greatest(l.base_points, EXCLUDED.base_points), updated_at = clock_timestamp()
  RETURNING * INTO r;
  RETURN r;
END $$;

-- 公司行：没有就建，然后锁住（串行化“同一家公司只能有一张待确认订单”、确认到账、赠送、试用）
CREATE OR REPLACE FUNCTION billing._lock_tenant(p_system text, p_tenant text) RETURNS billing.tenants
    LANGUAGE plpgsql SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE t billing.tenants;
BEGIN
  INSERT INTO billing.tenants(system_code, tenant_id) VALUES (p_system, p_tenant) ON CONFLICT DO NOTHING;
  SELECT * INTO t FROM billing.tenants x WHERE x.system_code = p_system AND x.tenant_id = p_tenant FOR UPDATE;
  RETURN t;
END $$;

-- 保留期已过的待确认订单顺手改成已取消（p_tenant 为空时处理该系统全部公司）
CREATE OR REPLACE FUNCTION billing._expire_orders(p_system text, p_tenant text) RETURNS void
    LANGUAGE sql SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  UPDATE billing.orders
  SET status = 'CANCELLED', cancelled_by = 'system', cancelled_at = clock_timestamp(),
      cancel_reason = '超过保留期未确认，自动取消', updated_at = clock_timestamp()
  WHERE system_code = p_system AND (p_tenant IS NULL OR tenant_id = p_tenant)
    AND status = 'PENDING' AND hold_until < clock_timestamp()
$$;

-- ── 请求字段 ───────────────────────────────────────────────────────────────────────
-- 对象编号数组：去重、排序；required 时至少一个
CREATE OR REPLACE FUNCTION billing._ids(p jsonb, k text, required boolean) RETURNS text[]
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb;
BEGIN
  IF p IS NULL OR jsonb_typeof(p) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  v := p -> k;
  IF v IS NULL OR jsonb_typeof(v) = 'null' THEN
    IF required THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
    RETURN '{}';
  END IF;
  IF jsonb_typeof(v) <> 'array' OR jsonb_array_length(v) > 200 OR (required AND jsonb_array_length(v) = 0)
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(v) e
                WHERE jsonb_typeof(e) <> 'string' OR NOT ((e #>> '{}') ~ '^[A-Za-z0-9_-]{1,64}$')) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  RETURN ARRAY(SELECT DISTINCT e #>> '{}' FROM jsonb_array_elements(v) e ORDER BY 1);
END $$;

-- 订单编号（路径参数）：不是 uuid → BILLING_NOT_FOUND
CREATE OR REPLACE FUNCTION billing._order_uuid(p text) RETURNS uuid
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN
  IF p IS NULL OR NOT (p ~ '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_FOUND';
  END IF;
  RETURN p::uuid;
END $$;

CREATE OR REPLACE FUNCTION billing._tenant_id(p text) RETURNS text
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN
  IF p IS NULL OR NOT (p ~ '^[A-Za-z0-9_-]{1,64}$') THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  RETURN p;
END $$;

-- ── 回应形状 ───────────────────────────────────────────────────────────────────────
-- 对象项：含 units、version、verified_at，以及此刻有效权益的最晚到期时刻 entitled_until（没有为 null）
CREATE OR REPLACE FUNCTION billing._object_item(p_system text, p_tenant text, p_object text) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'object_id', o.object_id, 'display_name', o.display_name, 'category_code', o.category_code,
    'area_value', o.area_value::text, 'area_unit', o.area_unit, 'units', o.units, 'status', o.status,
    'version', o.version, 'verified_by', o.verified_by, 'verified_at', o.verified_at,
    'entitled_until', (SELECT max(e.ends_at) FROM billing.entitlements e
                       WHERE e.system_code = o.system_code AND e.tenant_id = o.tenant_id
                         AND e.object_id = o.object_id AND e.revoked_at IS NULL
                         AND e.starts_at <= clock_timestamp() AND e.ends_at > clock_timestamp()))
  FROM billing.objects o WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.object_id = p_object
$$;

-- 订单项（共用约定 D 的字段，另带 promotion_code、refunded_fen）
CREATE OR REPLACE FUNCTION billing._order_item(p_order uuid) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'order_id', o.order_id, 'order_no', o.order_no, 'tenant_id', o.tenant_id, 'kind', o.kind, 'cycle', o.cycle,
    'status', o.status, 'list_fen', o.list_fen, 'discount_fen', o.discount_fen,
    'promotion_code', o.promotion_code, 'promotion_name', o.promotion_name, 'payable_fen', o.payable_fen,
    'paid_fen', o.paid_fen, 'covers_from', o.covers_from, 'covers_until', o.covers_until,
    'hold_until', o.hold_until, 'addon_ratio', o.addon_ratio::text, 'created_by_kind', o.created_by_kind,
    'created_at', o.created_at, 'confirmed_at', o.confirmed_at,
    'refunded_fen', (SELECT coalesce(sum(r.amount_fen), 0) FROM billing.refunds r WHERE r.order_id = o.order_id),
    'items', coalesce((SELECT jsonb_agg(jsonb_build_object(
        'object_id', i.object_id, 'display_name', i.display_name, 'category_code', i.category_code,
        'area_value', i.area_value::text, 'area_unit', i.area_unit, 'units', i.units,
        'unit_price_fen', i.unit_price_fen, 'subtotal_fen', i.subtotal_fen) ORDER BY i.object_id)
      FROM billing.order_items i WHERE i.order_id = o.order_id), '[]'::jsonb))
  FROM billing.orders o WHERE o.order_id = p_order
$$;

-- 公司会员状态（共用约定 B）：ACTIVE / EXPIRING / TRIAL / GIFT / EXPIRED / NONE，到期时刻与剩余天数
CREATE OR REPLACE FUNCTION billing._membership(p_system text, p_tenant text, p_at timestamptz,
    OUT status text, OUT expires_at timestamptz, OUT days_left integer)
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_paid_until timestamptz;
BEGIN
  IF EXISTS (SELECT 1 FROM billing.entitlements e
             WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.source = 'PAID'
               AND e.revoked_at IS NULL AND e.starts_at <= p_at AND e.ends_at > p_at) THEN
    SELECT t.paid_until INTO v_paid_until FROM billing.tenants t
    WHERE t.system_code = p_system AND t.tenant_id = p_tenant;
    IF v_paid_until IS NULL OR v_paid_until <= p_at THEN
      SELECT max(e.ends_at) INTO v_paid_until FROM billing.entitlements e
      WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.source = 'PAID'
        AND e.revoked_at IS NULL AND e.starts_at <= p_at AND e.ends_at > p_at;
    END IF;
    expires_at := v_paid_until;
    days_left := ceil(extract(epoch FROM (expires_at - p_at)) / 86400)::integer;
    status := CASE WHEN days_left <= 7 THEN 'EXPIRING' ELSE 'ACTIVE' END;
    RETURN;
  END IF;
  SELECT CASE WHEN bool_or(e.source = 'TRIAL') THEN 'TRIAL' ELSE 'GIFT' END, min(e.ends_at)
  INTO status, expires_at
  FROM billing.entitlements e
  WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.source IN ('TRIAL', 'GIFT')
    AND e.revoked_at IS NULL AND e.starts_at <= p_at AND e.ends_at > p_at;
  IF expires_at IS NOT NULL THEN
    days_left := ceil(extract(epoch FROM (expires_at - p_at)) / 86400)::integer;
    RETURN;
  END IF;
  status := CASE WHEN EXISTS (SELECT 1 FROM billing.entitlements e
                              WHERE e.system_code = p_system AND e.tenant_id = p_tenant)
                 THEN 'EXPIRED' ELSE 'NONE' END;
  expires_at := NULL;
  days_left := NULL;
END $$;

-- 本周已用百分比（共用约定 B；只读，不建每周账）；此刻没有有效权益时为 null
CREATE OR REPLACE FUNCTION billing._percent(p_system text, p_tenant text, p_at timestamptz) RETURNS integer
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_week date; l billing.week_ledger; v_total numeric; v_used numeric;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM billing._active_entitlements(p_system, p_tenant, p_at)) THEN RETURN NULL; END IF;
  v_week := billing._week_start(p_at);
  SELECT * INTO l FROM billing.week_ledger x
  WHERE x.system_code = p_system AND x.tenant_id = p_tenant AND x.week_start = v_week;
  v_total := greatest(coalesce(l.base_points, 0), round(billing._base_points(p_system, p_tenant, p_at), 4))
             + coalesce((SELECT sum(w.points) FROM billing.week_extras w
                         WHERE w.system_code = p_system AND w.tenant_id = p_tenant AND w.week_start = v_week), 0);
  v_used := coalesce(l.used_points - l.reset_baseline, 0);
  IF v_total > 0 THEN RETURN least(100, floor(v_used * 100 / v_total))::integer; END IF;
  RETURN CASE WHEN v_used > 0 THEN 100 ELSE 0 END;
END $$;

-- 公司会员总览的一行
CREATE OR REPLACE FUNCTION billing._tenant_item(p_system text, p_tenant text, p_at timestamptz) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'tenant_id', p_tenant, 'status', m.status, 'expires_at', m.expires_at, 'days_left', m.days_left,
    'entitled_objects', (SELECT count(*) FROM billing._active_entitlements(p_system, p_tenant, p_at)),
    'verified_objects', (SELECT count(*) FROM billing.objects o
                         WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.status = 'VERIFIED'),
    'percent', billing._percent(p_system, p_tenant, p_at),
    'pending_orders', coalesce((SELECT jsonb_agg(billing._order_item(o.order_id) ORDER BY o.created_at)
                                FROM billing.orders o
                                WHERE o.system_code = p_system AND o.tenant_id = p_tenant
                                  AND o.status = 'PENDING'), '[]'::jsonb),
    'unverified_hint', false)
  FROM billing._membership(p_system, p_tenant, p_at) m
$$;

-- ── 报价 ───────────────────────────────────────────────────────────────────────────
-- 付费期起止（共用约定 B“付费期从哪天起”与“到期日”）；读 tenants（确认到账时调用方已锁住这一行）
--   OPEN：从 p_now；所选对象此刻都有有效权益（赠送 / 试用）时从其中最早的到期时刻；公司此刻有有效付费权益 → CONFLICT
--   RENEW：接在 paid_until 后面，锚定日沿用；已过期（或从没付过）从 p_now，锚定日换成今天
--   ADD_OBJECT：从 p_now 到 paid_until；付费期已结束或所选对象此刻已有付费权益 → CONFLICT
--   ADDON：从 p_now 到本周结束
CREATE OR REPLACE FUNCTION billing._covers(p_system text, p_tenant text, p_kind text, p_cycle text, p_ids text[],
    p_now timestamptz, OUT covers_from timestamptz, OUT covers_until timestamptz, OUT anchor_day integer)
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE t billing.tenants; v_months integer; v_day date; v_earliest timestamptz;
BEGIN
  SELECT * INTO t FROM billing.tenants x WHERE x.system_code = p_system AND x.tenant_id = p_tenant;
  v_months := CASE p_cycle WHEN 'YEAR' THEN 12 ELSE 1 END;
  IF p_kind = 'OPEN' THEN
    -- 公司此刻还有有效的付费权益 → 应该续费或加塘，不能再开一期
    IF EXISTS (SELECT 1 FROM billing.entitlements e
               WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.source = 'PAID'
                 AND e.revoked_at IS NULL AND e.starts_at <= p_now AND e.ends_at > p_now) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
    END IF;
    covers_from := p_now;
    IF NOT EXISTS (SELECT 1 FROM unnest(p_ids) x(id)
                   WHERE NOT EXISTS (SELECT 1 FROM billing.entitlements e
                                     WHERE e.system_code = p_system AND e.tenant_id = p_tenant
                                       AND e.object_id = x.id AND e.revoked_at IS NULL
                                       AND e.starts_at <= p_now AND e.ends_at > p_now)) THEN
      SELECT min(x.ends) INTO v_earliest FROM (
        SELECT max(e.ends_at) AS ends FROM billing.entitlements e
        WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.object_id = ANY(p_ids)
          AND e.revoked_at IS NULL AND e.starts_at <= p_now AND e.ends_at > p_now
        GROUP BY e.object_id) x;
      covers_from := coalesce(v_earliest, p_now);
    END IF;
    v_day := billing._local_date(covers_from);
    anchor_day := extract(day FROM v_day)::integer;
    covers_until := billing._day_end(billing._end_date(v_day, v_months, anchor_day));
  ELSIF p_kind = 'RENEW' THEN
    IF t.paid_until IS NOT NULL AND t.paid_until > p_now THEN
      covers_from := t.paid_until;
      v_day := billing._local_date(t.paid_until) - 1;
      anchor_day := coalesce(t.anchor_day, extract(day FROM v_day)::integer);
    ELSE
      covers_from := p_now;
      v_day := billing._local_date(p_now);
      anchor_day := extract(day FROM v_day)::integer;
    END IF;
    covers_until := billing._day_end(billing._end_date(v_day, v_months, anchor_day));
  ELSIF p_kind = 'ADD_OBJECT' THEN
    IF t.paid_until IS NULL OR t.paid_until <= p_now THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    -- 所选对象此刻已有付费权益 → 不能再加
    IF EXISTS (SELECT 1 FROM billing.entitlements e
               WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.object_id = ANY(p_ids)
                 AND e.source = 'PAID' AND e.revoked_at IS NULL AND e.starts_at <= p_now AND e.ends_at > p_now) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
    END IF;
    covers_from := p_now;
    covers_until := t.paid_until;
    anchor_day := t.anchor_day;
  ELSE
    covers_from := p_now;
    covers_until := billing._week_end(billing._week_start(p_now));
    anchor_day := t.anchor_day;
  END IF;
END $$;

-- 报价（共用约定 B / D）。回应 = D 的报价形状，另带 kind、cycle、addon_ratio。
CREATE OR REPLACE FUNCTION billing._quote(p_system text, p_tenant text, p_request jsonb, p_now timestamptz)
    RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  v_kind text; v_cycle text; v_ids text[] := '{}'; v_ratio numeric; v_charged integer; v_factor numeric;
  v_items jsonb := '[]'; v_list bigint := 0; v_units bigint := 0; v_discount bigint := 0;
  v_promo_code text; v_promo_name text; v_had_paid boolean; v_all boolean; v_cfg jsonb; cv record;
BEGIN
  v_kind := billing._text(p_request, 'kind', '^(OPEN|RENEW|ADD_OBJECT|ADDON)$', true);
  IF v_kind IN ('OPEN', 'RENEW') THEN
    v_cycle := billing._text(p_request, 'cycle', '^(MONTH|YEAR)$', true);
  ELSIF v_kind = 'ADD_OBJECT' THEN
    SELECT t.cycle INTO v_cycle FROM billing.tenants t WHERE t.system_code = p_system AND t.tenant_id = p_tenant;
  END IF;
  IF v_kind <> 'ADDON' THEN
    v_ids := billing._ids(p_request, 'object_ids', true);
    IF EXISTS (SELECT 1 FROM unnest(v_ids) x(id)
               WHERE NOT EXISTS (SELECT 1 FROM billing.objects o
                                 WHERE o.system_code = p_system AND o.tenant_id = p_tenant
                                   AND o.object_id = x.id AND o.status = 'VERIFIED')) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_VERIFIED';
    END IF;
  END IF;
  SELECT * INTO cv FROM billing._covers(p_system, p_tenant, v_kind, v_cycle, v_ids, p_now);

  IF v_kind IN ('OPEN', 'RENEW') THEN
    v_charged := CASE v_cycle WHEN 'MONTH' THEN 1
                              ELSE (billing._setting('ANNUAL_PAID_MONTHS') #>> '{}')::integer END;
    SELECT coalesce(jsonb_agg(jsonb_build_object(
             'object_id', o.object_id, 'display_name', o.display_name, 'category_code', o.category_code,
             'area_value', o.area_value::text, 'area_unit', o.area_unit, 'units', o.units,
             'unit_price_fen', k.monthly_price_fen, 'subtotal_fen', o.units * k.monthly_price_fen * v_charged)
             ORDER BY o.object_id), '[]'::jsonb),
           coalesce(sum(o.units * k.monthly_price_fen * v_charged), 0), coalesce(sum(o.units), 0)
    INTO v_items, v_list, v_units
    FROM billing.objects o
    JOIN billing.categories k ON k.system_code = o.system_code AND k.category_code = o.category_code
    WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.object_id = ANY(v_ids);

    -- 优惠：只取启用、在有效期内、减得最多的一个
    v_had_paid := EXISTS (SELECT 1 FROM billing.orders o
                          WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.kind IN ('OPEN', 'RENEW')
                            AND o.status IN ('ACTIVE', 'REFUNDED', 'PARTIALLY_REFUNDED'));
    v_all := NOT EXISTS (SELECT 1 FROM billing.objects o
                         WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.status = 'VERIFIED'
                           AND NOT (o.object_id = ANY(v_ids)));
    SELECT x.promotion_code, x.name, x.d INTO v_promo_code, v_promo_name, v_discount
    FROM (SELECT p.promotion_code, p.name,
                 round(CASE p.promotion_code
                         WHEN 'FIRST_ORDER' THEN CASE WHEN NOT v_had_paid THEN v_list * (1 - p.discount_ratio) END
                         WHEN 'ALL_OBJECTS' THEN CASE WHEN v_all THEN v_list * (1 - p.discount_ratio) END
                         WHEN 'AREA_TIER' THEN CASE WHEN v_units > p.threshold_units
                           THEN v_list * (v_units - p.threshold_units)::numeric / v_units * (1 - p.discount_ratio) END
                       END)::bigint AS d
          FROM billing.promotions p
          WHERE p.system_code = p_system AND p.enabled
            AND (p.starts_at IS NULL OR p.starts_at <= p_now) AND (p.ends_at IS NULL OR p.ends_at > p_now)) x
    WHERE x.d > 0
    ORDER BY x.d DESC, x.promotion_code
    LIMIT 1;
    v_discount := coalesce(v_discount, 0);

  ELSIF v_kind = 'ADD_OBJECT' THEN
    -- 每一期（OPEN / RENEW 已生效且未结束）：已开始的按 剩余天数 ÷ 这一期总天数 折算，还没开始的收整期
    v_cfg := billing._setting('ANNUAL_PAID_MONTHS');
    SELECT sum(CASE o.cycle WHEN 'MONTH' THEN 1 ELSE (v_cfg #>> '{}')::numeric END
               * CASE WHEN o.covers_from <= p_now
                      THEN least(1, ceil(extract(epoch FROM (o.covers_until - p_now)) / 86400)
                                    / greatest(1, billing._local_date(o.covers_until)
                                                  - billing._local_date(o.covers_from)))
                      ELSE 1 END)
    INTO v_factor
    FROM billing.orders o
    WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.kind IN ('OPEN', 'RENEW')
      AND o.status IN ('ACTIVE', 'PARTIALLY_REFUNDED') AND o.covers_until > p_now
      AND EXISTS (SELECT 1 FROM billing.entitlements e WHERE e.order_id = o.order_id AND e.revoked_at IS NULL);
    IF v_factor IS NULL OR v_factor <= 0 THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object(
             'object_id', x.object_id, 'display_name', x.display_name, 'category_code', x.category_code,
             'area_value', x.area_value::text, 'area_unit', x.area_unit, 'units', x.units,
             'unit_price_fen', x.monthly_price_fen, 'subtotal_fen', x.subtotal) ORDER BY x.object_id), '[]'::jsonb),
           coalesce(sum(x.subtotal), 0)
    INTO v_items, v_list
    FROM (SELECT o.*, k.monthly_price_fen, round(o.units * k.monthly_price_fen * v_factor)::bigint AS subtotal
          FROM billing.objects o
          JOIN billing.categories k ON k.system_code = o.system_code AND k.category_code = o.category_code
          WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.object_id = ANY(v_ids)) x;

  ELSE
    -- 加量包：价格 = round(Σ(有效权益 单元数 × 月价，按对象去重) × 12 ÷ 52 × 档位 × 加价系数)
    v_cfg := billing._setting('ADDON');
    v_ratio := billing._num(p_request, 'addon_ratio', 0.0001, 10, true);
    IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_cfg -> 'tiers') e WHERE (e #>> '{}')::numeric = v_ratio) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM billing._active_entitlements(p_system, p_tenant, p_now)) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
    END IF;
    SELECT round(coalesce(sum(a.units * a.monthly_price_fen), 0) * 12 / 52 * v_ratio
                 * (v_cfg ->> 'markup')::numeric)::bigint
    INTO v_list FROM billing._active_entitlements(p_system, p_tenant, p_now) a;
  END IF;

  RETURN jsonb_build_object(
    'kind', v_kind, 'cycle', v_cycle, 'addon_ratio', v_ratio::text,
    'list_fen', v_list, 'discount_fen', v_discount,
    'promotion', CASE WHEN v_promo_code IS NULL THEN NULL
                      ELSE jsonb_build_object('code', v_promo_code, 'name', v_promo_name) END,
    'payable_fen', v_list - v_discount, 'covers_from', cv.covers_from, 'covers_until', cv.covers_until,
    'items', v_items);
END $$;

-- ── 试用 ───────────────────────────────────────────────────────────────────────────
-- 对象核定通过后调用（调用方已锁住对象行；这里再锁 tenants）：
--   试用只在公司第一次有对象核定通过时决定一次：此时无论试用开没开都置 trial_used（之后再打开试用也碰不到这家）；
--   开着 → 给公司此刻所有已核定对象建 TRIAL 权益（每周额度 × quota_ratio），记一条赠送；
--   试用期内 → 给还没有有效试用权益的已核定对象补一条，到同一时刻结束，额度比例取这次试用开始时记下的。
CREATE OR REPLACE FUNCTION billing._trial(p_system text, p_tenant text, p_actor text) RETURNS void
    LANGUAGE plpgsql SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE t billing.tenants; v_cfg jsonb; v_now timestamptz := clock_timestamp(); v_ends timestamptz;
  v_grant uuid; v_ratio numeric;
BEGIN
  t := billing._lock_tenant(p_system, p_tenant);
  IF NOT t.trial_used THEN
    UPDATE billing.tenants SET trial_used = true WHERE system_code = p_system AND tenant_id = p_tenant;
    v_cfg := billing._setting('TRIAL');
    IF v_cfg IS NULL OR NOT coalesce((v_cfg ->> 'enabled')::boolean, false) THEN RETURN; END IF;
    v_ratio := (v_cfg ->> 'quota_ratio')::numeric;
    v_ends := billing._day_end(billing._local_date(v_now) + (v_cfg ->> 'days')::integer);
    INSERT INTO billing.grants(system_code, tenant_id, kind, campaign, reason, actor, payload)
    VALUES (p_system, p_tenant, 'TRIAL', '新公司试用', '第一次有对象核定通过，自动开始试用', p_actor,
            jsonb_build_object('days', (v_cfg ->> 'days')::integer, 'quota_ratio', v_ratio::text,
                               'ends_at', v_ends))
    RETURNING grant_id INTO v_grant;
  ELSE
    SELECT e.ends_at, e.grant_id INTO v_ends, v_grant FROM billing.entitlements e
    WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.source = 'TRIAL' AND e.revoked_at IS NULL
      AND e.starts_at <= v_now AND e.ends_at > v_now
    ORDER BY e.ends_at DESC LIMIT 1;
    IF v_ends IS NULL THEN RETURN; END IF;
    SELECT (g.payload ->> 'quota_ratio')::numeric INTO v_ratio FROM billing.grants g WHERE g.grant_id = v_grant;
    v_ratio := coalesce(v_ratio, 1);
  END IF;
  INSERT INTO billing.entitlements(system_code, tenant_id, object_id, starts_at, ends_at, source, grant_id,
                                   category_code, units, monthly_price_fen, weekly_points_per_unit, multiplier)
  SELECT o.system_code, o.tenant_id, o.object_id, v_now, v_ends, 'TRIAL', v_grant, o.category_code, o.units,
         k.monthly_price_fen, round(k.weekly_points_per_unit * v_ratio, 4), k.multiplier
  FROM billing.objects o
  JOIN billing.categories k ON k.system_code = o.system_code AND k.category_code = o.category_code
  WHERE o.system_code = p_system AND o.tenant_id = p_tenant AND o.status = 'VERIFIED'
    AND NOT EXISTS (SELECT 1 FROM billing.entitlements e
                    WHERE e.system_code = o.system_code AND e.tenant_id = o.tenant_id AND e.object_id = o.object_id
                      AND e.source = 'TRIAL' AND e.revoked_at IS NULL
                      AND e.starts_at <= v_now AND e.ends_at > v_now);
END $$;

-- ── 接口：面积核定 ─────────────────────────────────────────────────────────────────
-- 一家公司的计费对象
CREATE OR REPLACE FUNCTION billing.admin_objects(p_token text, p_tenant text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers;
BEGIN
  c := billing._caller(p_token, true);
  PERFORM billing._tenant_id(p_tenant);
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(billing._object_item(o.system_code, o.tenant_id, o.object_id) ORDER BY o.object_id)
    FROM billing.objects o WHERE o.system_code = c.system_code AND o.tenant_id = p_tenant), '[]'::jsonb));
END $$;

-- 核定（新建或修改）：{display_name, category_code, area_value, area_unit, retired?, reason, expected_version, actor}
--   expected_version 为 0 表示新建；不符 → BILLING_CONFLICT。类别不存在或没启用 → BILLING_REQUEST_INVALID。
--   retired = true → 状态 RETIRED（已有权益不动）。核定通过（VERIFIED）后检查试用。
CREATE OR REPLACE FUNCTION billing.admin_object_save(p_token text, p_tenant text, p_object text, p_request jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; k billing.categories; v_name text; v_category text; v_area numeric; v_unit text;
  v_retired boolean; v_reason text; v_expected bigint; v_actor text; v_units integer; v_status text;
  v_before jsonb; v_after jsonb;
BEGIN
  c := billing._caller(p_token, true);
  PERFORM billing._tenant_id(p_tenant);
  IF p_object IS NULL OR NOT (p_object ~ '^[A-Za-z0-9_-]{1,64}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_name := billing._text(p_request, 'display_name', '^[^[:cntrl:]]{1,64}$', true);
  v_category := billing._text(p_request, 'category_code', '^[A-Z][A-Z0-9_]{1,39}$', true);
  v_area := billing._num(p_request, 'area_value', 0.0001, 9999999999, true);
  v_unit := billing._text(p_request, 'area_unit', '^(MU|SQM|HA)$', true);
  v_retired := coalesce(billing._bool(p_request, 'retired', false), false);
  v_reason := billing._text(p_request, 'reason', '^[^[:cntrl:]]{1,200}$', true);
  v_expected := billing._int(p_request, 'expected_version', 0, 2147483647, true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  SELECT * INTO k FROM billing.categories x WHERE x.system_code = c.system_code AND x.category_code = v_category;
  IF NOT FOUND OR NOT k.enabled THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  v_units := billing._units(v_area, v_unit, k.unit_size, k.unit_measure);
  v_status := CASE WHEN v_retired THEN 'RETIRED' ELSE 'VERIFIED' END;

  IF v_expected = 0 THEN
    BEGIN
      INSERT INTO billing.objects(system_code, tenant_id, object_id, display_name, category_code, area_value,
                                  area_unit, units, status, verified_by)
      VALUES (c.system_code, p_tenant, p_object, v_name, v_category, v_area, v_unit, v_units, v_status, v_actor);
    EXCEPTION WHEN unique_violation THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
    END;
  ELSE
    PERFORM 1 FROM billing.objects o
    WHERE o.system_code = c.system_code AND o.tenant_id = p_tenant AND o.object_id = p_object FOR UPDATE;
    v_before := billing._object_item(c.system_code, p_tenant, p_object);
    UPDATE billing.objects
    SET display_name = v_name, category_code = v_category, area_value = v_area, area_unit = v_unit,
        units = v_units, status = v_status, version = version + 1, verified_by = v_actor,
        verified_at = clock_timestamp()
    WHERE system_code = c.system_code AND tenant_id = p_tenant AND object_id = p_object AND version = v_expected;
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
  END IF;
  IF v_status = 'VERIFIED' THEN
    PERFORM billing._trial(c.system_code, p_tenant, v_actor);
  END IF;
  v_after := billing._object_item(c.system_code, p_tenant, p_object);
  INSERT INTO billing.object_log(system_code, tenant_id, object_id, before, after, reason, actor)
  VALUES (c.system_code, p_tenant, p_object, v_before, v_after, v_reason, v_actor);
  RETURN v_after;
END $$;

-- ── 接口：报价与订单 ───────────────────────────────────────────────────────────────
-- 报价：{kind, cycle?, object_ids?, addon_ratio?}
CREATE OR REPLACE FUNCTION billing.admin_quote(p_token text, p_tenant text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers;
BEGIN
  c := billing._caller(p_token, true);
  PERFORM billing._tenant_id(p_tenant);
  PERFORM billing._expire_orders(c.system_code, p_tenant);
  RETURN billing._quote(c.system_code, p_tenant, p_request, clock_timestamp());
END $$;

-- 建订单：报价请求 + {command_id, actor, actor_kind}。command_id 重复 → 返回原订单。
-- 先锁 tenants 行，再查“已有待确认的开通 / 续费 / 加塘单”（ADDON 不受限）→ BILLING_CONFLICT。
CREATE OR REPLACE FUNCTION billing.admin_order_create(p_token text, p_tenant text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_command text; v_actor text; v_actor_kind text; v_existing billing.orders;
  v_now timestamptz; q jsonb; v_kind text; v_hold timestamptz; v_order uuid; v_week date;
BEGIN
  c := billing._caller(p_token, true);
  PERFORM billing._tenant_id(p_tenant);
  v_command := billing._text(p_request, 'command_id', '^[A-Za-z0-9_.:-]{1,128}$', true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  v_actor_kind := billing._text(p_request, 'actor_kind', '^(COMPANY|PLATFORM)$', true);
  SELECT * INTO v_existing FROM billing.orders o WHERE o.system_code = c.system_code AND o.command_id = v_command;
  IF FOUND THEN
    IF v_existing.tenant_id <> p_tenant THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    RETURN billing._order_item(v_existing.order_id);
  END IF;

  PERFORM billing._expire_orders(c.system_code, p_tenant);
  PERFORM billing._lock_tenant(c.system_code, p_tenant);
  -- 拿到锁后再查一次：同一 command_id 的并发请求此时已能看到先提交的那一张
  SELECT * INTO v_existing FROM billing.orders o WHERE o.system_code = c.system_code AND o.command_id = v_command;
  IF FOUND THEN
    IF v_existing.tenant_id <> p_tenant THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    RETURN billing._order_item(v_existing.order_id);
  END IF;

  v_now := clock_timestamp();
  q := billing._quote(c.system_code, p_tenant, p_request, v_now);
  v_kind := q ->> 'kind';
  IF v_kind <> 'ADDON' AND EXISTS (
      SELECT 1 FROM billing.orders o
      WHERE o.system_code = c.system_code AND o.tenant_id = p_tenant AND o.status = 'PENDING'
        AND o.kind IN ('OPEN', 'RENEW', 'ADD_OBJECT')) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
  END IF;
  v_hold := v_now + make_interval(days => (billing._setting('ORDER_HOLD_DAYS') #>> '{}')::integer);
  IF v_kind = 'ADDON' THEN
    v_week := billing._week_start(v_now);
    v_hold := least(v_hold, billing._week_end(v_week));
  END IF;

  BEGIN
    INSERT INTO billing.orders(order_no, system_code, tenant_id, kind, cycle, list_fen, discount_fen,
                               promotion_code, promotion_name, payable_fen, covers_from, covers_until, hold_until,
                               addon_ratio, addon_week, command_id, created_by, created_by_kind)
    VALUES ('AI' || to_char(v_now AT TIME ZONE 'Asia/Shanghai', 'YYYYMMDDHH24MISS')
              || upper(substr(replace(gen_random_uuid()::text, '-', ''), 1, 8)),
            c.system_code, p_tenant, v_kind, q ->> 'cycle', (q ->> 'list_fen')::bigint,
            (q ->> 'discount_fen')::bigint, q #>> '{promotion,code}', q #>> '{promotion,name}',
            (q ->> 'payable_fen')::bigint, (q ->> 'covers_from')::timestamptz, (q ->> 'covers_until')::timestamptz,
            v_hold, (q ->> 'addon_ratio')::numeric, v_week, v_command, v_actor, v_actor_kind)
    RETURNING order_id INTO v_order;
  EXCEPTION WHEN unique_violation THEN
    -- 同一 command_id 已被另一家公司用掉（或极少见的订单号撞车）
    RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
  END;
  INSERT INTO billing.order_items(order_id, object_id, display_name, category_code, area_value, area_unit, units,
                                  unit_price_fen, subtotal_fen)
  SELECT v_order, x.object_id, x.display_name, x.category_code, x.area_value, x.area_unit, x.units,
         x.unit_price_fen, x.subtotal_fen
  FROM jsonb_to_recordset(q -> 'items') AS x(object_id text, display_name text, category_code text,
                                             area_value numeric, area_unit text, units integer,
                                             unit_price_fen bigint, subtotal_fen bigint);
  RETURN billing._order_item(v_order);
END $$;

-- 订单列表：{tenant_id?, status?} → {"items":[订单]}（最近 200 张）
CREATE OR REPLACE FUNCTION billing.admin_orders(p_token text, p_filter jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; f jsonb := coalesce(p_filter, '{}'::jsonb); v_tenant text; v_status text;
BEGIN
  c := billing._caller(p_token, true);
  v_tenant := billing._text(f, 'tenant_id', '^[A-Za-z0-9_-]{1,64}$', false);
  v_status := billing._text(f, 'status', '^(PENDING|ACTIVE|CANCELLED|REFUNDED|PARTIALLY_REFUNDED)$', false);
  PERFORM billing._expire_orders(c.system_code, v_tenant);
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(billing._order_item(x.order_id) ORDER BY x.created_at DESC, x.order_id)
    FROM (SELECT o.order_id, o.created_at FROM billing.orders o
          WHERE o.system_code = c.system_code AND (v_tenant IS NULL OR o.tenant_id = v_tenant)
            AND (v_status IS NULL OR o.status = v_status)
          ORDER BY o.created_at DESC, o.order_id LIMIT 200) x), '[]'::jsonb));
END $$;

-- 确认到账：{paid_fen?, reason?, actor}；paid_fen 和应付不同时必须带 reason。
-- 已生效 → 原样返回；已取消（含保留期已过）→ BILLING_CONFLICT。
-- 一个事务里：改状态、记收款、写 PAID 权益（快照类别、单元数、单价、此刻的每周额度和倍率）、更新 tenants；
-- ADDON 写 week_extras。锁顺序：订单 → tenants → week_ledger。
CREATE OR REPLACE FUNCTION billing.admin_order_confirm(p_token text, p_order text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_id uuid; v_tenant text; o billing.orders; t billing.tenants; v_actor text; v_paid bigint;
  v_reason text; v_now timestamptz; v_from timestamptz; v_until timestamptz; cv record; l billing.week_ledger;
  v_points numeric;
BEGIN
  c := billing._caller(p_token, true);
  v_id := billing._order_uuid(p_order);
  SELECT x.tenant_id INTO v_tenant FROM billing.orders x WHERE x.order_id = v_id AND x.system_code = c.system_code;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_FOUND'; END IF;
  PERFORM billing._expire_orders(c.system_code, v_tenant);
  SELECT * INTO o FROM billing.orders x WHERE x.order_id = v_id FOR UPDATE;
  IF o.status IN ('ACTIVE', 'REFUNDED', 'PARTIALLY_REFUNDED') THEN RETURN billing._order_item(o.order_id); END IF;
  IF o.status <> 'PENDING' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;

  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  v_paid := coalesce(billing._int(p_request, 'paid_fen', 0, 1000000000000, false), o.payable_fen);
  v_reason := billing._text(p_request, 'reason', '^[^[:cntrl:]]{1,200}$', v_paid <> o.payable_fen);
  v_now := clock_timestamp();
  t := billing._lock_tenant(o.system_code, o.tenant_id);

  IF o.kind IN ('OPEN', 'RENEW') THEN
    SELECT * INTO cv FROM billing._covers(o.system_code, o.tenant_id, o.kind, o.cycle,
      ARRAY(SELECT i.object_id FROM billing.order_items i WHERE i.order_id = o.order_id), v_now);
    v_from := cv.covers_from;
    v_until := cv.covers_until;
    UPDATE billing.tenants
    SET paid_from = CASE WHEN o.kind = 'RENEW' AND t.paid_until > v_now THEN coalesce(t.paid_from, v_from)
                         ELSE v_from END,
        paid_until = v_until, cycle = o.cycle, anchor_day = cv.anchor_day
    WHERE system_code = o.system_code AND tenant_id = o.tenant_id;
  ELSIF o.kind = 'ADD_OBJECT' THEN
    -- 付费期已结束或对象已有付费权益 → BILLING_CONFLICT；到 tenants.paid_until 结束
    SELECT * INTO cv FROM billing._covers(o.system_code, o.tenant_id, o.kind, o.cycle,
      ARRAY(SELECT i.object_id FROM billing.order_items i WHERE i.order_id = o.order_id), v_now);
    v_from := cv.covers_from;
    v_until := cv.covers_until;
  ELSE
    IF o.addon_week <> billing._week_start(v_now) THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    v_from := v_now;
    v_until := billing._week_end(o.addon_week);
  END IF;

  IF o.kind <> 'ADDON' THEN
    INSERT INTO billing.entitlements(system_code, tenant_id, object_id, starts_at, ends_at, source, order_id,
                                     category_code, units, monthly_price_fen, weekly_points_per_unit, multiplier)
    SELECT o.system_code, o.tenant_id, i.object_id, v_from, v_until, 'PAID', o.order_id, i.category_code, i.units,
           i.unit_price_fen, k.weekly_points_per_unit, k.multiplier
    FROM billing.order_items i
    JOIN billing.categories k ON k.system_code = o.system_code AND k.category_code = i.category_code
    WHERE i.order_id = o.order_id;
  END IF;
  UPDATE billing.orders
  SET status = 'ACTIVE', paid_fen = v_paid, confirmed_by = v_actor, confirmed_at = v_now, adjust_reason = v_reason,
      covers_from = v_from, covers_until = v_until, updated_at = v_now
  WHERE order_id = o.order_id;
  INSERT INTO billing.payments(order_id, system_code, tenant_id, amount_fen, reason, actor)
  VALUES (o.order_id, o.system_code, o.tenant_id, v_paid, v_reason, v_actor);

  -- 本周基础额度立即抬上去（周中开通 / 加塘当周就给足）
  l := billing._ledger(o.system_code, o.tenant_id, billing._week_start(v_now));
  IF o.kind = 'ADDON' THEN
    v_points := round(l.base_points * o.addon_ratio, 4);
    IF v_points <= 0 THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    INSERT INTO billing.week_extras(system_code, tenant_id, week_start, points, source, order_id)
    VALUES (o.system_code, o.tenant_id, o.addon_week, v_points, 'ADDON', o.order_id);
  END IF;
  RETURN billing._order_item(o.order_id);
END $$;

-- 取消待确认订单：{reason?, actor, actor_kind}；已取消 → 原样返回；其他状态 → BILLING_CONFLICT
CREATE OR REPLACE FUNCTION billing.admin_order_cancel(p_token text, p_order text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; v_id uuid; o billing.orders; v_actor text; v_reason text;
BEGIN
  c := billing._caller(p_token, true);
  v_id := billing._order_uuid(p_order);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  PERFORM billing._text(p_request, 'actor_kind', '^(COMPANY|PLATFORM)$', true);
  v_reason := billing._text(p_request, 'reason', '^[^[:cntrl:]]{1,200}$', false);
  SELECT * INTO o FROM billing.orders x WHERE x.order_id = v_id AND x.system_code = c.system_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_FOUND'; END IF;
  IF o.status = 'CANCELLED' THEN RETURN billing._order_item(o.order_id); END IF;
  IF o.status <> 'PENDING' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
  UPDATE billing.orders
  SET status = 'CANCELLED', cancelled_by = v_actor, cancelled_at = clock_timestamp(), cancel_reason = v_reason,
      updated_at = clock_timestamp()
  WHERE order_id = o.order_id;
  RETURN billing._order_item(o.order_id);
END $$;

-- 记退款：{amount_fen, ends_at?, drop_object_ids?, reason, actor, command_id}
--   command_id 重复 → 返回原来那笔（不重做）；累计退款不超过实收（否则 BILLING_CONFLICT）；
--   只调整这张订单产生的权益：ends_at 提前（开始时刻不早于 ends_at 的撤销），drop_object_ids 撤销；
--   之后按剩下的付费权益重算公司付费期（tenants.paid_from / paid_until，没有了就清空）和这张订单的 covers_until；
--   状态改 REFUNDED（退满）或 PARTIALLY_REFUNDED。回应 = 订单 + refund。锁顺序：订单 → tenants。
CREATE OR REPLACE FUNCTION billing.admin_order_refund(p_token text, p_order text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_id uuid; o billing.orders; r billing.refunds; v_amount bigint; v_ends timestamptz;
  v_drop text[]; v_reason text; v_actor text; v_command text; v_done bigint; v_now timestamptz := clock_timestamp();
BEGIN
  c := billing._caller(p_token, true);
  v_id := billing._order_uuid(p_order);
  v_amount := billing._int(p_request, 'amount_fen', 0, 1000000000000, true);
  v_ends := billing._time(p_request, 'ends_at');
  v_drop := billing._ids(p_request, 'drop_object_ids', false);
  v_reason := billing._text(p_request, 'reason', '^[^[:cntrl:]]{1,200}$', true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  v_command := billing._text(p_request, 'command_id', '^[A-Za-z0-9_.:-]{1,128}$', true);
  SELECT * INTO o FROM billing.orders x WHERE x.order_id = v_id AND x.system_code = c.system_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_FOUND'; END IF;
  SELECT * INTO r FROM billing.refunds x WHERE x.system_code = c.system_code AND x.command_id = v_command;
  IF FOUND THEN
    IF r.order_id <> o.order_id THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
  ELSE
    IF o.status NOT IN ('ACTIVE', 'PARTIALLY_REFUNDED') THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    IF v_amount = 0 AND v_ends IS NULL AND cardinality(v_drop) = 0 THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(v_drop) x(id)
               WHERE NOT EXISTS (SELECT 1 FROM billing.order_items i WHERE i.order_id = o.order_id
                                                                      AND i.object_id = x.id)) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
    END IF;
    SELECT coalesce(sum(x.amount_fen), 0) INTO v_done FROM billing.refunds x WHERE x.order_id = o.order_id;
    IF v_done + v_amount > o.paid_fen THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
    PERFORM billing._lock_tenant(o.system_code, o.tenant_id);

    IF v_ends IS NOT NULL THEN
      UPDATE billing.entitlements SET revoked_at = v_now
      WHERE order_id = o.order_id AND revoked_at IS NULL AND starts_at >= v_ends;
      UPDATE billing.entitlements SET ends_at = v_ends
      WHERE order_id = o.order_id AND revoked_at IS NULL AND ends_at > v_ends;
    END IF;
    IF cardinality(v_drop) > 0 THEN
      UPDATE billing.entitlements SET revoked_at = v_now
      WHERE order_id = o.order_id AND revoked_at IS NULL AND object_id = ANY(v_drop);
    END IF;
    IF o.kind <> 'ADDON' THEN
      -- 这张订单还剩权益时 covers_until 收到其中最晚的结束时刻（都撤销了就保持原值，作为历史）
      UPDATE billing.orders x
      SET covers_until = (SELECT max(e.ends_at) FROM billing.entitlements e
                          WHERE e.order_id = o.order_id AND e.revoked_at IS NULL)
      WHERE x.order_id = o.order_id
        AND EXISTS (SELECT 1 FROM billing.entitlements e WHERE e.order_id = o.order_id AND e.revoked_at IS NULL);
      UPDATE billing.tenants t
      SET (paid_from, paid_until) = (SELECT min(e.starts_at), max(e.ends_at) FROM billing.entitlements e
                                     WHERE e.system_code = o.system_code AND e.tenant_id = o.tenant_id
                                       AND e.source = 'PAID' AND e.revoked_at IS NULL)
      WHERE t.system_code = o.system_code AND t.tenant_id = o.tenant_id;
    END IF;
    BEGIN
      INSERT INTO billing.refunds(order_id, system_code, tenant_id, amount_fen, ends_at, drop_object_ids, reason,
                                  actor, command_id)
      VALUES (o.order_id, o.system_code, o.tenant_id, v_amount, v_ends, v_drop, v_reason, v_actor, v_command)
      RETURNING * INTO r;
    EXCEPTION WHEN unique_violation THEN
      -- 同一 command_id 并发用在另一张订单上
      RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
    END;
    IF v_done + v_amount > 0 THEN
      UPDATE billing.orders
      SET status = CASE WHEN v_done + v_amount >= o.paid_fen THEN 'REFUNDED' ELSE 'PARTIALLY_REFUNDED' END,
          updated_at = v_now
      WHERE order_id = o.order_id;
    END IF;
  END IF;
  RETURN billing._order_item(o.order_id) || jsonb_build_object('refund', jsonb_build_object(
    'refund_id', r.refund_id, 'amount_fen', r.amount_fen, 'ends_at', r.ends_at,
    'drop_object_ids', to_jsonb(r.drop_object_ids), 'reason', r.reason, 'actor', r.actor,
    'command_id', r.command_id, 'created_at', r.created_at));
END $$;

-- ── 接口：赠送 ─────────────────────────────────────────────────────────────────────
-- {scope: TENANT | ALL_ACTIVE, tenant_id?, kind, object_ids?, days?, points?, ratio?, campaign, reason, actor, command_id}
--   OBJECT_DAYS：给指定已核定对象建 GIFT 权益 N 天（只限 TENANT）；WEEK_POINTS / WEEK_RATIO：本周追加（来源 GIFT）；
--   EXTEND_DAYS：所有未结束的权益 ends_at 加 N 天，tenants.paid_until 与未结束订单的 covers_until 同步；RESET：reset_baseline = used_points。
--   ALL_ACTIVE：此刻有有效权益的每家公司各做一遍、各记一条 grants，共用 batch_id。
--   command_id 重复 → 返回原来的 {affected, batch_id}，不重做。
CREATE OR REPLACE FUNCTION billing.admin_grant(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_scope text; v_tenant text; v_kind text; v_ids text[]; v_days bigint; v_points numeric;
  v_ratio numeric; v_campaign text; v_reason text; v_actor text; v_command text; v_batch uuid; v_affected integer := 0;
  v_now timestamptz := clock_timestamp(); v_week date; v_tenants text[]; v_t text; v_grant uuid; v_extra numeric;
  l billing.week_ledger; b billing.grant_batches;
BEGIN
  c := billing._caller(p_token, true);
  v_scope := billing._text(p_request, 'scope', '^(TENANT|ALL_ACTIVE)$', true);
  v_kind := billing._text(p_request, 'kind', '^(OBJECT_DAYS|WEEK_POINTS|WEEK_RATIO|EXTEND_DAYS|RESET)$', true);
  v_tenant := billing._text(p_request, 'tenant_id', '^[A-Za-z0-9_-]{1,64}$', v_scope = 'TENANT');
  v_ids := billing._ids(p_request, 'object_ids', v_kind = 'OBJECT_DAYS');
  v_days := billing._int(p_request, 'days', 1, 3650, v_kind IN ('OBJECT_DAYS', 'EXTEND_DAYS'));
  v_points := billing._num(p_request, 'points', 0.0001, 999999999999, v_kind = 'WEEK_POINTS');
  v_ratio := billing._num(p_request, 'ratio', 0.0001, 10, v_kind = 'WEEK_RATIO');
  v_campaign := billing._text(p_request, 'campaign', '^[^[:cntrl:]]{1,64}$', true);
  v_reason := billing._text(p_request, 'reason', '^[^[:cntrl:]]{1,200}$', true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  v_command := billing._text(p_request, 'command_id', '^[A-Za-z0-9_.:-]{1,128}$', true);
  IF v_kind = 'OBJECT_DAYS' AND v_scope <> 'TENANT' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;

  -- 幂等：先登记 command_id；已登记（含并发的另一个先提交）→ 返回原结果
  INSERT INTO billing.grant_batches(system_code, command_id, batch_id, scope, kind)
  VALUES (c.system_code, v_command, gen_random_uuid(), v_scope, v_kind)
  ON CONFLICT DO NOTHING
  RETURNING batch_id INTO v_batch;
  IF v_batch IS NULL THEN
    SELECT * INTO b FROM billing.grant_batches x WHERE x.system_code = c.system_code AND x.command_id = v_command;
    RETURN jsonb_build_object('affected', b.affected, 'batch_id', b.batch_id);
  END IF;

  v_week := billing._week_start(v_now);
  IF v_scope = 'TENANT' THEN
    v_tenants := ARRAY[v_tenant];
  ELSE
    v_tenants := ARRAY(SELECT DISTINCT e.tenant_id FROM billing.entitlements e
                       WHERE e.system_code = c.system_code AND e.revoked_at IS NULL
                         AND e.starts_at <= v_now AND e.ends_at > v_now
                       ORDER BY 1);
  END IF;
  FOREACH v_t IN ARRAY v_tenants LOOP
    PERFORM billing._lock_tenant(c.system_code, v_t);
    IF v_kind = 'OBJECT_DAYS' AND EXISTS (
        SELECT 1 FROM unnest(v_ids) x(id)
        WHERE NOT EXISTS (SELECT 1 FROM billing.objects o
                          WHERE o.system_code = c.system_code AND o.tenant_id = v_t AND o.object_id = x.id
                            AND o.status = 'VERIFIED')) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_VERIFIED';
    END IF;
    v_extra := NULL;
    IF v_kind IN ('WEEK_RATIO', 'RESET') THEN
      l := billing._ledger(c.system_code, v_t, v_week);
      IF v_kind = 'WEEK_RATIO' THEN v_extra := round(l.base_points * v_ratio, 4); END IF;
    ELSIF v_kind = 'WEEK_POINTS' THEN
      v_extra := round(v_points, 4);
    END IF;
    INSERT INTO billing.grants(batch_id, system_code, tenant_id, kind, campaign, reason, actor, payload, command_id)
    VALUES (v_batch, c.system_code, v_t, v_kind, v_campaign, v_reason, v_actor,
            jsonb_strip_nulls(jsonb_build_object('scope', v_scope, 'days', v_days, 'ratio', v_ratio::text,
                                                 'points', v_extra::text,
                                                 'object_ids', CASE WHEN cardinality(v_ids) > 0
                                                                    THEN to_jsonb(v_ids) END)),
            v_command)
    RETURNING grant_id INTO v_grant;

    IF v_kind = 'OBJECT_DAYS' THEN
      INSERT INTO billing.entitlements(system_code, tenant_id, object_id, starts_at, ends_at, source, grant_id,
                                       category_code, units, monthly_price_fen, weekly_points_per_unit, multiplier)
      SELECT o.system_code, o.tenant_id, o.object_id, v_now,
             billing._day_end(billing._local_date(v_now) + v_days::integer), 'GIFT', v_grant, o.category_code,
             o.units, k.monthly_price_fen, k.weekly_points_per_unit, k.multiplier
      FROM billing.objects o
      JOIN billing.categories k ON k.system_code = o.system_code AND k.category_code = o.category_code
      WHERE o.system_code = c.system_code AND o.tenant_id = v_t AND o.object_id = ANY(v_ids);
    ELSIF v_kind IN ('WEEK_POINTS', 'WEEK_RATIO') THEN
      IF v_extra > 0 THEN
        INSERT INTO billing.week_extras(system_code, tenant_id, week_start, points, source, grant_id)
        VALUES (c.system_code, v_t, v_week, v_extra, 'GIFT', v_grant);
      END IF;
    ELSIF v_kind = 'EXTEND_DAYS' THEN
      UPDATE billing.entitlements SET ends_at = ends_at + make_interval(days => v_days::integer)
      WHERE system_code = c.system_code AND tenant_id = v_t AND revoked_at IS NULL AND ends_at > v_now;
      UPDATE billing.tenants SET paid_until = paid_until + make_interval(days => v_days::integer)
      WHERE system_code = c.system_code AND tenant_id = v_t AND paid_until > v_now;
      -- 订单的覆盖期跟着顺延，加塘补差按顺延后的这一期算
      UPDATE billing.orders SET covers_until = covers_until + make_interval(days => v_days::integer),
                                updated_at = v_now
      WHERE system_code = c.system_code AND tenant_id = v_t AND kind <> 'ADDON'
        AND status IN ('ACTIVE', 'PARTIALLY_REFUNDED') AND covers_until > v_now;
    ELSE
      UPDATE billing.week_ledger SET reset_baseline = used_points, updated_at = v_now
      WHERE system_code = c.system_code AND tenant_id = v_t AND week_start = v_week;
    END IF;
    v_affected := v_affected + 1;
  END LOOP;
  UPDATE billing.grant_batches SET affected = v_affected
  WHERE system_code = c.system_code AND command_id = v_command;
  RETURN jsonb_build_object('affected', v_affected, 'batch_id', v_batch);
END $$;

-- ── 接口：公司会员总览 ─────────────────────────────────────────────────────────────
-- 列表：有核定对象或有会员记录的公司，每行见 _tenant_item
CREATE OR REPLACE FUNCTION billing.admin_tenants(p_token text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; v_now timestamptz;
BEGIN
  c := billing._caller(p_token, true);
  PERFORM billing._expire_orders(c.system_code, NULL);
  v_now := clock_timestamp();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(billing._tenant_item(c.system_code, x.tenant_id, v_now) ORDER BY x.tenant_id)
    FROM (SELECT t.tenant_id FROM billing.tenants t WHERE t.system_code = c.system_code
          UNION SELECT o.tenant_id FROM billing.objects o WHERE o.system_code = c.system_code) x), '[]'::jsonb));
END $$;

-- 单家：总览一行 + entitlements、orders、grants（各最近 200 条）
CREATE OR REPLACE FUNCTION billing.admin_tenant(p_token text, p_tenant text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; v_now timestamptz;
BEGIN
  c := billing._caller(p_token, true);
  PERFORM billing._tenant_id(p_tenant);
  PERFORM billing._expire_orders(c.system_code, p_tenant);
  v_now := clock_timestamp();
  RETURN billing._tenant_item(c.system_code, p_tenant, v_now) || jsonb_build_object(
    'entitlements', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
               'entitlement_id', e.entitlement_id, 'object_id', e.object_id, 'starts_at', e.starts_at,
               'ends_at', e.ends_at, 'source', e.source, 'order_id', e.order_id, 'grant_id', e.grant_id,
               'category_code', e.category_code, 'units', e.units, 'monthly_price_fen', e.monthly_price_fen,
               'weekly_points_per_unit', e.weekly_points_per_unit::text, 'multiplier', e.multiplier::text,
               'revoked_at', e.revoked_at, 'active', e.revoked_at IS NULL AND e.starts_at <= v_now AND e.ends_at > v_now)
             ORDER BY e.ends_at DESC, e.object_id)
      FROM (SELECT * FROM billing.entitlements x WHERE x.system_code = c.system_code AND x.tenant_id = p_tenant
            ORDER BY x.ends_at DESC LIMIT 200) e), '[]'::jsonb),
    'orders', coalesce((
      SELECT jsonb_agg(billing._order_item(o.order_id) ORDER BY o.created_at DESC, o.order_id)
      FROM (SELECT x.order_id, x.created_at FROM billing.orders x
            WHERE x.system_code = c.system_code AND x.tenant_id = p_tenant
            ORDER BY x.created_at DESC LIMIT 200) o), '[]'::jsonb),
    'grants', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
               'grant_id', g.grant_id, 'batch_id', g.batch_id, 'kind', g.kind, 'campaign', g.campaign,
               'reason', g.reason, 'actor', g.actor, 'payload', g.payload, 'created_at', g.created_at)
             ORDER BY g.created_at DESC, g.grant_id)
      FROM (SELECT * FROM billing.grants x WHERE x.system_code = c.system_code AND x.tenant_id = p_tenant
            ORDER BY x.created_at DESC LIMIT 200) g), '[]'::jsonb));
END $$;

-- ── 属主与授权 ───────────────────────────────────────────────────────────────────────
DO $$
DECLARE fn regprocedure;
BEGIN
  ALTER TABLE billing.grant_batches OWNER TO huahai_owner;
  REVOKE ALL ON billing.grant_batches FROM PUBLIC;
  FOR fn IN SELECT p.oid::regprocedure FROM pg_catalog.pg_proc p
            WHERE p.pronamespace = 'billing'::regnamespace LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION
    billing.admin_objects(text, text),
    billing.admin_object_save(text, text, text, jsonb),
    billing.admin_quote(text, text, jsonb),
    billing.admin_order_create(text, text, jsonb),
    billing.admin_orders(text, jsonb),
    billing.admin_order_confirm(text, text, jsonb),
    billing.admin_order_cancel(text, text, jsonb),
    billing.admin_order_refund(text, text, jsonb),
    billing.admin_grant(text, jsonb),
    billing.admin_tenants(text),
    billing.admin_tenant(text, text)
  TO huahai_billing_service;

COMMIT;
