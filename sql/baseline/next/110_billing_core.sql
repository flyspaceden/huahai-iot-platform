-- 110：AI 收费第一期（计量）——收费服务数据库区 billing
--   （计划 docs/plans/AI_BILLING_PHASE1_PLAN_20261208 Task 1；设计 docs/plans/AI_BILLING_DESIGN_20261208.md；
--   接口与字段限制见计划“共用约定 A / C”）。
--
--   新区 billing（属主 huahai_owner，REVOKE PUBLIC）。平台级数据，不开行级安全；不引用 farm / iot 的任何对象。
--   表：
--     billing.callers         调用方登记：令牌只存 sha256；scope ∈ METER 记账 / ADMIN 管理
--     billing.models          模型登记：meter_kind ∈ TOKEN / CALL / IMAGE / SECOND
--     billing.model_prices    模型价格（只追加）：tiers（TOKEN，按输入 token 分档）与 unit_price 恰好一个非空；
--                             单价单位：TOKEN 为元 / 百万 token，其余为元每次 / 每张 / 每秒
--     billing.features        功能登记：(system_code, feature_code)，谁出钱、倍率（本期只存不算）
--     billing.change_log      模型 / 功能修改记录（只追加）
--     billing.authorizations  放行记录：一次调用 (system, feature, source_id, attempt, seq) 一行；本期恒 ALLOW / METER_ONLY
--     billing.usage_records   用量记录（只追加）：同一调用只记一行；抄下当时的单价、谁出钱、倍率与成本（元，6 位小数）
--   角色 huahai_billing_service（NOLOGIN NOINHERIT NOBYPASSRLS）：只有 billing 区 USAGE 和 8 个接口函数的 EXECUTE，
--   没有任何表权限。登录账号与凭据由部署单独配置，迁移不创建可登录账号。
--   接口函数（SECURITY DEFINER，属主 huahai_owner；第一个参数是令牌的 sha256 十六进制）：
--     authorize / record_usage / admin_models / admin_model_save / admin_features / admin_feature_save /
--     admin_usage_summary / admin_usage_records；出错一律 HUAI_REASON:BILLING_UNAUTHORIZED /
--     BILLING_SCOPE_FORBIDDEN / BILLING_REQUEST_INVALID。
--   billing.register_caller 不授权给任何角色，只有属主能调（部署时登记调用方）。
--   初始数据：IOT 的 8 个功能；qwen3.8-flash 一档价格（输入 0.8、输出 2.7）；另 4 个模型只登记不给价格。
--
-- 不依赖其他迁移，不改现有表和函数；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/110_billing_core_down.sql（有用量或放行记录时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 角色（写法照 sql/postgresql/farm/116_lab_dispatch_authorizations.sql）────────────────
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_billing_service') THEN
    CREATE ROLE huahai_billing_service NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_billing_service' AND
      (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit)) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_SERVICE_ROLE_UNSAFE';
  END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS billing;
ALTER SCHEMA billing OWNER TO huahai_owner;
REVOKE ALL ON SCHEMA billing FROM PUBLIC;
GRANT USAGE ON SCHEMA billing TO huahai_billing_service;

