-- 113：AI 收费第二期（开通与额度）——新表、参数、计费类别、优惠活动
--   （计划 docs/plans/AI_BILLING_PHASE2_PLAN_20261209 Task 1；设计 docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md；
--   取值与算法见计划“共用约定 A / B / C / D”）。
--
--   仍在 billing 区（110），不引用 farm / iot 的任何对象。金额一律为分（bigint），点数为 numeric。
--   新表：
--     billing.settings       平台参数（键限定为种子清单的 8 个；值 jsonb）
--     billing.categories     计费类别：(system, category)，单元大小与单位（MU / SQM）、每单元月价（分）、倍率、
--                            每单元每周额度（点）、启用、版本号（乐观锁）
--     billing.promotions     优惠活动：(system, FIRST_ORDER / ALL_OBJECTS / AREA_TIER)，折扣、门槛、有效期、启用、版本号
--     billing.objects        计费对象（塘 / 地块）的核定结果：类别、核定面积与单位（MU / SQM / HA）、单元数、
--                            状态 VERIFIED / RETIRED、版本号
--     billing.object_log     核定记录（只追加）
--     billing.tenants        公司会员：付费期起止、周期、锚定日、是否用过试用、第一次用完自动送的时间
--     billing.orders / order_items / payments / refunds
--                            订单（command_id 每系统唯一）、明细、收款（每单最多一笔）、退款
--     billing.grants         赠送（批量时每家公司一行、同一 batch_id；command_id + 公司唯一）
--     billing.entitlements   权益：对象 × 起止时刻 × 来源（PAID / GIFT / TRIAL），抄下当时的类别、单元数、月价、
--                            每单元每周额度、倍率
--     billing.week_ledger    每周账：基础额度（周内只增不减）、已用、重置基线
--     billing.week_extras    本周追加：ADDON / GIFT / FIRST_EXHAUST
--   改现有表：
--     authorizations：decision ∈ ALLOW / DENY、mode ∈ METER_ONLY / OBSERVE / ENFORCE；加 would_deny、denied_objects
--     usage_records：加 category_code、category_multiplier、points、charged、week_start（只加列，只追加触发器不变）
--     change_log：entity 加 SETTING / CATEGORY / PROMOTION / OBJECT
--   新函数：内部 _caller_any（令牌有效即可，不看种类）、_bool、_units（单元数）、_setting（取参数）、
--     _setting_value（校验参数值）、_category_item、_promotion_item；
--     接口（SECURITY DEFINER，只授 huahai_billing_service）：admin_settings / admin_setting_save /
--     admin_categories / admin_category_save / admin_promotions / admin_promotion_save。
--     新错误码：BILLING_NOT_FOUND、BILLING_CONFLICT（版本不符）。
--   初始数据：8 个参数（总开关 METER_ONLY，对外行为与第一期相同）；IOT 的 4 个类别（估算价，未定）；
--     3 个优惠活动（全部关着）。
--
-- 前置检查：110 已执行（billing.usage_records 存在），否则拒绝。
-- 不改 110 的任何函数；不在历史投影函数指纹契约内。可重复执行（种子不覆盖已改过的值）。
-- 回退：sql/baseline/next/rollback/113_billing_entitlement_tables_down.sql（有订单、权益、赠送或核定对象时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  IF to_regclass('billing.usage_records') IS NULL THEN
    RAISE EXCEPTION '113 被拒绝：billing 区不存在（110_billing_core 未执行）' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 新表 ───────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS billing.settings (
    setting_key text NOT NULL,
    value jsonb NOT NULL,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT settings_pkey PRIMARY KEY (setting_key),
    CONSTRAINT settings_key_check CHECK (setting_key IN ('ENFORCEMENT_MODE', 'COST_CAP_RATIO', 'ANNUAL_PAID_MONTHS',
        'WARN_RATIO', 'ORDER_HOLD_DAYS', 'TRIAL', 'ADDON', 'FIRST_EXHAUST_BONUS')),
    CONSTRAINT settings_actor_check CHECK (updated_by ~ '^[^[:cntrl:]]{1,128}$')
);