-- ── 表 ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS billing.callers (
    caller_code text NOT NULL,
    system_code text NOT NULL,
    scope text NOT NULL,
    token_sha256 text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT callers_pkey PRIMARY KEY (caller_code),
    CONSTRAINT callers_token_key UNIQUE (token_sha256),
    CONSTRAINT callers_code_check CHECK (caller_code ~ '^[A-Za-z0-9_.:-]{1,64}$'),
    CONSTRAINT callers_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT callers_scope_check CHECK (scope IN ('METER', 'ADMIN')),
    CONSTRAINT callers_token_check CHECK (token_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE IF NOT EXISTS billing.models (
    model_code text NOT NULL,
    provider text NOT NULL,
    meter_kind text NOT NULL,
    display_name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT models_pkey PRIMARY KEY (model_code),
    CONSTRAINT models_code_check CHECK (model_code ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT models_provider_check CHECK (provider ~ '^[a-z0-9][a-z0-9_.-]{0,31}$'),
    CONSTRAINT models_kind_check CHECK (meter_kind IN ('TOKEN', 'CALL', 'IMAGE', 'SECOND')),
    CONSTRAINT models_name_check CHECK (display_name ~ '^[^[:cntrl:]]{1,64}$')
);

CREATE TABLE IF NOT EXISTS billing.model_prices (
    price_id uuid NOT NULL DEFAULT gen_random_uuid(),
    model_code text NOT NULL REFERENCES billing.models(model_code),
    effective_from timestamptz NOT NULL,
    tiers jsonb,
    unit_price numeric,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT model_prices_pkey PRIMARY KEY (price_id),
    CONSTRAINT model_prices_one_kind_check CHECK (num_nonnulls(tiers, unit_price) = 1),
    CONSTRAINT model_prices_tiers_check CHECK (tiers IS NULL OR jsonb_typeof(tiers) = 'array'),
    CONSTRAINT model_prices_unit_check CHECK (unit_price IS NULL OR unit_price BETWEEN 0 AND 100000),
    CONSTRAINT model_prices_actor_check CHECK (created_by ~ '^[^[:cntrl:]]{1,128}$')
);
CREATE INDEX IF NOT EXISTS model_prices_model_time_idx ON billing.model_prices (model_code, effective_from DESC);

CREATE TABLE IF NOT EXISTS billing.features (
    system_code text NOT NULL,
    feature_code text NOT NULL,
    name text NOT NULL,
    payer text NOT NULL,
    multiplier numeric(8,3) NOT NULL DEFAULT 1,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT features_pkey PRIMARY KEY (system_code, feature_code),
    CONSTRAINT features_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT features_code_check CHECK (feature_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT features_name_check CHECK (name ~ '^[^[:cntrl:]]{1,64}$'),
    CONSTRAINT features_payer_check CHECK (payer IN ('TENANT', 'PLATFORM')),
    CONSTRAINT features_multiplier_check CHECK (multiplier > 0),
    CONSTRAINT features_actor_check CHECK (updated_by ~ '^[^[:cntrl:]]{1,128}$')
);

CREATE TABLE IF NOT EXISTS billing.change_log (
    change_id uuid NOT NULL DEFAULT gen_random_uuid(),
    entity text NOT NULL,
    entity_key text NOT NULL,
    before jsonb,
    after jsonb,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT change_log_pkey PRIMARY KEY (change_id),
    CONSTRAINT change_log_entity_check CHECK (entity IN ('MODEL', 'FEATURE')),
    CONSTRAINT change_log_actor_check CHECK (actor ~ '^[^[:cntrl:]]{1,128}$')
);

CREATE TABLE IF NOT EXISTS billing.authorizations (
    system_code text NOT NULL,
    feature_code text NOT NULL,
    source_id text NOT NULL,
    attempt_no integer NOT NULL,
    seq integer NOT NULL,
    tenant_id text,
    object_ids text[] NOT NULL DEFAULT '{}',
    model_code text NOT NULL,
    decision text NOT NULL DEFAULT 'ALLOW',
    mode text NOT NULL DEFAULT 'METER_ONLY',
    reason text,
    caller_code text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT authorizations_pkey PRIMARY KEY (system_code, feature_code, source_id, attempt_no, seq),
    CONSTRAINT authorizations_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT authorizations_feature_check CHECK (feature_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT authorizations_source_check CHECK (source_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT authorizations_attempt_check CHECK (attempt_no BETWEEN 1 AND 999),
    CONSTRAINT authorizations_seq_check CHECK (seq BETWEEN 1 AND 999),
    CONSTRAINT authorizations_tenant_check CHECK (tenant_id IS NULL OR tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT authorizations_objects_check CHECK (cardinality(object_ids) <= 200),
    CONSTRAINT authorizations_model_check CHECK (model_code ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT authorizations_caller_check CHECK (caller_code ~ '^[A-Za-z0-9_.:-]{1,64}$'),
    CONSTRAINT authorizations_decision_check CHECK (decision = 'ALLOW'),
    CONSTRAINT authorizations_mode_check CHECK (mode = 'METER_ONLY')
);
CREATE INDEX IF NOT EXISTS authorizations_created_idx ON billing.authorizations (created_at);

CREATE TABLE IF NOT EXISTS billing.usage_records (
    usage_id uuid NOT NULL DEFAULT gen_random_uuid(),
    system_code text NOT NULL,
    feature_code text NOT NULL,
    source_id text NOT NULL,
    attempt_no integer NOT NULL,
    seq integer NOT NULL,
    tenant_id text,
    object_ids text[] NOT NULL DEFAULT '{}',
    model_code text NOT NULL,
    outcome text NOT NULL,
    input_tokens bigint,
    image_tokens bigint,
    output_tokens bigint,
    calls bigint,
    images bigint,
    seconds numeric(12,3),
    payer text,
    feature_multiplier numeric(8,3),
    price_id uuid REFERENCES billing.model_prices(price_id),
    input_price numeric,
    output_price numeric,
    unit_price numeric,
    cost_yuan numeric(14,6),
    occurred_at timestamptz NOT NULL,
    caller_code text NOT NULL,
    imported boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT usage_records_pkey PRIMARY KEY (usage_id),
    CONSTRAINT usage_records_call_key UNIQUE (system_code, feature_code, source_id, attempt_no, seq),
    CONSTRAINT usage_records_system_check CHECK (system_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT usage_records_feature_check CHECK (feature_code ~ '^[A-Z][A-Z0-9_]{1,39}$'),
    CONSTRAINT usage_records_source_check CHECK (source_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT usage_records_attempt_check CHECK (attempt_no BETWEEN 1 AND 999),
    CONSTRAINT usage_records_seq_check CHECK (seq BETWEEN 1 AND 999),
    CONSTRAINT usage_records_tenant_check CHECK (tenant_id IS NULL OR tenant_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT usage_records_objects_check CHECK (cardinality(object_ids) <= 200),
    CONSTRAINT usage_records_model_check CHECK (model_code ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    CONSTRAINT usage_records_caller_check CHECK (caller_code ~ '^[A-Za-z0-9_.:-]{1,64}$'),
    CONSTRAINT usage_records_outcome_check CHECK (outcome IN ('SUCCEEDED', 'REJECTED', 'FAILED', 'UNKNOWN')),
    CONSTRAINT usage_records_counts_check CHECK (
      coalesce(input_tokens, 0) BETWEEN 0 AND 10000000000 AND coalesce(image_tokens, 0) BETWEEN 0 AND 10000000000
      AND coalesce(output_tokens, 0) BETWEEN 0 AND 10000000000 AND coalesce(calls, 0) BETWEEN 0 AND 10000000000
      AND coalesce(images, 0) BETWEEN 0 AND 10000000000 AND coalesce(seconds, 0) BETWEEN 0 AND 86400),
    CONSTRAINT usage_records_payer_check CHECK (payer IS NULL OR payer IN ('TENANT', 'PLATFORM')),
    CONSTRAINT usage_records_cost_check CHECK (cost_yuan IS NULL OR cost_yuan >= 0)
);
CREATE INDEX IF NOT EXISTS usage_records_occurred_idx ON billing.usage_records (occurred_at);
CREATE INDEX IF NOT EXISTS usage_records_tenant_occurred_idx ON billing.usage_records (tenant_id, occurred_at);
CREATE INDEX IF NOT EXISTS usage_records_created_idx ON billing.usage_records (created_at DESC, usage_id DESC);

-- 只追加表防改（写法照 sql/postgresql/farm/007_history_guards.sql，billing 自带一份，不引用 farm）
CREATE OR REPLACE FUNCTION billing.reject_history_mutation() RETURNS trigger LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN RAISE EXCEPTION 'billing immutable history cannot be updated or deleted'; END $$;
CREATE OR REPLACE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON billing.model_prices
    FOR EACH ROW EXECUTE FUNCTION billing.reject_history_mutation();
CREATE OR REPLACE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON billing.change_log
    FOR EACH ROW EXECUTE FUNCTION billing.reject_history_mutation();
CREATE OR REPLACE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON billing.usage_records
    FOR EACH ROW EXECUTE FUNCTION billing.reject_history_mutation();

-- ── 内部函数（不授权给任何角色，只被接口函数以属主身份调用）──────────────────────────────
-- 取请求里的字符串字段；不合格式一律 BILLING_REQUEST_INVALID
CREATE OR REPLACE FUNCTION billing._text(p jsonb, k text, pattern text, required boolean) RETURNS text
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb;
BEGIN
  IF p IS NULL OR jsonb_typeof(p) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  v := p -> k;
  IF v IS NULL OR jsonb_typeof(v) = 'null' THEN
    IF required THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
    RETURN NULL;
  END IF;
  IF jsonb_typeof(v) <> 'string' OR NOT ((v #>> '{}') ~ pattern) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  RETURN v #>> '{}';
END $$;

-- 取整数字段（JSON 数字，lo–hi）
CREATE OR REPLACE FUNCTION billing._int(p jsonb, k text, lo numeric, hi numeric, required boolean) RETURNS bigint
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb; n numeric;
BEGIN
  IF p IS NULL OR jsonb_typeof(p) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  v := p -> k;
  IF v IS NULL OR jsonb_typeof(v) = 'null' THEN
    IF required THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
    RETURN NULL;
  END IF;
  IF jsonb_typeof(v) <> 'number' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  n := (v #>> '{}')::numeric;
  IF n <> trunc(n) OR n < lo OR n > hi THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  RETURN n::bigint;
END $$;

-- 取数值字段（JSON 数字或十进制字符串，lo–hi；金额按字符串传）
CREATE OR REPLACE FUNCTION billing._num(p jsonb, k text, lo numeric, hi numeric, required boolean) RETURNS numeric
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb; n numeric;
BEGIN
  IF p IS NULL OR jsonb_typeof(p) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  v := p -> k;
  IF v IS NULL OR jsonb_typeof(v) = 'null' THEN
    IF required THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
    RETURN NULL;
  END IF;
  IF jsonb_typeof(v) = 'number' THEN
    n := (v #>> '{}')::numeric;
  ELSIF jsonb_typeof(v) = 'string' AND (v #>> '{}') ~ '^[0-9]{1,12}(\.[0-9]{1,12})?$' THEN
    n := (v #>> '{}')::numeric;
  ELSE
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  IF n < lo OR n > hi THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  RETURN n;
END $$;

-- 取带时区的时间字段（ISO 8601，如 2026-12-07T15:59:00Z）
CREATE OR REPLACE FUNCTION billing._time(p jsonb, k text) RETURNS timestamptz
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v text;
BEGIN
  v := billing._text(p, k,
    '^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}(:?[0-9]{2})?)$', false);
  IF v IS NULL THEN RETURN NULL; END IF;
  RETURN v::timestamptz;
EXCEPTION WHEN data_exception THEN
  RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
END $$;

-- 按令牌认调用方：找不到或已停用 → BILLING_UNAUTHORIZED；
-- 作用域必须对口（管理接口只认 ADMIN，放行 / 记用量只认 METER），否则 → BILLING_SCOPE_FORBIDDEN
CREATE OR REPLACE FUNCTION billing._caller(p_token text, p_admin boolean) RETURNS billing.callers
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers;
BEGIN
  SELECT * INTO c FROM billing.callers WHERE token_sha256 = p_token AND enabled;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_UNAUTHORIZED'; END IF;
  IF p_admin <> (c.scope = 'ADMIN') THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_SCOPE_FORBIDDEN'; END IF;
  RETURN c;
END $$;

-- 一次调用的公共字段；system 必须等于调用方登记的 system_code
CREATE OR REPLACE FUNCTION billing._call(p jsonb, p_system text,
    OUT system_code text, OUT feature_code text, OUT source_id text, OUT attempt_no integer, OUT seq integer,
    OUT tenant_id text, OUT object_ids text[], OUT model_code text)
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v jsonb;
BEGIN
  system_code := billing._text(p, 'system', '^[A-Z][A-Z0-9_]{1,39}$', true);
  IF system_code <> p_system THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_SCOPE_FORBIDDEN'; END IF;
  feature_code := billing._text(p, 'feature', '^[A-Z][A-Z0-9_]{1,39}$', true);
  source_id := billing._text(p, 'source_id', '^[A-Za-z0-9_.:-]{1,128}$', true);
  attempt_no := billing._int(p, 'attempt', 1, 999, true);
  seq := billing._int(p, 'seq', 1, 999, true);
  tenant_id := billing._text(p, 'tenant_id', '^[A-Za-z0-9_-]{1,64}$', false);
  model_code := billing._text(p, 'model', '^[A-Za-z0-9_.:-]{1,128}$', true);
  v := p -> 'object_ids';
  IF v IS NULL OR jsonb_typeof(v) <> 'array' OR jsonb_array_length(v) > 200
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(v) e
                WHERE jsonb_typeof(e) <> 'string' OR NOT ((e #>> '{}') ~ '^[A-Za-z0-9_-]{1,64}$')) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  object_ids := ARRAY(SELECT e #>> '{}' FROM jsonb_array_elements(v) WITH ORDINALITY AS x(e, i) ORDER BY i);
END $$;

-- 某模型在某时刻生效的价格（effective_from <= p_at 的最新一条）；没有则各列为空
CREATE OR REPLACE FUNCTION billing._price(p_model text, p_at timestamptz,
    OUT meter_kind text, OUT price_id uuid, OUT effective_from timestamptz, OUT tiers jsonb, OUT unit_price numeric)
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT m.meter_kind, p.price_id, p.effective_from, p.tiers, p.unit_price
  FROM billing.models m JOIN billing.model_prices p ON p.model_code = m.model_code
  WHERE m.model_code = p_model AND p.effective_from <= p_at
  ORDER BY p.effective_from DESC, p.created_at DESC
  LIMIT 1
$$;

-- 校验并规整分档：按 up_to_input_tokens 严格升序、最后一档为 null、单价 0–100000，单价存为字符串
CREATE OR REPLACE FUNCTION billing._tiers(v jsonb) RETURNS jsonb
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE e jsonb; i bigint; n integer; up bigint; prev bigint := 0; result jsonb := '[]';
BEGIN
  IF jsonb_typeof(v) <> 'array' OR jsonb_array_length(v) NOT BETWEEN 1 AND 10 THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  n := jsonb_array_length(v);
  FOR e, i IN SELECT x.e, x.i FROM jsonb_array_elements(v) WITH ORDINALITY AS x(e, i) LOOP
    IF jsonb_typeof(e) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
    up := billing._int(e, 'up_to_input_tokens', 1, 10000000000, false);
    IF (i = n) <> (up IS NULL) OR (up IS NOT NULL AND up <= prev) THEN
      RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
    END IF;
    prev := coalesce(up, prev);
    result := result || jsonb_build_array(jsonb_build_object(
      'up_to_input_tokens', up,
      'input', billing._num(e, 'input', 0, 100000, true)::text,
      'output', billing._num(e, 'output', 0, 100000, true)::text));
  END LOOP;
  RETURN result;
END $$;

-- 模型项（接口回应形状）
CREATE OR REPLACE FUNCTION billing._model_item(p_model text) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'model_code', m.model_code, 'provider', m.provider, 'meter_kind', m.meter_kind,
    'display_name', m.display_name,
    'price', CASE WHEN p.price_id IS NULL THEN NULL ELSE jsonb_build_object(
      'price_id', p.price_id, 'effective_from', p.effective_from, 'tiers', p.tiers,
      'unit_price', p.unit_price::text) END)
  FROM billing.models m LEFT JOIN LATERAL billing._price(m.model_code, clock_timestamp()) p ON true
  WHERE m.model_code = p_model
$$;

-- 功能项（接口回应形状）
CREATE OR REPLACE FUNCTION billing._feature_item(p_system text, p_feature text) RETURNS jsonb
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT jsonb_build_object(
    'system', f.system_code, 'feature_code', f.feature_code, 'name', f.name, 'payer', f.payer,
    'multiplier', f.multiplier::text, 'updated_by', f.updated_by, 'updated_at', f.updated_at)
  FROM billing.features f WHERE f.system_code = p_system AND f.feature_code = p_feature
$$;

-- 查询条件：from / to 为北京时间日期（最多 92 天），可选 tenant_id / feature / model
CREATE OR REPLACE FUNCTION billing._range(p jsonb,
    OUT from_at timestamptz, OUT to_at timestamptz, OUT tenant_id text, OUT feature_code text, OUT model_code text)
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE from_day date; to_day date;
BEGIN
  BEGIN
    from_day := billing._text(p, 'from', '^[0-9]{4}-[0-9]{2}-[0-9]{2}$', true)::date;
    to_day := billing._text(p, 'to', '^[0-9]{4}-[0-9]{2}-[0-9]{2}$', true)::date;
  EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END;
  IF to_day < from_day OR to_day - from_day >= 92 THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID'; END IF;
  from_at := from_day::timestamp AT TIME ZONE 'Asia/Shanghai';
  to_at := (to_day + 1)::timestamp AT TIME ZONE 'Asia/Shanghai';
  tenant_id := billing._text(p, 'tenant_id', '^[A-Za-z0-9_-]{1,64}$', false);
  feature_code := billing._text(p, 'feature', '^[A-Z][A-Z0-9_]{1,39}$', false);
  model_code := billing._text(p, 'model', '^[A-Za-z0-9_.:-]{1,128}$', false);
END $$;

-- ── 接口函数 ─────────────────────────────────────────────────────────────────────────
-- 登记调用方（只有属主能调）；同名已存在时更新令牌并重新启用
CREATE OR REPLACE FUNCTION billing.register_caller(p_caller text, p_system text, p_scope text, p_token_sha256 text)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN
  IF p_caller IS NULL OR NOT (p_caller ~ '^[A-Za-z0-9_.:-]{1,64}$')
     OR p_system IS NULL OR NOT (p_system ~ '^[A-Z][A-Z0-9_]{1,39}$')
     OR p_scope IS NULL OR p_scope NOT IN ('METER', 'ADMIN')
     OR p_token_sha256 IS NULL OR NOT (p_token_sha256 ~ '^[0-9a-f]{64}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  INSERT INTO billing.callers(caller_code, system_code, scope, token_sha256)
  VALUES (p_caller, p_system, p_scope, p_token_sha256)
  ON CONFLICT (caller_code) DO UPDATE
    SET system_code = EXCLUDED.system_code, scope = EXCLUDED.scope,
        token_sha256 = EXCLUDED.token_sha256, enabled = true;
END $$;

-- 放行（本期恒 ALLOW / METER_ONLY）；同一调用重复放行只留第一行
CREATE OR REPLACE FUNCTION billing.authorize(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; k record;
BEGIN
  c := billing._caller(p_token, false);
  SELECT * INTO k FROM billing._call(p_request, c.system_code);
  INSERT INTO billing.authorizations(system_code, feature_code, source_id, attempt_no, seq, tenant_id,
                                     object_ids, model_code, caller_code)
  VALUES (k.system_code, k.feature_code, k.source_id, k.attempt_no, k.seq, k.tenant_id,
          k.object_ids, k.model_code, c.caller_code)
  ON CONFLICT ON CONSTRAINT authorizations_pkey DO NOTHING;
  RETURN jsonb_build_object('allowed', true, 'mode', 'METER_ONLY', 'reason', NULL);
END $$;

-- 记用量：同一调用只记一行；已存在时返回已存那一行的成本
CREATE OR REPLACE FUNCTION billing.record_usage(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; k record; pr record; f record;
  v_outcome text; v_in bigint; v_image bigint; v_out bigint; v_calls bigint; v_images bigint; v_seconds numeric;
  v_at timestamptz; v_now timestamptz := clock_timestamp();
  v_input_price numeric; v_output_price numeric; v_unit_price numeric; v_qty numeric;
  v_cost numeric(14,6); v_priced boolean; v_rows integer;
BEGIN
  c := billing._caller(p_token, false);
  SELECT * INTO k FROM billing._call(p_request, c.system_code);
  v_outcome := billing._text(p_request, 'outcome', '^(SUCCEEDED|REJECTED|FAILED|UNKNOWN)$', true);
  v_in := billing._int(p_request, 'input_tokens', 0, 10000000000, false);
  v_image := billing._int(p_request, 'image_tokens', 0, 10000000000, false);
  v_out := billing._int(p_request, 'output_tokens', 0, 10000000000, false);
  v_calls := billing._int(p_request, 'calls', 0, 10000000000, false);
  v_images := billing._int(p_request, 'images', 0, 10000000000, false);
  v_seconds := round(billing._num(p_request, 'seconds', 0, 86400, false), 3);
  v_at := billing._time(p_request, 'occurred_at');
  IF v_at IS NULL OR v_at > v_now THEN v_at := v_now; END IF;

  SELECT * INTO pr FROM billing._price(k.model_code, v_at);
  v_priced := pr.price_id IS NOT NULL;
  BEGIN
    IF v_priced AND pr.meter_kind = 'TOKEN' AND pr.tiers IS NOT NULL THEN
      SELECT (t.e ->> 'input')::numeric, (t.e ->> 'output')::numeric INTO v_input_price, v_output_price
      FROM jsonb_array_elements(pr.tiers) WITH ORDINALITY AS t(e, i)
      WHERE jsonb_typeof(t.e -> 'up_to_input_tokens') = 'null'
         OR (t.e ->> 'up_to_input_tokens')::bigint >= coalesce(v_in, 0)
      ORDER BY t.i LIMIT 1;
      IF v_in IS NOT NULL OR v_out IS NOT NULL THEN
        v_cost := round((coalesce(v_in, 0) * v_input_price + coalesce(v_out, 0) * v_output_price) / 1000000, 6);
      END IF;
    ELSIF v_priced AND pr.meter_kind <> 'TOKEN' AND pr.unit_price IS NOT NULL THEN
      v_unit_price := pr.unit_price;
      v_qty := CASE pr.meter_kind WHEN 'CALL' THEN v_calls WHEN 'IMAGE' THEN v_images ELSE v_seconds END;
      v_cost := round(v_unit_price * v_qty, 6);
    END IF;
  EXCEPTION WHEN numeric_value_out_of_range THEN
    v_cost := NULL;  -- 超出 numeric(14,6) 的异常量：照记用量，成本留空待人工核对
  END;

  SELECT ft.payer, ft.multiplier INTO f FROM billing.features ft
  WHERE ft.system_code = k.system_code AND ft.feature_code = k.feature_code;

  INSERT INTO billing.usage_records(system_code, feature_code, source_id, attempt_no, seq, tenant_id, object_ids,
      model_code, outcome, input_tokens, image_tokens, output_tokens, calls, images, seconds, payer,
      feature_multiplier, price_id, input_price, output_price, unit_price, cost_yuan, occurred_at, caller_code)
  VALUES (k.system_code, k.feature_code, k.source_id, k.attempt_no, k.seq, k.tenant_id, k.object_ids,
      k.model_code, v_outcome, v_in, v_image, v_out, v_calls, v_images, v_seconds, f.payer,
      f.multiplier, pr.price_id, v_input_price, v_output_price, v_unit_price, v_cost, v_at, c.caller_code)
  ON CONFLICT ON CONSTRAINT usage_records_call_key DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  IF v_rows = 0 THEN
    SELECT u.cost_yuan, u.price_id IS NOT NULL INTO v_cost, v_priced FROM billing.usage_records u
    WHERE u.system_code = k.system_code AND u.feature_code = k.feature_code AND u.source_id = k.source_id
      AND u.attempt_no = k.attempt_no AND u.seq = k.seq;
  END IF;
  RETURN jsonb_build_object('recorded', v_rows = 1, 'cost_yuan', v_cost::text, 'priced', v_priced);
END $$;

-- 模型列表 + 未登记（用量里出现过、但没有任何价格的模型代码，含完全没登记的）
CREATE OR REPLACE FUNCTION billing.admin_models(p_token text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN
  PERFORM billing._caller(p_token, true);
  RETURN jsonb_build_object(
    'items', coalesce((SELECT jsonb_agg(billing._model_item(m.model_code) ORDER BY m.model_code)
                       FROM billing.models m), '[]'::jsonb),
    'unregistered', coalesce((
      SELECT jsonb_agg(jsonb_build_object('model_code', u.model_code, 'calls', u.calls, 'last_seen', u.last_seen)
                       ORDER BY u.model_code)
      FROM (SELECT r.model_code, count(*) AS calls, max(r.occurred_at) AS last_seen
            FROM billing.usage_records r
            WHERE NOT EXISTS (SELECT 1 FROM billing.model_prices p WHERE p.model_code = r.model_code)
            GROUP BY r.model_code) u), '[]'::jsonb));
END $$;

-- 新建或修改模型；带了 tiers / unit_price 就追加一条从现在起生效的价格（旧价格不动）
CREATE OR REPLACE FUNCTION billing.admin_model_save(p_token text, p_model_code text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  v_provider text; v_kind text; v_name text; v_actor text; v_old_kind text;
  v_has_tiers boolean; v_has_unit boolean; v_tiers jsonb; v_unit numeric; v_before jsonb; v_after jsonb;
BEGIN
  PERFORM billing._caller(p_token, true);
  IF p_model_code IS NULL OR NOT (p_model_code ~ '^[A-Za-z0-9_.:-]{1,128}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_provider := billing._text(p_request, 'provider', '^[a-z0-9][a-z0-9_.-]{0,31}$', true);
  v_kind := billing._text(p_request, 'meter_kind', '^(TOKEN|CALL|IMAGE|SECOND)$', true);
  v_name := billing._text(p_request, 'display_name', '^[^[:cntrl:]]{1,64}$', true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  v_has_tiers := jsonb_typeof(p_request -> 'tiers') IS DISTINCT FROM 'null' AND p_request ? 'tiers';
  v_has_unit := jsonb_typeof(p_request -> 'unit_price') IS DISTINCT FROM 'null' AND p_request ? 'unit_price';
  IF (v_has_tiers AND (v_has_unit OR v_kind <> 'TOKEN')) OR (v_has_unit AND v_kind = 'TOKEN') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  IF v_has_tiers THEN v_tiers := billing._tiers(p_request -> 'tiers'); END IF;
  v_unit := billing._num(p_request, 'unit_price', 0, 100000, false);

  SELECT m.meter_kind INTO v_old_kind FROM billing.models m WHERE m.model_code = p_model_code FOR UPDATE;
  -- 已有价格的模型不许换计量方式（旧价格的结构会和新方式对不上）
  IF v_old_kind IS NOT NULL AND v_old_kind <> v_kind
     AND EXISTS (SELECT 1 FROM billing.model_prices p WHERE p.model_code = p_model_code) THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_before := billing._model_item(p_model_code);
  INSERT INTO billing.models(model_code, provider, meter_kind, display_name)
  VALUES (p_model_code, v_provider, v_kind, v_name)
  ON CONFLICT (model_code) DO UPDATE
    SET provider = EXCLUDED.provider, meter_kind = EXCLUDED.meter_kind,
        display_name = EXCLUDED.display_name, updated_at = clock_timestamp();
  IF v_has_tiers OR v_has_unit THEN
    INSERT INTO billing.model_prices(model_code, effective_from, tiers, unit_price, created_by)
    VALUES (p_model_code, clock_timestamp(), v_tiers, v_unit, v_actor);
  END IF;
  v_after := billing._model_item(p_model_code);
  INSERT INTO billing.change_log(entity, entity_key, before, after, actor)
  VALUES ('MODEL', p_model_code, v_before, v_after, v_actor);
  RETURN v_after;
END $$;

-- 功能列表 + 未登记（用量里出现过、但功能表里没有的 system/feature）
CREATE OR REPLACE FUNCTION billing.admin_features(p_token text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
BEGIN
  PERFORM billing._caller(p_token, true);
  RETURN jsonb_build_object(
    'items', coalesce((SELECT jsonb_agg(billing._feature_item(f.system_code, f.feature_code)
                                        ORDER BY f.system_code, f.feature_code)
                       FROM billing.features f), '[]'::jsonb),
    'unregistered', coalesce((
      SELECT jsonb_agg(jsonb_build_object('system', u.system_code, 'feature_code', u.feature_code,
                                          'calls', u.calls, 'last_seen', u.last_seen)
                       ORDER BY u.system_code, u.feature_code)
      FROM (SELECT r.system_code, r.feature_code, count(*) AS calls, max(r.occurred_at) AS last_seen
            FROM billing.usage_records r
            WHERE NOT EXISTS (SELECT 1 FROM billing.features f
                              WHERE f.system_code = r.system_code AND f.feature_code = r.feature_code)
            GROUP BY r.system_code, r.feature_code) u), '[]'::jsonb));
END $$;

-- 新建或修改功能
CREATE OR REPLACE FUNCTION billing.admin_feature_save(p_token text, p_system text, p_feature text, p_request jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_name text; v_payer text; v_multiplier numeric; v_actor text; v_before jsonb; v_after jsonb;
BEGIN
  PERFORM billing._caller(p_token, true);
  IF p_system IS NULL OR NOT (p_system ~ '^[A-Z][A-Z0-9_]{1,39}$')
     OR p_feature IS NULL OR NOT (p_feature ~ '^[A-Z][A-Z0-9_]{1,39}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:BILLING_REQUEST_INVALID';
  END IF;
  v_name := billing._text(p_request, 'name', '^[^[:cntrl:]]{1,64}$', true);
  v_payer := billing._text(p_request, 'payer', '^(TENANT|PLATFORM)$', true);
  v_multiplier := billing._num(p_request, 'multiplier', 0.001, 99999.999, true);
  v_actor := billing._text(p_request, 'actor', '^[^[:cntrl:]]{1,128}$', true);
  PERFORM 1 FROM billing.features f WHERE f.system_code = p_system AND f.feature_code = p_feature FOR UPDATE;
  v_before := billing._feature_item(p_system, p_feature);
  INSERT INTO billing.features(system_code, feature_code, name, payer, multiplier, updated_by)
  VALUES (p_system, p_feature, v_name, v_payer, v_multiplier, v_actor)
  ON CONFLICT (system_code, feature_code) DO UPDATE
    SET name = EXCLUDED.name, payer = EXCLUDED.payer, multiplier = EXCLUDED.multiplier,
        updated_by = EXCLUDED.updated_by, updated_at = clock_timestamp();
  v_after := billing._feature_item(p_system, p_feature);
  INSERT INTO billing.change_log(entity, entity_key, before, after, actor)
  VALUES ('FEATURE', p_system || '/' || p_feature, v_before, v_after, v_actor);
  RETURN v_after;
END $$;

-- 汇总：北京时间的日 × 公司 × 功能 × 模型 × 结果 × 谁出钱（最多 5000 行）；
-- unreported：15 分钟前已放行却没有用量的调用（按放行时间的北京日）
CREATE OR REPLACE FUNCTION billing.admin_usage_summary(p_token text, p_filter jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE q record; v_rows jsonb; v_unreported jsonb; v_rows_cut boolean; v_unreported_cut boolean;
BEGIN
  PERFORM billing._caller(p_token, true);
  SELECT * INTO q FROM billing._range(p_filter);
  SELECT count(*) > 5000, coalesce(jsonb_agg(s.item ORDER BY s.ord) FILTER (WHERE s.ord <= 5000), '[]'::jsonb)
  INTO v_rows_cut, v_rows
  FROM (
    SELECT row_number() OVER (ORDER BY g.day, g.tenant_id, g.feature_code, g.model_code, g.outcome, g.payer) AS ord,
           jsonb_build_object(
             'day', to_char(g.day, 'YYYY-MM-DD'), 'tenant_id', g.tenant_id, 'feature_code', g.feature_code,
             'model_code', g.model_code, 'outcome', g.outcome, 'payer', g.payer, 'calls', g.calls,
             'input_tokens', g.input_tokens, 'image_tokens', g.image_tokens, 'output_tokens', g.output_tokens,
             'seconds', g.seconds::text, 'cost_yuan', g.cost_yuan::text, 'unpriced_calls', g.unpriced_calls) AS item
    FROM (
      SELECT (r.occurred_at AT TIME ZONE 'Asia/Shanghai')::date AS day, r.tenant_id, r.feature_code, r.model_code,
             r.outcome, r.payer, count(*) AS calls, sum(r.input_tokens) AS input_tokens,
             sum(r.image_tokens) AS image_tokens, sum(r.output_tokens) AS output_tokens,
             sum(r.seconds) AS seconds, sum(r.cost_yuan) AS cost_yuan,
             -- 未登记成本：记账时模型没有任何价格（price_id 空）；导入的历史行和有价格但没用量（失败 / 未知）的不算
             count(*) FILTER (WHERE r.price_id IS NULL AND NOT r.imported) AS unpriced_calls
      FROM billing.usage_records r
      WHERE r.occurred_at >= q.from_at AND r.occurred_at < q.to_at
        AND (q.tenant_id IS NULL OR r.tenant_id = q.tenant_id)
        AND (q.feature_code IS NULL OR r.feature_code = q.feature_code)
        AND (q.model_code IS NULL OR r.model_code = q.model_code)
      GROUP BY 1, 2, 3, 4, 5, 6
      ORDER BY 1, 2, 3, 4, 5, 6
      LIMIT 5001) g) s;
  SELECT count(*) > 5000, coalesce(jsonb_agg(s.item ORDER BY s.ord) FILTER (WHERE s.ord <= 5000), '[]'::jsonb)
  INTO v_unreported_cut, v_unreported
  FROM (
    SELECT row_number() OVER (ORDER BY g.day, g.tenant_id, g.feature_code, g.model_code) AS ord,
           jsonb_build_object('day', to_char(g.day, 'YYYY-MM-DD'), 'tenant_id', g.tenant_id,
                              'feature_code', g.feature_code, 'model_code', g.model_code, 'calls', g.calls) AS item
    FROM (
      SELECT (a.created_at AT TIME ZONE 'Asia/Shanghai')::date AS day, a.tenant_id, a.feature_code, a.model_code,
             count(*) AS calls
      FROM billing.authorizations a
      WHERE a.created_at >= q.from_at AND a.created_at < q.to_at
        AND a.created_at < clock_timestamp() - interval '15 minutes'
        AND (q.tenant_id IS NULL OR a.tenant_id = q.tenant_id)
        AND (q.feature_code IS NULL OR a.feature_code = q.feature_code)
        AND (q.model_code IS NULL OR a.model_code = q.model_code)
        AND NOT EXISTS (SELECT 1 FROM billing.usage_records r
                        WHERE r.system_code = a.system_code AND r.feature_code = a.feature_code
                          AND r.source_id = a.source_id AND r.attempt_no = a.attempt_no AND r.seq = a.seq)
      GROUP BY 1, 2, 3, 4
      ORDER BY 1, 2, 3, 4
      LIMIT 5001) g) s;
  RETURN jsonb_build_object('rows', v_rows, 'unreported', v_unreported,
                            'truncated', v_rows_cut OR v_unreported_cut);
END $$;

-- 用量明细：按 created_at 倒序，每页最多 200 条；before 是上一页最后一条的 created_at
CREATE OR REPLACE FUNCTION billing.admin_usage_records(p_token text, p_filter jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE q record; v_limit integer; v_before timestamptz; v_items jsonb; v_count integer; v_last timestamptz;
BEGIN
  PERFORM billing._caller(p_token, true);
  SELECT * INTO q FROM billing._range(p_filter);
  v_limit := coalesce(billing._int(p_filter, 'limit', 1, 200, false), 50);
  v_before := billing._time(p_filter, 'before');
  SELECT coalesce(jsonb_agg(x.item ORDER BY x.created_at DESC, x.usage_id DESC), '[]'::jsonb), count(*),
         min(x.created_at)
  INTO v_items, v_count, v_last
  FROM (
    SELECT r.created_at, r.usage_id, jsonb_build_object(
      'usage_id', r.usage_id, 'system', r.system_code, 'feature_code', r.feature_code, 'source_id', r.source_id,
      'attempt', r.attempt_no, 'seq', r.seq, 'tenant_id', r.tenant_id, 'object_ids', to_jsonb(r.object_ids),
      'model_code', r.model_code, 'outcome', r.outcome, 'input_tokens', r.input_tokens,
      'image_tokens', r.image_tokens, 'output_tokens', r.output_tokens, 'calls', r.calls, 'images', r.images,
      'seconds', r.seconds::text, 'payer', r.payer, 'feature_multiplier', r.feature_multiplier::text,
      'price_id', r.price_id, 'input_price', r.input_price::text, 'output_price', r.output_price::text,
      'unit_price', r.unit_price::text, 'cost_yuan', r.cost_yuan::text, 'occurred_at', r.occurred_at,
      'caller_code', r.caller_code, 'imported', r.imported, 'created_at', r.created_at) AS item
    FROM billing.usage_records r
    WHERE r.occurred_at >= q.from_at AND r.occurred_at < q.to_at
      AND (q.tenant_id IS NULL OR r.tenant_id = q.tenant_id)
      AND (q.feature_code IS NULL OR r.feature_code = q.feature_code)
      AND (q.model_code IS NULL OR r.model_code = q.model_code)
      AND (v_before IS NULL OR r.created_at < v_before)
    ORDER BY r.created_at DESC, r.usage_id DESC
    LIMIT v_limit) x;
  RETURN jsonb_build_object('items', v_items,
                            'next_before', CASE WHEN v_count = v_limit THEN to_jsonb(v_last) END);
END $$;

-- ── 属主与授权 ───────────────────────────────────────────────────────────────────────
DO $$
DECLARE t text; fn regprocedure;
BEGIN
  FOREACH t IN ARRAY ARRAY['callers', 'models', 'model_prices', 'features', 'change_log', 'authorizations',
                           'usage_records'] LOOP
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
    billing.authorize(text, jsonb),
    billing.record_usage(text, jsonb),
    billing.admin_models(text),
    billing.admin_model_save(text, text, jsonb),
    billing.admin_features(text),
    billing.admin_feature_save(text, text, text, jsonb),
    billing.admin_usage_summary(text, jsonb),
    billing.admin_usage_records(text, jsonb)
  TO huahai_billing_service;

-- ── 初始数据（幂等）─────────────────────────────────────────────────────────────────
INSERT INTO billing.features(system_code, feature_code, name, payer, multiplier, updated_by) VALUES
    ('IOT', 'KB_RECOGNITION', '知识库拍照 AI 识别', 'TENANT', 1, 'migration-110'),
    ('IOT', 'QUALITY_REPORT_AI', '养殖质量报告 AI 解读', 'TENANT', 1, 'migration-110'),
    ('IOT', 'KOI_DAILY_SUMMARY', '锦鲤每日摘要', 'TENANT', 1, 'migration-110'),
    ('IOT', 'LAB_DOCUMENT', '检测报告识别', 'TENANT', 1, 'migration-110'),
    ('IOT', 'KOI_SCORING', '锦鲤品相评分', 'TENANT', 1, 'migration-110'),
    ('IOT', 'AI_REPORT_INSURER', 'AI 分析报告（承保基地）', 'PLATFORM', 1, 'migration-110'),
    ('IOT', 'POND_MAP', '塘口地图识别', 'PLATFORM', 1, 'migration-110'),
    ('IOT', 'SENSOR_DOCUMENT', '传感器说明书识别', 'PLATFORM', 1, 'migration-110')
ON CONFLICT DO NOTHING;

-- 只有 qwen3.8-flash 给初始价格（线上现用单价）；其余 4 个官方单价未核实，由平台管理员在页面上填
INSERT INTO billing.models(model_code, provider, meter_kind, display_name) VALUES
    ('qwen3.8-flash', 'bailian', 'TOKEN', 'qwen3.8-flash'),
    ('qwen3-vl-plus', 'bailian', 'TOKEN', 'qwen3-vl-plus'),
    ('qwen4-35b-a3b', 'bailian', 'TOKEN', 'qwen4-35b-a3b'),
    ('qwen4-max', 'bailian', 'TOKEN', 'qwen4-max'),
    ('qwen3.8-max-0902', 'bailian', 'TOKEN', 'qwen3.8-max-0902')
ON CONFLICT DO NOTHING;

-- 初始价格用固定编号，重复执行时 ON CONFLICT 不再追加
INSERT INTO billing.model_prices(price_id, model_code, effective_from, tiers, created_by) VALUES
    ('00000000-0000-4000-8000-000000000110', 'qwen3.8-flash', '2026-01-01+08',
     '[{"up_to_input_tokens": null, "input": "0.8", "output": "2.7"}]', 'migration-110')
ON CONFLICT DO NOTHING;

COMMIT;