CREATE TABLE IF NOT EXISTS billing.categories (
    system_code text NOT NULL,
    category_code text NOT NULL,
    name text NOT NULL,
    unit_size numeric(12,4) NOT NULL,
    unit_measure text NOT NULL,
    monthly_price_fen bigint NOT NULL,
    multiplier numeric(8,3) NOT NULL DEFAULT 1,
    weekly_points_per_unit numeric(16,4) NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    version integer NOT NULL DEFAULT 1,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT categories_pkey PRIMARY KEY (system_code, category_code),
    CONSTRAINT categories_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT categories_code_check CHECK (category_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT categories_name_check CHECK (name ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT categories_size_check CHECK (unit_size > 0),
    CONSTRAINT categories_measure_check CHECK (unit_measure IN ('MU', 'SQM')),
    CONSTRAINT categories_price_check CHECK (monthly_price_fen BETWEEN 0 AND 100000000),
    CONSTRAINT categories_multiplier_check CHECK (multiplier > 0),
    CONSTRAINT categories_points_check CHECK (weekly_points_per_unit >= 0),
    CONSTRAINT categories_version_check CHECK (version >= 1),
    CONSTRAINT categories_actor_check CHECK (updated_by ~ '^[^[:cntrl:]]{1,128}$')
);

CREATE TABLE IF NOT EXISTS billing.promotions (
    system_code text NOT NULL,
    promotion_code text NOT NULL,
    name text NOT NULL,
    discount_ratio numeric(6,4) NOT NULL,
    threshold_units integer,
    starts_at timestamptz,
    ends_at timestamptz,
    enabled boolean NOT NULL DEFAULT false,
    version integer NOT NULL DEFAULT 1,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT promotions_pkey PRIMARY KEY (system_code, promotion_code),
    CONSTRAINT promotions_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT promotions_code_check CHECK (promotion_code IN ('FIRST_ORDER', 'ALL_OBJECTS', 'AREA_TIER')),
    CONSTRAINT promotions_name_check CHECK (name ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT promotions_ratio_check CHECK (discount_ratio > 0 AND discount_ratio <= 1),
    CONSTRAINT promotions_threshold_check CHECK (
      threshold_units IS NULL OR threshold_units >= 1),
    CONSTRAINT promotions_tier_check CHECK (promotion_code <> 'AREA_TIER' OR threshold_units IS NOT NULL),
    CONSTRAINT promotions_window_check CHECK (starts_at IS NULL OR ends_at IS NULL OR ends_at > starts_at),
    CONSTRAINT promotions_version_check CHECK (version >= 1),
    CONSTRAINT promotions_actor_check CHECK (updated_by ~ '^[^[:cntrl:]]{1,128}$')
);

CREATE TABLE IF NOT EXISTS billing.objects (
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    object_id text NOT NULL,
    display_name text NOT NULL,
    category_code text NOT NULL,
    area_value numeric(14,4) NOT NULL,
    area_unit text NOT NULL,
    units integer NOT NULL,
    status text NOT NULL DEFAULT 'VERIFIED',
    version integer NOT NULL DEFAULT 1,
    verified_by text NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT objects_pkey PRIMARY KEY (system_code, tenant_id, object_id),
    CONSTRAINT objects_category_fkey FOREIGN KEY (system_code, category_code)
      REFERENCES billing.categories(system_code, category_code),
    CONSTRAINT objects_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT objects_object_check CHECK (object_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT objects_name_check CHECK (display_name ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT objects_area_check CHECK (area_value > 0),
    CONSTRAINT objects_area_unit_check CHECK (area_unit IN ('MU', 'SQM', 'HA')),
    CONSTRAINT objects_units_check CHECK (units >= 1),
    CONSTRAINT objects_status_check CHECK (status IN ('VERIFIED', 'RETIRED')),
    CONSTRAINT objects_version_check CHECK (version >= 1),
    CONSTRAINT objects_actor_check CHECK (verified_by ~ '^[^[:cntrl:]]{1,128}$')
);

CREATE TABLE IF NOT EXISTS billing.object_log (
    log_id uuid NOT NULL DEFAULT gen_random_uuid(),
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    object_id text NOT NULL,
    before jsonb,
    after jsonb,
    reason text NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT object_log_pkey PRIMARY KEY (log_id),
    CONSTRAINT object_log_reason_check CHECK (reason ~ '^[^[:cntrl:]]{1,200}$'),
    CONSTRAINT object_log_actor_check CHECK (actor ~ '^[^[:cntrl:]]{1,128}$')
);
CREATE INDEX IF NOT EXISTS object_log_object_idx ON billing.object_log (system_code, tenant_id, object_id, created_at);

CREATE TABLE IF NOT EXISTS billing.tenants (
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    paid_from timestamptz,
    paid_until timestamptz,
    cycle text,
    anchor_day smallint,
    trial_used boolean NOT NULL DEFAULT false,
    first_exhaust_bonus_at timestamptz,
    CONSTRAINT tenants_pkey PRIMARY KEY (system_code, tenant_id),
    CONSTRAINT tenants_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT tenants_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT tenants_cycle_check CHECK (cycle IS NULL OR cycle IN ('MONTH', 'YEAR')),
    CONSTRAINT tenants_anchor_check CHECK (anchor_day IS NULL OR anchor_day BETWEEN 1 AND 31),
    CONSTRAINT tenants_paid_check CHECK (paid_from IS NULL OR paid_until IS NULL OR paid_until > paid_from)
);

CREATE TABLE IF NOT EXISTS billing.orders (
    order_id uuid NOT NULL DEFAULT gen_random_uuid(),
    order_no text NOT NULL,
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    kind text NOT NULL,
    cycle text,
    status text NOT NULL DEFAULT 'PENDING',
    list_fen bigint NOT NULL,
    discount_fen bigint NOT NULL DEFAULT 0,
    promotion_code text,
    promotion_name text,
    payable_fen bigint NOT NULL,
    paid_fen bigint,
    covers_from timestamptz,
    covers_until timestamptz,
    hold_until timestamptz NOT NULL,
    addon_ratio numeric(6,4),
    addon_week date,
    command_id text NOT NULL,
    created_by text NOT NULL,
    created_by_kind text NOT NULL,
    confirmed_by text,
    confirmed_at timestamptz,
    adjust_reason text,
    cancelled_by text,
    cancelled_at timestamptz,
    cancel_reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT orders_pkey PRIMARY KEY (order_id),
    CONSTRAINT orders_no_key UNIQUE (order_no),
    CONSTRAINT orders_command_key UNIQUE (system_code, command_id),
    CONSTRAINT orders_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT orders_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT orders_no_check CHECK (order_no ~ '^[A-Za-z0-9_-]{1,40}$'),
    CONSTRAINT orders_kind_check CHECK (kind IN ('OPEN', 'RENEW', 'ADD_OBJECT', 'ADDON')),
    CONSTRAINT orders_cycle_check CHECK (cycle IS NULL OR cycle IN ('MONTH', 'YEAR')),
    CONSTRAINT orders_cycle_kind_check CHECK (kind NOT IN ('OPEN', 'RENEW') OR cycle IS NOT NULL),
    CONSTRAINT orders_status_check CHECK (status IN ('PENDING', 'ACTIVE', 'CANCELLED', 'REFUNDED',
                                                     'PARTIALLY_REFUNDED')),
    CONSTRAINT orders_amount_check CHECK (list_fen >= 0 AND discount_fen BETWEEN 0 AND list_fen
                                          AND payable_fen = list_fen - discount_fen
                                          AND (paid_fen IS NULL OR paid_fen >= 0)),
    CONSTRAINT orders_promotion_check CHECK (promotion_code IS NULL
                                             OR promotion_code IN ('FIRST_ORDER', 'ALL_OBJECTS', 'AREA_TIER')),
    CONSTRAINT orders_promotion_name_check CHECK (promotion_name IS NULL OR promotion_name ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT orders_addon_check CHECK ((kind = 'ADDON') = (addon_ratio IS NOT NULL)
                                         AND (kind = 'ADDON') = (addon_week IS NOT NULL)
                                         AND (addon_ratio IS NULL OR addon_ratio > 0)
                                         AND (addon_week IS NULL OR extract(isodow FROM addon_week) = 1)),
    CONSTRAINT orders_covers_check CHECK (covers_from IS NULL OR covers_until IS NULL OR covers_until > covers_from),
    CONSTRAINT orders_command_check CHECK (command_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT orders_actor_check CHECK (created_by ~ '^[^[:cntrl:]]{1,128}$'
                                         AND (confirmed_by IS NULL OR confirmed_by ~ '^[^[:cntrl:]]{1,128}$')
                                         AND (cancelled_by IS NULL OR cancelled_by ~ '^[^[:cntrl:]]{1,128}$')),
    CONSTRAINT orders_actor_kind_check CHECK (created_by_kind IN ('COMPANY', 'PLATFORM')),
    CONSTRAINT orders_reason_check CHECK ((adjust_reason IS NULL OR adjust_reason ~ '^[^[:cntrl:]]{1,200}$')
                                          AND (cancel_reason IS NULL OR cancel_reason ~ '^[^[:cntrl:]]{1,200}$')),
    CONSTRAINT orders_confirmed_check CHECK (
      (status = 'PENDING' AND confirmed_at IS NULL AND paid_fen IS NULL)
      OR (status = 'CANCELLED' AND confirmed_at IS NULL AND cancelled_at IS NOT NULL)
      OR (status IN ('ACTIVE', 'REFUNDED', 'PARTIALLY_REFUNDED') AND confirmed_at IS NOT NULL
          AND confirmed_by IS NOT NULL AND paid_fen IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS orders_tenant_status_idx ON billing.orders (system_code, tenant_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS orders_status_idx ON billing.orders (system_code, status, created_at DESC);

CREATE TABLE IF NOT EXISTS billing.order_items (
    order_id uuid NOT NULL REFERENCES billing.orders(order_id),
    object_id text NOT NULL,
    display_name text NOT NULL,
    category_code text NOT NULL,
    area_value numeric(14,4) NOT NULL,
    area_unit text NOT NULL,
    units integer NOT NULL,
    unit_price_fen bigint NOT NULL,
    subtotal_fen bigint NOT NULL,
    CONSTRAINT order_items_pkey PRIMARY KEY (order_id, object_id),
    CONSTRAINT order_items_object_check CHECK (object_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT order_items_name_check CHECK (display_name ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT order_items_area_check CHECK (area_value > 0 AND area_unit IN ('MU', 'SQM', 'HA')),
    CONSTRAINT order_items_amount_check CHECK (units >= 1 AND unit_price_fen >= 0 AND subtotal_fen >= 0)
);

CREATE TABLE IF NOT EXISTS billing.payments (
    payment_id uuid NOT NULL DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL REFERENCES billing.orders(order_id),
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    amount_fen bigint NOT NULL,
    reason text,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT payments_pkey PRIMARY KEY (payment_id),
    CONSTRAINT payments_order_key UNIQUE (order_id),
    CONSTRAINT payments_amount_check CHECK (amount_fen >= 0),
    CONSTRAINT payments_reason_check CHECK (reason IS NULL OR reason ~ '^[^[:cntrl:]]{1,200}$'),
    CONSTRAINT payments_actor_check CHECK (actor ~ '^[^[:cntrl:]]{1,128}$')
);
CREATE INDEX IF NOT EXISTS payments_tenant_idx ON billing.payments (system_code, tenant_id, created_at);

CREATE TABLE IF NOT EXISTS billing.refunds (
    refund_id uuid NOT NULL DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL REFERENCES billing.orders(order_id),
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    amount_fen bigint NOT NULL,
    ends_at timestamptz,
    drop_object_ids text[] NOT NULL DEFAULT '{}',
    reason text NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT refunds_pkey PRIMARY KEY (refund_id),
    CONSTRAINT refunds_amount_check CHECK (amount_fen >= 0),
    CONSTRAINT refunds_objects_check CHECK (cardinality(drop_object_ids) <= 200),
    CONSTRAINT refunds_reason_check CHECK (reason ~ '^[^[:cntrl:]]{1,200}$'),
    CONSTRAINT refunds_actor_check CHECK (actor ~ '^[^[:cntrl:]]{1,128}$')
);
CREATE INDEX IF NOT EXISTS refunds_order_idx ON billing.refunds (order_id);

CREATE TABLE IF NOT EXISTS billing.grants (
    grant_id uuid NOT NULL DEFAULT gen_random_uuid(),
    batch_id uuid,
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    kind text NOT NULL,
    campaign text NOT NULL,
    reason text NOT NULL,
    actor text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}',
    command_id text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT grants_pkey PRIMARY KEY (grant_id),
    CONSTRAINT grants_command_key UNIQUE (system_code, command_id, tenant_id),
    CONSTRAINT grants_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT grants_kind_check CHECK (kind IN ('OBJECT_DAYS', 'WEEK_POINTS', 'WEEK_RATIO', 'EXTEND_DAYS',
                                                 'RESET', 'TRIAL', 'FIRST_EXHAUST')),
    CONSTRAINT grants_campaign_check CHECK (campaign ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT grants_reason_check CHECK (reason ~ '^[^[:cntrl:]]{1,200}$'),
    CONSTRAINT grants_actor_check CHECK (actor ~ '^[^[:cntrl:]]{1,128}$'),
    CONSTRAINT grants_payload_check CHECK (jsonb_typeof(payload) = 'object'),
    CONSTRAINT grants_command_check CHECK (command_id IS NULL OR command_id ~ '^[A-Za-z0-9_.:-]{1,128}$')
);
CREATE INDEX IF NOT EXISTS grants_tenant_idx ON billing.grants (system_code, tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS grants_batch_idx ON billing.grants (batch_id);

CREATE TABLE IF NOT EXISTS billing.entitlements (
    entitlement_id uuid NOT NULL DEFAULT gen_random_uuid(),
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    object_id text NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    source text NOT NULL,
    order_id uuid REFERENCES billing.orders(order_id),
    grant_id uuid REFERENCES billing.grants(grant_id),
    category_code text NOT NULL,
    units integer NOT NULL,
    monthly_price_fen bigint NOT NULL,
    weekly_points_per_unit numeric(16,4) NOT NULL,
    multiplier numeric(8,3) NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT entitlements_pkey PRIMARY KEY (entitlement_id),
    CONSTRAINT entitlements_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT entitlements_object_check CHECK (object_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT entitlements_window_check CHECK (ends_at > starts_at),
    CONSTRAINT entitlements_source_check CHECK (source IN ('PAID', 'GIFT', 'TRIAL')),
    CONSTRAINT entitlements_origin_check CHECK ((source = 'PAID') = (order_id IS NOT NULL)),
    CONSTRAINT entitlements_snapshot_check CHECK (units >= 1 AND monthly_price_fen >= 0
                                                  AND weekly_points_per_unit >= 0 AND multiplier > 0)
);
CREATE INDEX IF NOT EXISTS entitlements_tenant_ends_idx ON billing.entitlements (system_code, tenant_id, ends_at);
CREATE INDEX IF NOT EXISTS entitlements_object_idx ON billing.entitlements (system_code, tenant_id, object_id, ends_at);
CREATE INDEX IF NOT EXISTS entitlements_order_idx ON billing.entitlements (order_id);
CREATE INDEX IF NOT EXISTS entitlements_category_idx ON billing.entitlements (system_code, category_code, ends_at);

CREATE TABLE IF NOT EXISTS billing.week_ledger (
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    week_start date NOT NULL,
    base_points numeric(16,4) NOT NULL DEFAULT 0,
    used_points numeric(16,6) NOT NULL DEFAULT 0,
    reset_baseline numeric(16,6) NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT week_ledger_pkey PRIMARY KEY (system_code, tenant_id, week_start),
    CONSTRAINT week_ledger_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT week_ledger_monday_check CHECK (extract(isodow FROM week_start) = 1),
    CONSTRAINT week_ledger_points_check CHECK (base_points >= 0 AND used_points >= 0
                                               AND reset_baseline BETWEEN 0 AND used_points)
);

CREATE TABLE IF NOT EXISTS billing.week_extras (
    extra_id uuid NOT NULL DEFAULT gen_random_uuid(),
    system_code text NOT NULL,
    tenant_id text NOT NULL,
    week_start date NOT NULL,
    points numeric(16,4) NOT NULL,
    source text NOT NULL,
    order_id uuid REFERENCES billing.orders(order_id),
    grant_id uuid REFERENCES billing.grants(grant_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT week_extras_pkey PRIMARY KEY (extra_id),
    CONSTRAINT week_extras_order_key UNIQUE (order_id),
    CONSTRAINT week_extras_tenant_check CHECK (tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT week_extras_monday_check CHECK (extract(isodow FROM week_start) = 1),
    CONSTRAINT week_extras_points_check CHECK (points > 0),
    CONSTRAINT week_extras_source_check CHECK (source IN ('ADDON', 'GIFT', 'FIRST_EXHAUST')),
    CONSTRAINT week_extras_origin_check CHECK ((source = 'ADDON') = (order_id IS NOT NULL)
                                               AND (source = 'ADDON' OR grant_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS week_extras_tenant_week_idx ON billing.week_extras (system_code, tenant_id, week_start);

CREATE OR REPLACE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON billing.object_log
    FOR EACH ROW EXECUTE FUNCTION billing.reject_history_mutation();

-- ── 改现有表 ───────────────────────────────────────────────────────────────────────
ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_decision_check;
ALTER TABLE billing.authorizations ADD CONSTRAINT authorizations_decision_check
    CHECK (decision IN ('ALLOW', 'DENY'));
ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_mode_check;
ALTER TABLE billing.authorizations ADD CONSTRAINT authorizations_mode_check
    CHECK (mode IN ('METER_ONLY', 'OBSERVE', 'ENFORCE'));
ALTER TABLE billing.authorizations ADD COLUMN IF NOT EXISTS would_deny text;
ALTER TABLE billing.authorizations ADD COLUMN IF NOT EXISTS denied_objects text[] NOT NULL DEFAULT '{}';
ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_would_deny_check;
ALTER TABLE billing.authorizations ADD CONSTRAINT authorizations_would_deny_check
    CHECK (would_deny IS NULL OR would_deny IN ('NOT_ENTITLED', 'EXPIRED', 'QUOTA_EXHAUSTED'));
ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_denied_objects_check;
ALTER TABLE billing.authorizations ADD CONSTRAINT authorizations_denied_objects_check
    CHECK (cardinality(denied_objects) <= 200);

ALTER TABLE billing.usage_records ADD COLUMN IF NOT EXISTS category_code text;
ALTER TABLE billing.usage_records ADD COLUMN IF NOT EXISTS category_multiplier numeric(8,3);
ALTER TABLE billing.usage_records ADD COLUMN IF NOT EXISTS points numeric(16,6);
ALTER TABLE billing.usage_records ADD COLUMN IF NOT EXISTS charged boolean NOT NULL DEFAULT false;
ALTER TABLE billing.usage_records ADD COLUMN IF NOT EXISTS week_start date;
ALTER TABLE billing.usage_records DROP CONSTRAINT IF EXISTS usage_records_points_check;
ALTER TABLE billing.usage_records ADD CONSTRAINT usage_records_points_check
    CHECK ((points IS NULL OR points >= 0) AND (category_multiplier IS NULL OR category_multiplier > 0)
           AND (NOT charged OR (points IS NOT NULL AND week_start IS NOT NULL)));
CREATE INDEX IF NOT EXISTS usage_records_tenant_week_idx ON billing.usage_records (system_code, tenant_id, week_start)
    WHERE charged;

ALTER TABLE billing.change_log DROP CONSTRAINT IF EXISTS change_log_entity_check;
ALTER TABLE billing.change_log ADD CONSTRAINT change_log_entity_check
    CHECK (entity IN ('MODEL', 'FEATURE', 'SETTING', 'CATEGORY', 'PROMOTION', 'OBJECT'));

-- ── 内部函数（不授权给任何角色）────────────────────────────────────────────────────────
-- 按令牌认调用方，不看种类（check / tenant_quota 两种令牌都能调）；找不到或已停用 → BILLING_UNAUTHORIZED
CREATE OR REPLACE FUNCTION billing._caller_any(p_token text) RETURNS billing.callers
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers;
BEGIN
  SELECT * INTO c FROM billing.callers WHERE token_sha256 = p_token AND enabled;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_UNAUTHORIZED'; END IF;
  RETURN c;
END $$;

-- 取布尔字段
CREATE OR REPLACE FUNCTION billing._bool(p jsonb, k text, required boolean) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb;
BEGIN
  IF p IS NULL OR jsonb_typeof(p) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  v := p -> k;
  IF v IS NULL OR jsonb_typeof(v) = 'null' THEN
    IF required THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
    RETURN NULL;
  END IF;
  IF jsonb_typeof(v) <> 'boolean' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  RETURN (v #>> '{}')::boolean;
END $$;

-- 单元数：核定面积换成类别单位后 ÷ 单元大小，保留 6 位小数后向上取整，最少 1。
-- 1 亩 = 2000/3 平方米，1 公顷 = 15 亩
CREATE OR REPLACE FUNCTION billing._units(p_area numeric, p_area_unit text, p_size numeric, p_measure text)
    RETURNS integer LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_mu numeric; v_x numeric;
BEGIN
  IF p_area IS NULL OR p_area <= 0 OR p_size IS NULL OR p_size <= 0
     OR p_area_unit IS NULL OR p_area_unit NOT IN ('MU', 'SQM', 'HA')
     OR p_measure IS NULL OR p_measure NOT IN ('MU', 'SQM') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  IF p_measure = 'SQM' THEN
    v_x := CASE p_area_unit WHEN 'SQM' THEN p_area WHEN 'MU' THEN p_area * 2000 / 3
                            ELSE p_area * 15 * 2000 / 3 END;
  ELSE
    v_mu := CASE p_area_unit WHEN 'MU' THEN p_area WHEN 'HA' THEN p_area * 15 ELSE p_area * 3 / 2000 END;
    v_x := v_mu;
  END IF;
  RETURN greatest(1, ceil(round(v_x / p_size, 6)))::integer;
END $$;

-- 取参数当前值（键不存在时为 null）
CREATE OR REPLACE FUNCTION billing._setting(p_key text) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT s.value FROM billing.settings s WHERE s.setting_key = p_key
$$;

-- 校验并规整参数值；键不在清单里或值不合格 → BILLING_REQUEST_INVALID
CREATE OR REPLACE FUNCTION billing._setting_value(p_key text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb; t jsonb;
BEGIN
  v := p_request -> 'value';
  IF v IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  CASE p_key
    WHEN 'ENFORCEMENT_MODE' THEN
      RETURN to_jsonb(billing._text(p_request, 'value', '^(METER_ONLY|OBSERVE|ENFORCE)$', true));
    WHEN 'COST_CAP_RATIO' THEN
      RETURN to_jsonb(billing._num(p_request, 'value', 0.0001, 1, true));
    WHEN 'ANNUAL_PAID_MONTHS' THEN
      RETURN to_jsonb(billing._int(p_request, 'value', 1, 12, true));
    WHEN 'WARN_RATIO' THEN
      RETURN to_jsonb(billing._num(p_request, 'value', 0.01, 0.99, true));
    WHEN 'ORDER_HOLD_DAYS' THEN
      RETURN to_jsonb(billing._int(p_request, 'value', 1, 90, true));
    WHEN 'TRIAL' THEN
      IF jsonb_typeof(v) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
      RETURN jsonb_build_object('enabled', billing._bool(v, 'enabled', true),
                                'days', billing._int(v, 'days', 1, 365, true),
                                'quota_ratio', billing._num(v, 'quota_ratio', 0.01, 1, true));
    WHEN 'ADDON' THEN
      IF jsonb_typeof(v) <> 'object' OR jsonb_typeof(v -> 'tiers') IS DISTINCT FROM 'array'
         OR jsonb_array_length(v -> 'tiers') NOT BETWEEN 1 AND 5
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(v -> 'tiers') e
                    WHERE jsonb_typeof(e) <> 'number' OR (e #>> '{}')::numeric <= 0
                       OR (e #>> '{}')::numeric > 10) THEN
        RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
      END IF;
      SELECT jsonb_agg(DISTINCT (e #>> '{}')::numeric ORDER BY (e #>> '{}')::numeric) INTO t
      FROM jsonb_array_elements(v -> 'tiers') e;
      RETURN jsonb_build_object('tiers', t, 'markup', billing._num(v, 'markup', 0.01, 100, true));
    WHEN 'FIRST_EXHAUST_BONUS' THEN
      IF jsonb_typeof(v) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
      RETURN jsonb_build_object('enabled', billing._bool(v, 'enabled', true),
                                'ratio', billing._num(v, 'ratio', 0.01, 10, true));
    ELSE
      RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END CASE;
END $$;

-- 类别项（接口回应形状；数值按字符串）
CREATE OR REPLACE FUNCTION billing._category_item(p_system text, p_code text) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'category_code', k.category_code, 'name', k.name, 'unit_size', k.unit_size::text,
    'unit_measure', k.unit_measure, 'monthly_price_fen', k.monthly_price_fen, 'multiplier', k.multiplier::text,
    'weekly_points_per_unit', k.weekly_points_per_unit::text, 'enabled', k.enabled, 'version', k.version,
    'updated_by', k.updated_by, 'updated_at', k.updated_at)
  FROM billing.categories k WHERE k.system_code = p_system AND k.category_code = p_code
$$;

-- 优惠活动项
CREATE OR REPLACE FUNCTION billing._promotion_item(p_system text, p_code text) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'promotion_code', p.promotion_code, 'name', p.name, 'discount_ratio', p.discount_ratio::text,
    'threshold_units', p.threshold_units, 'starts_at', p.starts_at, 'ends_at', p.ends_at,
    'enabled', p.enabled, 'version', p.version, 'updated_by', p.updated_by, 'updated_at', p.updated_at)
  FROM billing.promotions p WHERE p.system_code = p_system AND p.promotion_code = p_code
$$;

-- ── 接口函数 ─────────────────────────────────────────────────────────────────────────
-- 参数列表（平台级，不分系统）
CREATE OR REPLACE FUNCTION billing.admin_settings(p_token text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN
  PERFORM billing._caller(p_token, true);
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(jsonb_build_object('key', s.setting_key, 'value', s.value, 'updated_by', s.updated_by,
                                        'updated_at', s.updated_at) ORDER BY s.setting_key)
    FROM billing.settings s), '[]'::jsonb));
END $$;

-- 改一个参数：{value, reason?, actor}；改总开关必须带原因
CREATE OR REPLACE FUNCTION billing.admin_setting_save(p_token text, p_key text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_value jsonb; v_reason text; v_actor text; v_before jsonb; s billing.settings;
BEGIN
  PERFORM billing._caller(p_token, true);
  IF p_key IS NULL OR NOT EXISTS (SELECT 1 FROM billing.settings x WHERE x.setting_key = p_key) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  v_reason := billing._text(p_request, 'reason', '^[^[:cntrl:]]{1,200}$', p_key = 'ENFORCEMENT_MODE');
  v_value := billing._setting_value(p_key, p_request);
  SELECT x.value INTO v_before FROM billing.settings x WHERE x.setting_key = p_key FOR UPDATE;
  UPDATE billing.settings SET value = v_value, updated_by = v_actor, updated_at = clock_timestamp()
  WHERE setting_key = p_key RETURNING * INTO s;
  INSERT INTO billing.change_log(entity, entity_key, before, after, actor)
  VALUES ('SETTING', p_key, jsonb_build_object('value', v_before),
          jsonb_build_object('value', v_value, 'reason', v_reason), v_actor);
  RETURN jsonb_build_object('key', s.setting_key, 'value', s.value, 'updated_by', s.updated_by,
                            'updated_at', s.updated_at);
END $$;

-- 计费类别列表（调用方所在系统）
CREATE OR REPLACE FUNCTION billing.admin_categories(p_token text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers;
BEGIN
  c := billing._caller(p_token, true);
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(billing._category_item(k.system_code, k.category_code) ORDER BY k.category_code)
    FROM billing.categories k WHERE k.system_code = c.system_code), '[]'::jsonb));
END $$;

-- 新建或修改类别：expected_version 为 0 表示新建；不符 → BILLING_CONFLICT。
-- 不带 weekly_points_per_unit 时按 月价 × COST_CAP_RATIO × 12 ÷ 52 自动算（4 位小数）。
-- apply_now = true 时同时把这个类别此刻有效的权益上的每周额度和倍率改成新值（月价不改；试用权益乘试用比例）。
CREATE OR REPLACE FUNCTION billing.admin_category_save(p_token text, p_code text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_name text; v_size numeric; v_measure text; v_price bigint; v_multiplier numeric;
  v_points numeric; v_enabled boolean; v_apply boolean; v_expected bigint; v_actor text;
  v_before jsonb; v_after jsonb; v_now timestamptz := clock_timestamp();
BEGIN
  c := billing._caller(p_token, true);
  IF p_code IS NULL OR NOT (p_code ~ '^[A-Z][A-Z0-9_]{1,39}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_name := billing._text(p_request, 'name', '^[^[:cntrl:]]{1,64}$', true);
  v_size := billing._num(p_request, 'unit_size', 0.0001, 99999999, true);
  v_measure := billing._text(p_request, 'unit_measure', '^(MU|SQM)$', true);
  v_price := billing._int(p_request, 'monthly_price_fen', 0, 100000000, true);
  v_multiplier := billing._num(p_request, 'multiplier', 0.001, 99999.999, true);
  v_points := billing._num(p_request, 'weekly_points_per_unit', 0, 999999999999, false);
  v_enabled := billing._bool(p_request, 'enabled', true);
  v_apply := coalesce(billing._bool(p_request, 'apply_now', false), false);
  v_expected := billing._int(p_request, 'expected_version', 0, 2147483647, true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  IF v_points IS NULL THEN
    v_points := round(v_price * (billing._setting('COST_CAP_RATIO') #>> '{}')::numeric * 12 / 52, 4);
  END IF;

  IF v_expected = 0 THEN
    -- 新建：直接 INSERT；已存在（含并发的另一个新建先提交）→ BILLING_CONFLICT
    v_before := NULL;
    BEGIN
      INSERT INTO billing.categories(system_code, category_code, name, unit_size, unit_measure, monthly_price_fen,
                                     multiplier, weekly_points_per_unit, enabled, updated_by)
      VALUES (c.system_code, p_code, v_name, v_size, v_measure, v_price, v_multiplier, round(v_points, 4),
              v_enabled, v_actor);
    EXCEPTION WHEN unique_violation THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT';
    END;
  ELSE
    -- 修改：先锁行取改前快照，再只在版本号相符时改；不存在或不符 → BILLING_CONFLICT
    PERFORM 1 FROM billing.categories k
    WHERE k.system_code = c.system_code AND k.category_code = p_code FOR UPDATE;
    v_before := billing._category_item(c.system_code, p_code);
    UPDATE billing.categories
    SET name = v_name, unit_size = v_size, unit_measure = v_measure, monthly_price_fen = v_price,
        multiplier = v_multiplier, weekly_points_per_unit = round(v_points, 4), enabled = v_enabled,
        version = version + 1, updated_by = v_actor, updated_at = v_now
    WHERE system_code = c.system_code AND category_code = p_code AND version = v_expected;
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
  END IF;
  IF v_apply THEN
    UPDATE billing.entitlements e
    -- 试用权益保留试用开始时记下的额度比例（114 写在 TRIAL 赠送的 payload.quota_ratio 里，没有按 1）
    SET weekly_points_per_unit = round(v_points * CASE WHEN e.source = 'TRIAL' THEN coalesce(
          (SELECT (g.payload ->> 'quota_ratio')::numeric FROM billing.grants g WHERE g.grant_id = e.grant_id), 1)
          ELSE 1 END, 4),
        multiplier = v_multiplier
    WHERE e.system_code = c.system_code AND e.category_code = p_code AND e.revoked_at IS NULL
      AND e.starts_at <= v_now AND e.ends_at > v_now;
  END IF;
  v_after := billing._category_item(c.system_code, p_code);
  INSERT INTO billing.change_log(entity, entity_key, before, after, actor)
  VALUES ('CATEGORY', c.system_code || '/' || p_code, v_before,
          v_after || jsonb_build_object('apply_now', v_apply), v_actor);
  RETURN v_after;
END $$;

-- 优惠活动列表
CREATE OR REPLACE FUNCTION billing.admin_promotions(p_token text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers;
BEGIN
  c := billing._caller(p_token, true);
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(billing._promotion_item(p.system_code, p.promotion_code) ORDER BY p.promotion_code)
    FROM billing.promotions p WHERE p.system_code = c.system_code), '[]'::jsonb));
END $$;

-- 修改优惠活动（只改已有的三种）：不存在 → BILLING_NOT_FOUND；版本不符 → BILLING_CONFLICT
CREATE OR REPLACE FUNCTION billing.admin_promotion_save(p_token text, p_code text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_name text; v_ratio numeric; v_threshold bigint; v_starts timestamptz; v_ends timestamptz;
  v_enabled boolean; v_expected bigint; v_actor text; v_before jsonb; v_after jsonb;
BEGIN
  c := billing._caller(p_token, true);
  IF p_code IS NULL OR p_code NOT IN ('FIRST_ORDER', 'ALL_OBJECTS', 'AREA_TIER') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_name := billing._text(p_request, 'name', '^[^[:cntrl:]]{1,64}$', true);
  v_ratio := billing._num(p_request, 'discount_ratio', 0.0001, 1, true);
  v_threshold := billing._int(p_request, 'threshold_units', 1, 1000000, p_code = 'AREA_TIER');
  v_starts := billing._time(p_request, 'starts_at');
  v_ends := billing._time(p_request, 'ends_at');
  v_enabled := billing._bool(p_request, 'enabled', true);
  v_expected := billing._int(p_request, 'expected_version', 1, 2147483647, true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  IF v_starts IS NOT NULL AND v_ends IS NOT NULL AND v_ends <= v_starts THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;

  PERFORM 1 FROM billing.promotions p
  WHERE p.system_code = c.system_code AND p.promotion_code = p_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_NOT_FOUND'; END IF;
  v_before := billing._promotion_item(c.system_code, p_code);
  UPDATE billing.promotions
  SET name = v_name, discount_ratio = v_ratio, threshold_units = v_threshold, starts_at = v_starts,
      ends_at = v_ends, enabled = v_enabled, version = version + 1, updated_by = v_actor,
      updated_at = clock_timestamp()
  WHERE system_code = c.system_code AND promotion_code = p_code AND version = v_expected;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_CONFLICT'; END IF;
  v_after := billing._promotion_item(c.system_code, p_code);
  INSERT INTO billing.change_log(entity, entity_key, before, after, actor)
  VALUES ('PROMOTION', c.system_code || '/' || p_code, v_before, v_after, v_actor);
  RETURN v_after;
END $$;

-- ── 属主与授权 ───────────────────────────────────────────────────────────────────────
DO $$
DECLARE t text; fn regprocedure;
BEGIN
  FOREACH t IN ARRAY ARRAY['settings', 'categories', 'promotions', 'objects', 'object_log', 'tenants', 'orders',
                           'order_items', 'payments', 'refunds', 'grants', 'entitlements', 'week_ledger',
                           'week_extras'] LOOP
    EXECUTE format('ALTER TABLE billing.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON billing.%I FROM PUBLIC', t);
  END LOOP;
  FOR fn IN SELECT p.oid::regprocedure FROM pg_catalog.pg_proc p
            WHERE p.pronamespace = 'billing'::regnamespace LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION
    billing.admin_settings(text),
    billing.admin_setting_save(text, text, jsonb),
    billing.admin_categories(text),
    billing.admin_category_save(text, text, jsonb),
    billing.admin_promotions(text),
    billing.admin_promotion_save(text, text, jsonb)
  TO huahai_billing_service;

-- ── 初始数据（幂等，不覆盖已改过的值）────────────────────────────────────────────────
INSERT INTO billing.settings(setting_key, value, updated_by) VALUES
    ('ENFORCEMENT_MODE', '"METER_ONLY"', 'migration-113'),
    ('COST_CAP_RATIO', '0.2', 'migration-113'),
    ('ANNUAL_PAID_MONTHS', '10', 'migration-113'),
    ('WARN_RATIO', '0.8', 'migration-113'),
    ('ORDER_HOLD_DAYS', '7', 'migration-113'),
    ('TRIAL', '{"enabled": false, "days": 30, "quota_ratio": 1}', 'migration-113'),
    ('ADDON', '{"tiers": [0.5, 1], "markup": 1.5}', 'migration-113'),
    ('FIRST_EXHAUST_BONUS', '{"enabled": true, "ratio": 0.5}', 'migration-113')
ON CONFLICT DO NOTHING;

-- 总设计 8.1 的估算值（未定价，METER_ONLY 下不起作用）；每单元每周额度 = 月价 × 0.2 × 12 ÷ 52
INSERT INTO billing.categories(system_code, category_code, name, unit_size, unit_measure, monthly_price_fen,
                               multiplier, weekly_points_per_unit, updated_by)
SELECT 'IOT', x.code, x.name, x.size, x.measure, x.price, x.multiplier, round(x.price * 0.2 * 12 / 52, 4),
       'migration-113'
FROM (VALUES ('VEGETABLE', '种菜', 1, 'MU', 600, 1),
             ('ORCHARD', '种果树', 5, 'MU', 1500, 1),
             ('FISH', '养鱼', 1, 'MU', 1000, 1),
             ('KOI', '养锦鲤', 100, 'SQM', 49000, 10)) AS x(code, name, size, measure, price, multiplier)
ON CONFLICT DO NOTHING;

INSERT INTO billing.promotions(system_code, promotion_code, name, discount_ratio, threshold_units, enabled,
                               updated_by) VALUES
    ('IOT', 'FIRST_ORDER', '首单优惠', 0.9, NULL, false, 'migration-113'),
    ('IOT', 'ALL_OBJECTS', '全开优惠', 0.95, NULL, false, 'migration-113'),
    ('IOT', 'AREA_TIER', '面积阶梯', 0.8, 100, false, 'migration-113')
ON CONFLICT DO NOTHING;

COMMIT;
