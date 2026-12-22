-- 151：设备进出库第一步——型号、单据、进货、库存、出库、零售客户
--   （设计稿 docs/plans/DEVICE_STOCK_SHIPPING_DESIGN_20261214.md 第 6、7 节；
--   接口形状、错误码、函数清单见 docs/plans/DEVICE_STOCK_STEP1_PLAN_20261221.md）。
--
--   新 schema stock（属主 huahai_owner）。表和视图只授给 huahai_admin_rpc_owner（不能登录），
--   huahai_farm_runtime、huahai_admin_login、huahai_stock_recognition 没有任何表权限。
--     counters 发号；models 型号；model_aliases 单据上的写法；documents / document_files 单据和原件；
--     receipts / receipt_lines 进货；devices 设备；customers 零售客户；shipments / shipment_lines 出库；
--     part_adjustments 配件盘点（只追加）；change_log 改动记录（只追加）。
--   视图（按属主读，绕过行级安全，只给 huahai_admin_rpc_owner）：
--     organization_names 公司名；shipment_holders 出库单的收货方；device_rows 设备加型号和现在的收货方。
--
--   下划线开头的是内部函数，不授给任何能登录的账号。
--   admin_rpc.stock_*：后台接口用，SECURITY DEFINER，属主 huahai_admin_rpc_owner，只授 huahai_admin_login；
--     每个都先判平台超管（admin_rpc.role_settings_actor()，否则 ROLE_FORBIDDEN）。
--     写函数：幂等（begin / finish_idempotent_write）→ 业务 → stock.change_log → write_success_audit。
--     请求摘要里文件只放 sha256；改动记录里电话只留后四位，不放单据原件和识别内容。
--     进货单的函数叫 stock_purchase*，不能叫 stock_receipt*：后台启动核对（phase4/phase5_contract_status）
--     不许 admin_rpc 里有名字带 receipt、dispatch、oss 等字样的函数，有就拒绝启动。
--   stock.recognition_claim / recognition_file / recognition_finish：识别进程用，只授角色 huahai_stock_recognition
--     （NOLOGIN；能登录的账号由部署时建）。
--
--   并发：出库按编号顺序锁设备行再核对状态，部分唯一索引兜底；配件锁型号行后核对结存；
--   后台写调用是 SERIALIZABLE，撞上时另一方得到 STOCK_DEVICE_TAKEN 或序列化冲突，整张单不保存。
--
-- 依赖 007（farm.reject_history_mutation）、016（admin_rpc.role_settings_actor）、070（admin_rpc.insurer_command_key）、110（billing.features，加一行 STOCK_DOCUMENT）。
-- 只新增，不改现有表和函数。可重复执行。
-- 回退：sql/baseline/next/rollback/151_device_stock_down.sql（已有进货单、出库单或配件盘点时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  IF to_regprocedure('admin_rpc.role_settings_actor()') IS NULL
     OR to_regprocedure('admin_rpc.insurer_command_key(text, jsonb)') IS NULL
     OR to_regprocedure('farm.reject_history_mutation()') IS NULL THEN
    RAISE EXCEPTION '151 被拒绝：007、016、070 要先执行' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 识别角色（写法照 121）──────────────────────────────────────────────────────────
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_stock_recognition') THEN
    CREATE ROLE huahai_stock_recognition NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_stock_recognition' AND
      (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit)) THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_RECOGNITION_ROLE_UNSAFE';
  END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS stock;
ALTER SCHEMA stock OWNER TO huahai_owner;
REVOKE ALL ON SCHEMA stock FROM PUBLIC;
GRANT USAGE ON SCHEMA stock TO huahai_admin_rpc_owner, huahai_stock_recognition;

-- 比对用的写法：全半角统一、去空格、不分大小写
CREATE OR REPLACE FUNCTION stock._norm(p_text text) RETURNS text
    LANGUAGE sql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$ SELECT lower(regexp_replace(normalize(p_text, NFKC), '\s', '', 'g')) $$;

-- ── 表 ───────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS stock.counters (
    key text PRIMARY KEY,
    last_no integer NOT NULL
);

CREATE TABLE IF NOT EXISTS stock.models (
    model_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL CHECK (kind IN ('BOX', 'PROBE', 'CAMERA', 'PART')),
    name text NOT NULL,
    manufacturer text NOT NULL,
    unit text NOT NULL,
    status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'DISABLED')),
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS models_name_key ON stock.models (stock._norm(name), stock._norm(manufacturer));

CREATE TABLE IF NOT EXISTS stock.model_aliases (
    alias_key text PRIMARY KEY,                       -- stock._norm(text)
    text text NOT NULL,
    model_id uuid REFERENCES stock.models(model_id),
    bundle jsonb,                                     -- [{"model_id","quantity"}]
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT model_aliases_target_check CHECK (num_nonnulls(model_id, bundle) = 1)
);

CREATE TABLE IF NOT EXISTS stock.documents (
    document_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    purpose text NOT NULL CHECK (purpose IN ('RECEIPT', 'SHIPMENT')),
    state text NOT NULL DEFAULT 'DRAFT'
      CHECK (state IN ('DRAFT', 'QUEUED', 'RUNNING', 'READY', 'FAILED', 'USED', 'DISCARDED')),
    recognized jsonb,                                 -- 识别结果原样保留
    error_code text,
    queued_at timestamptz,
    attempt_no integer NOT NULL DEFAULT 0,            -- 被领取识别过几次，区分每次的计费
    lease_token uuid,
    lease_until timestamptz,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT documents_lease_check CHECK ((state = 'RUNNING') = (lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS documents_open_idx ON stock.documents (created_at DESC)
    WHERE state NOT IN ('USED', 'DISCARDED');
CREATE INDEX IF NOT EXISTS documents_queue_idx ON stock.documents (queued_at) WHERE state IN ('QUEUED', 'RUNNING');

CREATE TABLE IF NOT EXISTS stock.document_files (
    document_id uuid NOT NULL REFERENCES stock.documents(document_id),
    file_no integer NOT NULL CHECK (file_no BETWEEN 1 AND 10),
    content_type text NOT NULL CHECK (content_type IN ('image/jpeg', 'image/png', 'application/pdf')),
    content bytea NOT NULL,
    byte_size integer NOT NULL CHECK (byte_size BETWEEN 1 AND 8388608),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (document_id, file_no)
);
CREATE INDEX IF NOT EXISTS document_files_sha256_idx ON stock.document_files (sha256);

CREATE TABLE IF NOT EXISTS stock.receipts (
    receipt_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_no text NOT NULL UNIQUE,                  -- JH-进货日期-序号
    seq integer GENERATED ALWAYS AS (split_part(receipt_no, '-', 3)::integer) STORED,
    received_on date NOT NULL,
    supplier text,
    contract_no text,
    total_amount numeric(12,2) CHECK (total_amount >= 0),
    note text,
    document_id uuid REFERENCES stock.documents(document_id),
    status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'VOID')),
    void_reason text,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS receipts_order_idx ON stock.receipts (received_on DESC, seq DESC);
CREATE INDEX IF NOT EXISTS receipts_document_idx ON stock.receipts (document_id);

CREATE TABLE IF NOT EXISTS stock.receipt_lines (
    line_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_id uuid NOT NULL REFERENCES stock.receipts(receipt_id),
    line_no integer NOT NULL,
    model_id uuid NOT NULL REFERENCES stock.models(model_id),
    quantity numeric(12,2) NOT NULL CHECK (quantity > 0),
    unit_price numeric(12,2) CHECK (unit_price >= 0), -- 空 = 没填，0 = 真的 0 元
    UNIQUE (receipt_id, line_no)
);
CREATE INDEX IF NOT EXISTS receipt_lines_model_idx ON stock.receipt_lines (model_id);

CREATE TABLE IF NOT EXISTS stock.customers (
    customer_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    phone text,
    organization_id uuid REFERENCES iot.organizations(organization_id),
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS stock.shipments (
    shipment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    shipment_no text NOT NULL UNIQUE,                 -- CK-出库日期-序号
    seq integer GENERATED ALWAYS AS (split_part(shipment_no, '-', 3)::integer) STORED,
    shipped_on date NOT NULL,
    organization_id uuid REFERENCES iot.organizations(organization_id),
    customer_id uuid REFERENCES stock.customers(customer_id),
    method text NOT NULL CHECK (method IN ('RETAIL', 'CONTRACT', 'REPLACE')),
    contract_no text,
    total_amount numeric(12,2) CHECK (total_amount >= 0),
    note text,
    document_id uuid REFERENCES stock.documents(document_id),
    status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'VOID')),
    void_reason text,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT shipments_recipient_check CHECK (num_nonnulls(organization_id, customer_id) = 1),
    CONSTRAINT shipments_contract_check CHECK (method <> 'CONTRACT' OR contract_no IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS shipments_order_idx ON stock.shipments (shipped_on DESC, seq DESC);
CREATE INDEX IF NOT EXISTS shipments_document_idx ON stock.shipments (document_id);
CREATE INDEX IF NOT EXISTS shipments_customer_idx ON stock.shipments (customer_id);

CREATE TABLE IF NOT EXISTS stock.devices (
    device_code text PRIMARY KEY CHECK (device_code ~ '^[BTC][0-9]{4}-[0-9]{4,}$'),
    -- 编号超过 9999 后变五位，按文本排会乱，所以拆成两列排
    series text COLLATE "C" GENERATED ALWAYS AS (split_part(device_code, '-', 1)) STORED,
    seq integer GENERATED ALWAYS AS (split_part(device_code, '-', 2)::integer) STORED,
    model_id uuid NOT NULL REFERENCES stock.models(model_id),
    receipt_line_id uuid NOT NULL REFERENCES stock.receipt_lines(line_id),
    factory_serial text,
    state text NOT NULL DEFAULT 'IN_STOCK' CHECK (state IN ('IN_STOCK', 'SHIPPED', 'DAMAGED', 'SCRAPPED', 'VOID')),
    state_reason text,
    replaced_by uuid REFERENCES stock.shipments(shipment_id), -- 被哪张换新单换下的
    version bigint NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS devices_order_key ON stock.devices (series, seq);
CREATE INDEX IF NOT EXISTS devices_model_idx ON stock.devices (model_id, state, series, seq);
CREATE INDEX IF NOT EXISTS devices_receipt_line_idx ON stock.devices (receipt_line_id);
CREATE INDEX IF NOT EXISTS devices_replaced_idx ON stock.devices (replaced_by) WHERE replaced_by IS NOT NULL;

CREATE TABLE IF NOT EXISTS stock.shipment_lines (
    line_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    shipment_id uuid NOT NULL REFERENCES stock.shipments(shipment_id),
    line_no integer NOT NULL,
    model_id uuid NOT NULL REFERENCES stock.models(model_id),
    device_code text REFERENCES stock.devices(device_code), -- 空 = 配件
    quantity numeric(12,2) NOT NULL CHECK (quantity > 0),
    unit_price numeric(12,2) CHECK (unit_price >= 0),
    replaces_code text REFERENCES stock.devices(device_code),
    voided boolean NOT NULL DEFAULT false,            -- 跟着出库单作废，给下面的唯一索引用
    UNIQUE (shipment_id, line_no),
    CONSTRAINT shipment_lines_device_check CHECK (device_code IS NULL OR quantity = 1)
);
-- 同一台设备在有效出库单里只能有一行
CREATE UNIQUE INDEX IF NOT EXISTS shipment_lines_device_uq ON stock.shipment_lines (device_code) WHERE NOT voided;
CREATE INDEX IF NOT EXISTS shipment_lines_part_idx ON stock.shipment_lines (model_id)
    WHERE device_code IS NULL AND NOT voided;

CREATE TABLE IF NOT EXISTS stock.part_adjustments (
    adjustment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_id uuid NOT NULL REFERENCES stock.models(model_id),
    delta numeric(12,2) NOT NULL CHECK (delta <> 0),
    reason text NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS part_adjustments_model_idx ON stock.part_adjustments (model_id);

CREATE TABLE IF NOT EXISTS stock.change_log (
    log_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id uuid NOT NULL,
    object_type text NOT NULL,
    object_id text NOT NULL,
    action text NOT NULL,
    reason text,
    before jsonb,
    after jsonb
);
CREATE INDEX IF NOT EXISTS change_log_object_idx ON stock.change_log (object_type, object_id, log_id DESC);

-- ── 视图 ─────────────────────────────────────────────────────────────────────────
CREATE OR REPLACE VIEW stock.organization_names AS
  SELECT organization_id, name, status FROM iot.organizations;

-- 零售客户关联公司后，算那家公司的
CREATE OR REPLACE VIEW stock.shipment_holders AS
  SELECT s.shipment_id, o.organization_id, s.customer_id, coalesce(o.name, c.name) AS name, c.name AS customer_name
  FROM stock.shipments s
  LEFT JOIN stock.customers c ON c.customer_id = s.customer_id
  LEFT JOIN iot.organizations o ON o.organization_id = coalesce(s.organization_id, c.organization_id);

CREATE OR REPLACE VIEW stock.device_rows AS
  SELECT d.device_code, d.series, d.seq, d.model_id, m.name AS model_name, m.kind, d.factory_serial, d.state,
         d.state_reason, d.version, d.receipt_line_id, l.shipment_id, l.unit_price AS shipped_price,
         h.organization_id, h.customer_id, h.name AS holder_name, h.customer_name
  FROM stock.devices d
  JOIN stock.models m ON m.model_id = d.model_id
  LEFT JOIN stock.shipment_lines l ON l.device_code = d.device_code AND NOT l.voided
  LEFT JOIN stock.shipment_holders h ON h.shipment_id = l.shipment_id;

-- ── 属主、只追加、授权 ─────────────────────────────────────────────────────────────
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['counters', 'models', 'model_aliases', 'documents', 'document_files', 'receipts',
      'receipt_lines', 'customers', 'shipments', 'devices', 'shipment_lines', 'part_adjustments', 'change_log',
      'organization_names', 'shipment_holders', 'device_rows'] LOOP
    EXECUTE format('ALTER TABLE stock.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE stock.%I FROM PUBLIC', t);
    EXECUTE format('GRANT SELECT ON TABLE stock.%I TO huahai_admin_rpc_owner', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['counters', 'models', 'model_aliases', 'documents', 'document_files', 'receipts',
      'receipt_lines', 'customers', 'shipments', 'devices', 'shipment_lines'] LOOP
    EXECUTE format('GRANT INSERT, UPDATE ON TABLE stock.%I TO huahai_admin_rpc_owner', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['part_adjustments', 'change_log'] LOOP
    EXECUTE format('GRANT INSERT ON TABLE stock.%I TO huahai_admin_rpc_owner', t);
    EXECUTE format('DROP TRIGGER IF EXISTS immutable_history ON stock.%I', t);
    EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON stock.%I '
                   'FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()', t);
  END LOOP;
END $$;

-- ── 内部：读输入（格式不对一律 VALIDATION_FAILED）──────────────────────────────────────
CREATE OR REPLACE FUNCTION stock._keys(p_value jsonb, p_allowed text[]) RETURNS void
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF jsonb_typeof(p_value) IS DISTINCT FROM 'object' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  IF EXISTS (SELECT 1 FROM jsonb_object_keys(p_value) k WHERE k <> ALL (p_allowed)) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION stock._array(p_value jsonb, p_min integer, p_max integer) RETURNS void
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF jsonb_typeof(p_value) IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  IF jsonb_array_length(p_value) NOT BETWEEN p_min AND p_max THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
END
$$;

-- 去掉首尾空格；空串当没填
CREATE OR REPLACE FUNCTION stock._text(p_value jsonb, p_max integer, p_required boolean DEFAULT false) RETURNS text
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result text := nullif(btrim(p_value #>> '{}'), '');
BEGIN
  IF jsonb_typeof(p_value) NOT IN ('string', 'null') OR char_length(result) > p_max
     OR (p_required AND result IS NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION stock._uuid(p_value jsonb) RETURNS uuid
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result text := stock._text(p_value, 36);
BEGIN
  IF result !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  RETURN result::uuid;
END
$$;

CREATE OR REPLACE FUNCTION stock._date(p_value jsonb) RETURNS date
    LANGUAGE plpgsql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result text := stock._text(p_value, 10, true);
BEGIN
  IF result !~ '^20[0-9]{2}-[0-9]{2}-[0-9]{2}$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  RETURN result::date;
EXCEPTION WHEN data_exception THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
END
$$;

-- 金额：最多两位小数的字符串，空 = 没填
CREATE OR REPLACE FUNCTION stock._money(p_value jsonb) RETURNS numeric
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result text := stock._text(p_value, 13);
BEGIN
  IF result !~ '^[0-9]{1,10}(\.[0-9]{1,2})?$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  RETURN result::numeric;
END
$$;

-- 数量：大于 0；设备是整数，一行最多 500 台
CREATE OR REPLACE FUNCTION stock._quantity(p_value jsonb, p_kind text) RETURNS numeric
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result text := stock._text(p_value, 11, true);
  amount numeric;
BEGIN
  IF result !~ '^[0-9]{1,8}(\.[0-9]{1,2})?$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  amount := result::numeric;
  IF amount <= 0 OR (p_kind <> 'PART' AND (amount <> trunc(amount) OR amount > 500)) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  RETURN amount;
END
$$;

CREATE OR REPLACE FUNCTION stock._limit(p_take integer) RETURNS integer
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF p_take NOT BETWEEN 1 AND 500 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  RETURN coalesce(p_take, 50);
END
$$;

-- ── 内部：发号、改动记录、审计、幂等 ───────────────────────────────────────────────────
-- 一次取 p_count 个号，返回第一个
CREATE OR REPLACE FUNCTION stock._take_no(p_key text, p_count integer) RETURNS integer
    LANGUAGE sql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  INSERT INTO stock.counters AS c (key, last_no) VALUES (p_key, p_count)
  ON CONFLICT (key) DO UPDATE SET last_no = c.last_no + p_count
  RETURNING c.last_no - p_count + 1
$$;

CREATE OR REPLACE FUNCTION stock._pad(p_no integer, p_width integer) RETURNS text
    LANGUAGE sql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$ SELECT lpad(p_no::text, greatest(p_width, length(p_no::text)), '0') $$;

-- 写进改动记录的内容：电话只留后四位；整单不重复记逐台编号（每台设备另有自己的一行）
CREATE OR REPLACE FUNCTION stock._log_value(p_value jsonb) RETURNS jsonb
    LANGUAGE sql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT p_value - ARRAY['can_void', 'void_blockers']
    || CASE WHEN p_value ->> 'phone' IS NOT NULL
         THEN jsonb_build_object('phone', '****' || right(p_value ->> 'phone', 4)) ELSE '{}' END
    || CASE WHEN p_value ? 'lines'
         THEN jsonb_build_object('lines', (SELECT jsonb_agg(l - ARRAY['device_codes', 'serials']) FROM jsonb_array_elements(p_value -> 'lines') l))
         ELSE '{}' END
$$;

CREATE OR REPLACE FUNCTION stock._log(p_actor uuid, p_type text, p_id text, p_action text, p_reason text,
                                      p_before jsonb, p_after jsonb) RETURNS void
    LANGUAGE sql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  INSERT INTO stock.change_log(actor_id, object_type, object_id, action, reason, before, after)
  VALUES (p_actor, p_type, p_id, p_action, p_reason, stock._log_value(p_before), stock._log_value(p_after))
$$;

CREATE OR REPLACE FUNCTION stock._audit(p_actor uuid, p_route text, p_key_hash character, command_value jsonb,
    p_type text, p_id text, p_before jsonb, p_after jsonb) RETURNS void
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  event jsonb := CASE WHEN jsonb_typeof(command_value -> 'audit_event') = 'object'
    THEN command_value -> 'audit_event' ELSE '{}'::jsonb END;
BEGIN
  event := event || jsonb_build_object(
    'trace_id', coalesce(nullif(event ->> 'trace_id', ''), nullif(command_value ->> 'command_id', ''), gen_random_uuid()::text),
    'occurred_at', coalesce(nullif(event ->> 'occurred_at', ''), now()::text));
  PERFORM admin_rpc.write_success_audit(p_actor,
    jsonb_build_object('route_key', p_route, 'idempotency_key_hash', p_key_hash, 'audit_event', event),
    'stock_' || lower(p_type), p_id, p_before, p_after);
END
$$;

-- 判平台超管，领操作编号；cached 不为空就是重放，直接返回它
CREATE OR REPLACE FUNCTION stock._begin(p_route text, p_request jsonb, command_value jsonb,
                                        OUT actor uuid, OUT key_hash character(64), OUT cached jsonb)
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  actor := admin_rpc.role_settings_actor();
  key_hash := admin_rpc.insurer_command_key(p_route, command_value);
  cached := admin_rpc.begin_idempotent_write(actor, p_route, key_hash,
    encode(sha256(convert_to(p_request::text, 'UTF8')), 'hex'));
END
$$;

-- 写改动记录和审计，记下幂等结果；改后内容就是返回值
CREATE OR REPLACE FUNCTION stock._finish(p_actor uuid, p_route text, p_key_hash character, command_value jsonb,
    p_type text, p_id text, p_action text, p_reason text, p_before jsonb, p_result jsonb) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM stock._log(p_actor, p_type, p_id, p_action, p_reason, p_before, p_result);
  PERFORM stock._audit(p_actor, p_route, p_key_hash, command_value, p_type, p_id, p_before, p_result);
  PERFORM admin_rpc.finish_idempotent_write(p_actor, p_route, p_key_hash, p_result);
  RETURN p_result;
END
$$;

-- ── 内部：返回形状 ─────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION stock._money_text(p_value numeric) RETURNS text
    LANGUAGE sql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$ SELECT round(p_value, 2)::text $$;

CREATE OR REPLACE FUNCTION stock._actor_name(p_actor uuid) RETURNS text
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$ SELECT u.display_name::text FROM iam.admin_users u WHERE u.user_id = p_actor $$;

CREATE OR REPLACE FUNCTION stock._part_shipped(p_model uuid) RETURNS numeric
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT coalesce(sum(l.quantity), 0) FROM stock.shipment_lines l
  WHERE l.model_id = p_model AND l.device_code IS NULL AND NOT l.voided
$$;

-- 配件在库 = 有效进货 − 有效出库 ± 盘点
CREATE OR REPLACE FUNCTION stock._part_stock(p_model uuid) RETURNS numeric
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT coalesce((SELECT sum(l.quantity) FROM stock.receipt_lines l JOIN stock.receipts r ON r.receipt_id = l.receipt_id
                   WHERE l.model_id = p_model AND r.status = 'ACTIVE'), 0)
    - stock._part_shipped(p_model)
    + coalesce((SELECT sum(a.delta) FROM stock.part_adjustments a WHERE a.model_id = p_model), 0)
$$;

CREATE OR REPLACE FUNCTION stock._model(p_model uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT jsonb_build_object('model_id', m.model_id, 'kind', m.kind, 'name', m.name, 'manufacturer', m.manufacturer,
    'unit', m.unit, 'status', m.status, 'version', m.version,
    'in_stock', trim_scale(CASE WHEN m.kind = 'PART' THEN stock._part_stock(m.model_id) ELSE n.in_stock END)::text,
    'shipped', trim_scale(CASE WHEN m.kind = 'PART' THEN stock._part_shipped(m.model_id) ELSE n.shipped END)::text,
    'damaged', n.damaged)
  FROM stock.models m,
    LATERAL (SELECT count(*) FILTER (WHERE d.state = 'IN_STOCK')::numeric AS in_stock,
                    count(*) FILTER (WHERE d.state = 'SHIPPED')::numeric AS shipped,
                    count(*) FILTER (WHERE d.state = 'DAMAGED') AS damaged
             FROM stock.devices d WHERE d.model_id = m.model_id) n
  WHERE m.model_id = p_model
$$;

CREATE OR REPLACE FUNCTION stock._holder(p_organization uuid, p_customer uuid, p_name text) RETURNS jsonb
    LANGUAGE sql IMMUTABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT CASE WHEN p_name IS NOT NULL THEN
    jsonb_build_object('organization_id', p_organization, 'customer_id', p_customer, 'name', p_name) END
$$;

CREATE OR REPLACE FUNCTION stock._device(d stock.device_rows) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT jsonb_build_object('device_code', d.device_code, 'model_id', d.model_id, 'model_name', d.model_name,
    'kind', d.kind, 'factory_serial', d.factory_serial, 'state', d.state, 'state_reason', d.state_reason,
    'holder', stock._holder(d.organization_id, d.customer_id, d.holder_name), 'version', d.version)
$$;

CREATE OR REPLACE FUNCTION stock._device_detail(p_code text) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT stock._device(d) || jsonb_build_object(
    'receipt', (SELECT jsonb_build_object('receipt_id', r.receipt_id, 'receipt_no', r.receipt_no,
        'received_on', r.received_on, 'supplier', r.supplier, 'unit_price', stock._money_text(l.unit_price))
      FROM stock.receipt_lines l JOIN stock.receipts r ON r.receipt_id = l.receipt_id
      WHERE l.line_id = d.receipt_line_id),
    'shipment', (SELECT jsonb_build_object('shipment_id', s.shipment_id, 'shipment_no', s.shipment_no,
        'shipped_on', s.shipped_on, 'method', s.method, 'unit_price', stock._money_text(d.shipped_price))
      FROM stock.shipments s WHERE s.shipment_id = d.shipment_id),
    'history', coalesce((SELECT jsonb_agg(jsonb_build_object('at', h.at, 'actor_name', stock._actor_name(h.actor_id),
        'action', h.action, 'reason', h.reason, 'before', h.before, 'after', h.after) ORDER BY h.log_id DESC)
      FROM stock.change_log h WHERE h.object_type = 'DEVICE' AND h.object_id = d.device_code), '[]'))
  FROM stock.device_rows d WHERE d.device_code = p_code
$$;

-- 进货单、出库单共用：按型号合并的数量，已填单价的合计
CREATE OR REPLACE FUNCTION stock._line_totals(p_receipt uuid, p_shipment uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  WITH l AS (
    SELECT line_no, model_id, quantity, unit_price FROM stock.receipt_lines WHERE receipt_id = p_receipt
    UNION ALL
    SELECT line_no, model_id, quantity, unit_price FROM stock.shipment_lines WHERE shipment_id = p_shipment
  )
  SELECT jsonb_build_object(
    'summary', (SELECT jsonb_agg(jsonb_build_object('model_name', m.name, 'quantity', trim_scale(g.quantity)::text)
                                 ORDER BY g.first_no)
                FROM (SELECT model_id, sum(quantity) AS quantity, min(line_no) AS first_no FROM l GROUP BY model_id) g
                JOIN stock.models m ON m.model_id = g.model_id),
    'lines_total', (SELECT stock._money_text(sum(quantity * unit_price)) FROM l),
    'total_complete', (SELECT bool_and(unit_price IS NOT NULL) FROM l))
$$;

CREATE OR REPLACE FUNCTION stock._receipt_row(p_receipt uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT jsonb_build_object('receipt_id', r.receipt_id, 'receipt_no', r.receipt_no, 'received_on', r.received_on,
    'supplier', r.supplier, 'contract_no', r.contract_no, 'status', r.status, 'version', r.version,
    'total_amount', stock._money_text(r.total_amount)) || stock._line_totals(r.receipt_id, NULL)
  FROM stock.receipts r WHERE r.receipt_id = p_receipt
$$;

CREATE OR REPLACE FUNCTION stock._receipt(p_receipt uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT stock._receipt_row(r.receipt_id) || jsonb_build_object(
    'note', r.note, 'document_id', r.document_id,
    'void_reason', r.void_reason,
    'can_void', r.status = 'ACTIVE' AND b.names = '[]', 'void_blockers', b.names,
    'lines', (SELECT jsonb_agg(jsonb_build_object('line_id', l.line_id, 'model_id', l.model_id, 'model_name', m.name,
        'kind', m.kind, 'quantity', trim_scale(l.quantity)::text, 'unit_price', stock._money_text(l.unit_price),
        'device_codes', coalesce((SELECT jsonb_agg(d.device_code ORDER BY d.series, d.seq)
                                  FROM stock.devices d WHERE d.receipt_line_id = l.line_id), '[]'),
        'serials', coalesce((SELECT jsonb_agg(d.factory_serial ORDER BY d.series, d.seq)
                             FROM stock.devices d
                             WHERE d.receipt_line_id = l.line_id AND d.factory_serial IS NOT NULL), '[]')) ORDER BY l.line_no)
      FROM stock.receipt_lines l JOIN stock.models m ON m.model_id = l.model_id WHERE l.receipt_id = r.receipt_id))
  FROM stock.receipts r CROSS JOIN LATERAL (
    -- 已经不在库的设备，和剩下的不够退的配件；作废过的单不用列
    SELECT coalesce(jsonb_agg(x.name ORDER BY x.part, x.series, x.seq, x.name), '[]') AS names FROM (
      SELECT d.device_code AS name, false AS part, d.series, d.seq
      FROM stock.devices d JOIN stock.receipt_lines l ON l.line_id = d.receipt_line_id
      WHERE l.receipt_id = r.receipt_id AND d.state <> 'IN_STOCK'
      UNION ALL
      SELECT m.name, true, NULL, NULL
      FROM stock.receipt_lines l JOIN stock.models m ON m.model_id = l.model_id
      WHERE l.receipt_id = r.receipt_id AND m.kind = 'PART'
      GROUP BY m.model_id, m.name HAVING stock._part_stock(m.model_id) < sum(l.quantity)) x
    WHERE r.status = 'ACTIVE') b
  WHERE r.receipt_id = p_receipt
$$;

CREATE OR REPLACE FUNCTION stock._shipment_row(p_shipment uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT jsonb_build_object('shipment_id', s.shipment_id, 'shipment_no', s.shipment_no, 'shipped_on', s.shipped_on,
    'holder', stock._holder(h.organization_id, h.customer_id, h.name), 'method', s.method,
    'contract_no', s.contract_no, 'status', s.status, 'version', s.version,
    'total_amount', stock._money_text(s.total_amount)) || stock._line_totals(NULL, s.shipment_id)
  FROM stock.shipments s JOIN stock.shipment_holders h ON h.shipment_id = s.shipment_id
  WHERE s.shipment_id = p_shipment
$$;

CREATE OR REPLACE FUNCTION stock._shipment(p_shipment uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT stock._shipment_row(s.shipment_id) || jsonb_build_object(
    'note', s.note, 'document_id', s.document_id,
    'void_reason', s.void_reason,
    'can_void', s.status = 'ACTIVE' AND b.names = '[]', 'void_blockers', b.names,
    'lines', (SELECT jsonb_agg(jsonb_build_object('line_id', l.line_id, 'model_id', l.model_id, 'model_name', m.name,
        'kind', m.kind, 'device_code', l.device_code, 'quantity', trim_scale(l.quantity)::text,
        'unit_price', stock._money_text(l.unit_price), 'replaces_code', l.replaces_code) ORDER BY l.line_no)
      FROM stock.shipment_lines l JOIN stock.models m ON m.model_id = l.model_id WHERE l.shipment_id = s.shipment_id))
  FROM stock.shipments s CROSS JOIN LATERAL (
    -- 已经报废的设备
    SELECT coalesce(jsonb_agg(d.device_code ORDER BY d.series, d.seq), '[]') AS names
    FROM stock.shipment_lines l JOIN stock.devices d ON d.device_code = l.device_code
    WHERE l.shipment_id = s.shipment_id AND d.state = 'SCRAPPED' AND s.status = 'ACTIVE') b
  WHERE s.shipment_id = p_shipment
$$;

CREATE OR REPLACE FUNCTION stock._customer(p_customer uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT jsonb_build_object('customer_id', c.customer_id, 'name', c.name, 'phone', c.phone,
    'organization_id', c.organization_id,
    'organization_name', (SELECT o.name FROM stock.organization_names o WHERE o.organization_id = c.organization_id),
    'device_count', (SELECT count(*) FROM stock.shipments s
                     JOIN stock.shipment_lines l ON l.shipment_id = s.shipment_id AND NOT l.voided
                     JOIN stock.devices d ON d.device_code = l.device_code AND d.state = 'SHIPPED'
                     WHERE s.customer_id = c.customer_id),
    'version', c.version)
  FROM stock.customers c WHERE c.customer_id = p_customer
$$;

CREATE OR REPLACE FUNCTION stock._document(p_document uuid) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT jsonb_build_object('document_id', d.document_id, 'purpose', d.purpose, 'state', d.state,
    'error_code', d.error_code, 'version', d.version, 'created_at', d.created_at,
    'created_by_name', stock._actor_name(d.created_by),
    'files', coalesce((SELECT jsonb_agg(jsonb_build_object('file_no', f.file_no, 'content_type', f.content_type,
                                                           'byte_size', f.byte_size) ORDER BY f.file_no)
                       FROM stock.document_files f WHERE f.document_id = d.document_id), '[]'))
  FROM stock.documents d WHERE d.document_id = p_document
$$;

-- ── 内部：业务小件 ─────────────────────────────────────────────────────────────────
-- 随单保存的写法：同样的写法覆盖旧的
CREATE OR REPLACE FUNCTION stock._save_aliases(p_actor uuid, p_aliases jsonb) RETURNS void
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  item jsonb;
  part jsonb;
  v_text text;
  v_model uuid;
  v_kind text;
  v_bundle jsonb;
BEGIN
  IF coalesce(p_aliases, 'null') = 'null' THEN RETURN; END IF;
  PERFORM stock._array(p_aliases, 0, 100);
  FOR item IN SELECT value FROM jsonb_array_elements(p_aliases) LOOP
    PERFORM stock._keys(item, ARRAY['text', 'model_id', 'bundle']);
    v_text := stock._text(item -> 'text', 128, true);
    v_model := stock._uuid(item -> 'model_id');
    v_bundle := NULL;
    IF (v_model IS NULL) = (coalesce(item -> 'bundle', 'null') = 'null') THEN
      RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
    END IF;
    IF v_model IS NULL THEN
      PERFORM stock._array(item -> 'bundle', 1, 20);
      v_bundle := '[]';
      FOR part IN SELECT value FROM jsonb_array_elements(item -> 'bundle') LOOP
        PERFORM stock._keys(part, ARRAY['model_id', 'quantity']);
        SELECT m.kind INTO v_kind FROM stock.models m WHERE m.model_id = stock._uuid(part -> 'model_id');
        IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
        v_bundle := v_bundle || jsonb_build_object('model_id', stock._uuid(part -> 'model_id'),
          'quantity', trim_scale(stock._quantity(part -> 'quantity', v_kind))::text);
      END LOOP;
    ELSIF NOT EXISTS (SELECT 1 FROM stock.models m WHERE m.model_id = v_model) THEN
      RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
    END IF;
    INSERT INTO stock.model_aliases(alias_key, text, model_id, bundle, updated_by)
    VALUES (stock._norm(v_text), v_text, v_model, v_bundle, p_actor)
    ON CONFLICT (alias_key) DO UPDATE SET text = excluded.text, model_id = excluded.model_id,
      bundle = excluded.bundle, updated_by = excluded.updated_by, updated_at = now();
  END LOOP;
END
$$;

-- 开单用到单据：第一次用就改成 USED；识别没完、补传时没送识别的也能用，迟到的识别结果会被丢弃
CREATE OR REPLACE FUNCTION stock._use_document(p_document uuid, p_purpose text) RETURNS void
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  item record;
BEGIN
  IF p_document IS NULL THEN RETURN; END IF;
  SELECT d.purpose, d.state INTO item FROM stock.documents d WHERE d.document_id = p_document FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.purpose <> p_purpose THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  IF item.state = 'DISCARDED' OR NOT EXISTS (SELECT 1 FROM stock.document_files f WHERE f.document_id = p_document) THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_DOCUMENT_STATE';
  END IF;
  UPDATE stock.documents d SET state = 'USED', lease_token = NULL, lease_until = NULL, version = d.version + 1
  WHERE d.document_id = p_document AND d.state <> 'USED';
END
$$;

CREATE OR REPLACE FUNCTION stock._require_company(p_organization uuid) RETURNS void
    LANGUAGE plpgsql STABLE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM stock.organization_names o
                 WHERE o.organization_id = p_organization AND o.status = 'ACTIVE') THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION stock._add_customer(p_actor uuid, p_body jsonb) RETURNS uuid
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result uuid;
BEGIN
  PERFORM stock._keys(p_body, ARRAY['name', 'phone']);
  INSERT INTO stock.customers(name, phone, created_by, updated_by)
  VALUES (stock._text(p_body -> 'name', 128, true), stock._text(p_body -> 'phone', 32), p_actor, p_actor)
  RETURNING customer_id INTO result;
  RETURN result;
END
$$;

-- 改明细单价：[{line_id, unit_price}]，只能是这张单的明细
CREATE OR REPLACE FUNCTION stock._update_prices(p_receipt uuid, p_shipment uuid, p_lines jsonb) RETURNS void
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  item jsonb;
BEGIN
  PERFORM stock._array(p_lines, 1, 500);
  FOR item IN SELECT value FROM jsonb_array_elements(p_lines) LOOP
    PERFORM stock._keys(item, ARRAY['line_id', 'unit_price']);
    IF NOT item ? 'unit_price' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
    IF p_receipt IS NOT NULL THEN
      UPDATE stock.receipt_lines l SET unit_price = stock._money(item -> 'unit_price')
      WHERE l.receipt_id = p_receipt AND l.line_id = stock._uuid(item -> 'line_id');
    ELSE
      UPDATE stock.shipment_lines l SET unit_price = stock._money(item -> 'unit_price')
      WHERE l.shipment_id = p_shipment AND l.line_id = stock._uuid(item -> 'line_id');
    END IF;
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  END LOOP;
END
$$;

-- ── 型号 ─────────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.stock_models() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object(
    'items', coalesce((SELECT jsonb_agg(stock._model(m.model_id)
        ORDER BY array_position(ARRAY['BOX', 'PROBE', 'CAMERA', 'PART'], m.kind), m.name, m.manufacturer, m.model_id)
      FROM stock.models m), '[]'),
    'aliases', coalesce((SELECT jsonb_agg(jsonb_build_object('text', a.text)
        || CASE WHEN a.bundle IS NULL THEN jsonb_build_object('model_id', a.model_id)
                ELSE jsonb_build_object('bundle', a.bundle) END ORDER BY a.alias_key)
      FROM stock.model_aliases a), '[]'));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_model_create(p_body jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  v_id uuid;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.model.create', jsonb_build_object('body', p_body), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  PERFORM stock._keys(p_body, ARRAY['kind', 'name', 'manufacturer', 'unit']);
  IF stock._text(p_body -> 'kind', 10, true) NOT IN ('BOX', 'PROBE', 'CAMERA', 'PART') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  BEGIN
    INSERT INTO stock.models(kind, name, manufacturer, unit, created_by, updated_by)
    VALUES (stock._text(p_body -> 'kind', 10), stock._text(p_body -> 'name', 128, true),
            coalesce(stock._text(p_body -> 'manufacturer', 128), ''), stock._text(p_body -> 'unit', 16, true),
            op.actor, op.actor)
    RETURNING model_id INTO v_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_MODEL_TAKEN';
  END;
  RETURN stock._finish(op.actor, 'stock.model.create', op.key_hash, command_value, 'MODEL', v_id::text,
    'CREATE', NULL, NULL, stock._model(v_id));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_model_update(
    p_model uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.models%ROWTYPE;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.model.update',
    jsonb_build_object('id', p_model, 'patch', p_patch, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  PERFORM stock._keys(p_patch, ARRAY['name', 'manufacturer', 'status']);
  IF p_patch = '{}' OR (p_patch ? 'status' AND stock._text(p_patch -> 'status', 10, true) NOT IN ('ACTIVE', 'DISABLED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT * INTO item FROM stock.models m WHERE m.model_id = p_model FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  before_value := stock._model(p_model);
  BEGIN
    UPDATE stock.models m
    SET name = CASE WHEN p_patch ? 'name' THEN stock._text(p_patch -> 'name', 128, true) ELSE m.name END,
        manufacturer = CASE WHEN p_patch ? 'manufacturer'
          THEN coalesce(stock._text(p_patch -> 'manufacturer', 128), '') ELSE m.manufacturer END,
        status = CASE WHEN p_patch ? 'status' THEN stock._text(p_patch -> 'status', 10) ELSE m.status END,
        version = m.version + 1, updated_by = op.actor, updated_at = now()
    WHERE m.model_id = p_model;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_MODEL_TAKEN';
  END;
  RETURN stock._finish(op.actor, 'stock.model.update', op.key_hash, command_value, 'MODEL', p_model::text,
    'UPDATE', NULL, before_value, stock._model(p_model));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_part_adjust(
    p_model uuid, p_delta numeric, p_reason text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  v_kind text;
  v_reason text;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.part.adjust',
    jsonb_build_object('id', p_model, 'delta', p_delta::text, 'reason', p_reason), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  v_reason := stock._text(to_jsonb(p_reason), 200, true);
  IF p_delta IS NULL OR p_delta = 0 OR NOT abs(p_delta) < 100000000 OR p_delta <> round(p_delta, 2) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT m.kind INTO v_kind FROM stock.models m WHERE m.model_id = p_model FOR NO KEY UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_kind <> 'PART' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  before_value := stock._model(p_model);
  INSERT INTO stock.part_adjustments(model_id, delta, reason, created_by) VALUES (p_model, p_delta, v_reason, op.actor);
  IF stock._part_stock(p_model) < 0 THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_PART_SHORT'; END IF;
  RETURN stock._finish(op.actor, 'stock.part.adjust', op.key_hash, command_value, 'MODEL', p_model::text,
    'ADJUST', v_reason, before_value, stock._model(p_model));
END
$$;

-- ── 设备 ─────────────────────────────────────────────────────────────────────────
-- 按编号从小到大；after 是上一页最后一个编号
CREATE OR REPLACE FUNCTION admin_rpc.stock_devices(p_filter jsonb) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  v_model uuid;
  v_state text;
  v_organization uuid;
  v_q text;
  v_after text;
  v_from record;
  v_take integer;
  codes text[];
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  PERFORM stock._keys(p_filter, ARRAY['model_id', 'state', 'organization_id', 'q', 'after', 'limit']);
  v_model := stock._uuid(p_filter -> 'model_id');
  v_organization := stock._uuid(p_filter -> 'organization_id');
  v_state := stock._text(p_filter -> 'state', 10);
  v_q := lower(stock._text(p_filter -> 'q', 64));
  v_after := stock._text(p_filter -> 'after', 20);
  IF v_state NOT IN ('IN_STOCK', 'SHIPPED', 'DAMAGED', 'SCRAPPED', 'VOID')
     OR (p_filter ->> 'limit') !~ '^[0-9]{1,4}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  v_take := stock._limit((p_filter ->> 'limit')::integer);
  SELECT d.series, d.seq INTO v_from FROM stock.devices d WHERE d.device_code = v_after;
  IF NOT FOUND AND v_after IS NOT NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

  codes := ARRAY(
    SELECT d.device_code FROM stock.device_rows d
    WHERE (v_model IS NULL OR d.model_id = v_model) AND (v_state IS NULL OR d.state = v_state)
      AND (v_organization IS NULL OR d.organization_id = v_organization)
      AND (v_after IS NULL OR (d.series, d.seq) > (v_from.series, v_from.seq))
      AND (v_q IS NULL OR strpos(lower(d.device_code), v_q) > 0 OR strpos(lower(d.factory_serial), v_q) > 0
           OR strpos(lower(d.holder_name), v_q) > 0 OR strpos(lower(d.customer_name), v_q) > 0)
    ORDER BY d.series, d.seq LIMIT v_take + 1);
  RETURN jsonb_build_object(
    'items', coalesce((SELECT jsonb_agg(stock._device(d) ORDER BY d.series, d.seq)
                       FROM stock.device_rows d WHERE d.device_code = ANY (codes[1:v_take])), '[]'),
    'next', CASE WHEN cardinality(codes) > v_take THEN codes[v_take] END);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_device(p_code text) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  result := stock._device_detail(p_code);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

-- 同 _finish；先写记录再取设备详情，返回的改动记录里才有这一条
CREATE OR REPLACE FUNCTION stock._finish_device(p_actor uuid, p_route text, p_key_hash character, command_value jsonb,
    p_code text, p_action text, p_reason text, p_before jsonb, p_after jsonb) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result jsonb;
BEGIN
  PERFORM stock._log(p_actor, 'DEVICE', p_code, p_action, p_reason, p_before, p_after);
  PERFORM stock._audit(p_actor, p_route, p_key_hash, command_value, 'DEVICE', p_code, p_before, p_after);
  result := stock._device_detail(p_code);
  PERFORM admin_rpc.finish_idempotent_write(p_actor, p_route, p_key_hash, result);
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_device_update(
    p_code text, p_factory_serial text, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.devices%ROWTYPE;
  v_serial text;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.device.update',
    jsonb_build_object('code', p_code, 'factory_serial', p_factory_serial, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  v_serial := stock._text(to_jsonb(p_factory_serial), 64);
  SELECT * INTO item FROM stock.devices d WHERE d.device_code = p_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  UPDATE stock.devices d SET factory_serial = v_serial, version = d.version + 1 WHERE d.device_code = p_code;
  RETURN stock._finish_device(op.actor, 'stock.device.update', op.key_hash, command_value, p_code, 'UPDATE', NULL,
    jsonb_build_object('factory_serial', item.factory_serial), jsonb_build_object('factory_serial', v_serial));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_device_state(
    p_code text, p_action text, p_reason text, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.devices%ROWTYPE;
  v_reason text;
  v_from text;
  v_to text;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.device.state',
    jsonb_build_object('code', p_code, 'action', p_action, 'reason', p_reason, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  v_reason := stock._text(to_jsonb(p_reason), 200, true);
  SELECT a.old_state, a.new_state INTO v_from, v_to FROM (VALUES
    ('DAMAGE', 'IN_STOCK', 'DAMAGED'), ('UNDO_DAMAGE', 'DAMAGED', 'IN_STOCK'),
    ('SCRAP', 'SHIPPED', 'SCRAPPED'), ('UNDO_SCRAP', 'SCRAPPED', 'SHIPPED')) a(action, old_state, new_state)
  WHERE a.action = p_action;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT * INTO item FROM stock.devices d WHERE d.device_code = p_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.state <> v_from THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_DEVICE_TAKEN'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  UPDATE stock.devices d SET state = v_to, replaced_by = NULL, version = d.version + 1,
    state_reason = CASE WHEN p_action IN ('DAMAGE', 'SCRAP') THEN v_reason END
  WHERE d.device_code = p_code;
  RETURN stock._finish_device(op.actor, 'stock.device.state', op.key_hash, command_value, p_code, p_action, v_reason,
    jsonb_build_object('state', v_from), jsonb_build_object('state', v_to));
END
$$;

-- ── 进货 ─────────────────────────────────────────────────────────────────────────
-- 新的在前；after 是上一页最后一个单号
-- p_contract：只要这个合同编号的，写法不同的空格、全半角、大小写算一样
CREATE OR REPLACE FUNCTION admin_rpc.stock_purchases(p_after text, p_take integer, p_contract text) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  v_take integer;
  v_from record;
  v_items jsonb;
  v_last text;
  v_more boolean;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  v_take := stock._limit(p_take);
  SELECT r.received_on, r.seq INTO v_from FROM stock.receipts r WHERE r.receipt_no = p_after;
  IF NOT FOUND AND p_after IS NOT NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT jsonb_agg(stock._receipt_row(p.receipt_id) ORDER BY p.n) FILTER (WHERE p.n <= v_take),
         max(p.receipt_no) FILTER (WHERE p.n = v_take), count(*) > v_take
  INTO v_items, v_last, v_more
  FROM (SELECT r.receipt_id, r.receipt_no, row_number() OVER (ORDER BY r.received_on DESC, r.seq DESC) AS n
        FROM stock.receipts r
        WHERE (p_after IS NULL OR (r.received_on, r.seq) < (v_from.received_on, v_from.seq))
          AND (p_contract IS NULL OR stock._norm(r.contract_no) = stock._norm(p_contract))
        ORDER BY r.received_on DESC, r.seq DESC LIMIT v_take + 1) p;
  RETURN jsonb_build_object('items', coalesce(v_items, '[]'), 'next', CASE WHEN v_more THEN v_last END);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_purchase(p_receipt uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  result := stock._receipt(p_receipt);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_purchase_create(p_body jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item record;
  model stock.models%ROWTYPE;
  v_id uuid;
  v_line uuid;
  v_date date;
  v_quantity numeric;
  v_serials jsonb;
  v_series text;
  v_first integer;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.receipt.create', jsonb_build_object('body', p_body), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  PERFORM stock._keys(p_body, ARRAY['received_on', 'supplier', 'contract_no', 'total_amount', 'note', 'document_id',
                                    'lines', 'aliases']);
  PERFORM stock._array(p_body -> 'lines', 1, 50);
  v_date := stock._date(p_body -> 'received_on');
  PERFORM stock._use_document(stock._uuid(p_body -> 'document_id'), 'RECEIPT');
  INSERT INTO stock.receipts(receipt_no, received_on, supplier, contract_no, total_amount, note, document_id,
                             created_by, updated_by)
  VALUES ('JH-' || to_char(v_date, 'YYYYMMDD') || '-'
            || stock._pad(stock._take_no('JH-' || to_char(v_date, 'YYYYMMDD'), 1), 2),
          v_date, stock._text(p_body -> 'supplier', 128), stock._text(p_body -> 'contract_no', 64),
          stock._money(p_body -> 'total_amount'), stock._text(p_body -> 'note', 500),
          stock._uuid(p_body -> 'document_id'), op.actor, op.actor)
  RETURNING receipt_id INTO v_id;

  FOR item IN SELECT value, ordinality FROM jsonb_array_elements(p_body -> 'lines') WITH ORDINALITY LOOP
    PERFORM stock._keys(item.value, ARRAY['model_id', 'quantity', 'unit_price', 'serials']);
    SELECT * INTO model FROM stock.models m WHERE m.model_id = stock._uuid(item.value -> 'model_id');
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF model.status <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_MODEL_DISABLED'; END IF;
    v_quantity := stock._quantity(item.value -> 'quantity', model.kind);
    v_serials := coalesce(nullif(item.value -> 'serials', 'null'), '[]');
    PERFORM stock._array(v_serials, 0, CASE WHEN model.kind = 'PART' THEN 0 ELSE v_quantity::integer END);
    INSERT INTO stock.receipt_lines(receipt_id, line_no, model_id, quantity, unit_price)
    VALUES (v_id, item.ordinality, model.model_id, v_quantity, stock._money(item.value -> 'unit_price'))
    RETURNING line_id INTO v_line;
    IF model.kind <> 'PART' THEN
      v_series := CASE model.kind WHEN 'BOX' THEN 'B' WHEN 'PROBE' THEN 'T' ELSE 'C' END || to_char(v_date, 'YYMM');
      v_first := stock._take_no(v_series, v_quantity::integer);
      -- 序列号按顺序对到这一行的前几台
      INSERT INTO stock.devices(device_code, model_id, receipt_line_id, factory_serial)
      SELECT v_series || '-' || stock._pad(v_first + i, 4), model.model_id, v_line, stock._text(v_serials -> i, 64)
      FROM generate_series(0, v_quantity::integer - 1) i;
    END IF;
  END LOOP;
  PERFORM stock._save_aliases(op.actor, p_body -> 'aliases');

  INSERT INTO stock.change_log(actor_id, object_type, object_id, action, after)
  SELECT op.actor, 'DEVICE', d.device_code, 'RECEIVE', '{"state": "IN_STOCK"}'
  FROM stock.devices d JOIN stock.receipt_lines l ON l.line_id = d.receipt_line_id WHERE l.receipt_id = v_id;
  RETURN stock._finish(op.actor, 'stock.receipt.create', op.key_hash, command_value, 'RECEIPT', v_id::text,
    'CREATE', NULL, NULL, stock._receipt(v_id));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_purchase_update(
    p_receipt uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.receipts%ROWTYPE;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.receipt.update',
    jsonb_build_object('id', p_receipt, 'patch', p_patch, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  PERFORM stock._keys(p_patch, ARRAY['supplier', 'contract_no', 'total_amount', 'note', 'lines']);
  IF p_patch = '{}' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT * INTO item FROM stock.receipts r WHERE r.receipt_id = p_receipt FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version OR item.status <> 'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
  END IF;
  before_value := stock._receipt(p_receipt);
  IF p_patch ? 'lines' THEN PERFORM stock._update_prices(p_receipt, NULL, p_patch -> 'lines'); END IF;
  UPDATE stock.receipts r
  SET supplier = CASE WHEN p_patch ? 'supplier' THEN stock._text(p_patch -> 'supplier', 128) ELSE r.supplier END,
      contract_no = CASE WHEN p_patch ? 'contract_no' THEN stock._text(p_patch -> 'contract_no', 64) ELSE r.contract_no END,
      total_amount = CASE WHEN p_patch ? 'total_amount' THEN stock._money(p_patch -> 'total_amount') ELSE r.total_amount END,
      note = CASE WHEN p_patch ? 'note' THEN stock._text(p_patch -> 'note', 500) ELSE r.note END,
      version = r.version + 1, updated_by = op.actor, updated_at = now()
  WHERE r.receipt_id = p_receipt;
  RETURN stock._finish(op.actor, 'stock.receipt.update', op.key_hash, command_value, 'RECEIPT', p_receipt::text,
    'UPDATE', NULL, before_value, stock._receipt(p_receipt));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_purchase_void(
    p_receipt uuid, p_reason text, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.receipts%ROWTYPE;
  v_reason text;
  codes text[];
  parts uuid[];
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.receipt.void',
    jsonb_build_object('id', p_receipt, 'reason', p_reason, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  v_reason := stock._text(to_jsonb(p_reason), 200, true);
  SELECT * INTO item FROM stock.receipts r WHERE r.receipt_id = p_receipt FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version OR item.status <> 'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
  END IF;
  before_value := stock._receipt(p_receipt);

  parts := ARRAY(SELECT m.model_id FROM stock.models m
                 WHERE m.kind = 'PART' AND m.model_id IN (SELECT l.model_id FROM stock.receipt_lines l WHERE l.receipt_id = p_receipt)
                 ORDER BY m.model_id FOR NO KEY UPDATE);
  codes := ARRAY(SELECT d.device_code FROM stock.devices d
                 WHERE d.receipt_line_id IN (SELECT l.line_id FROM stock.receipt_lines l WHERE l.receipt_id = p_receipt)
                 ORDER BY d.series, d.seq FOR UPDATE);
  IF EXISTS (SELECT 1 FROM stock.devices d WHERE d.device_code = ANY (codes) AND d.state <> 'IN_STOCK') THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_RECEIPT_IN_USE';
  END IF;
  UPDATE stock.receipts r SET status = 'VOID', void_reason = v_reason, version = r.version + 1,
    updated_by = op.actor, updated_at = now() WHERE r.receipt_id = p_receipt;
  IF EXISTS (SELECT 1 FROM unnest(parts) p WHERE stock._part_stock(p) < 0) THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_PART_SHORT';
  END IF;
  UPDATE stock.devices d SET state = 'VOID', state_reason = v_reason, version = d.version + 1
  WHERE d.device_code = ANY (codes);
  INSERT INTO stock.change_log(actor_id, object_type, object_id, action, reason, before, after)
  SELECT op.actor, 'DEVICE', c, 'VOID_RECEIPT', v_reason, '{"state": "IN_STOCK"}', '{"state": "VOID"}'
  FROM unnest(codes) c;
  RETURN stock._finish(op.actor, 'stock.receipt.void', op.key_hash, command_value, 'RECEIPT', p_receipt::text,
    'VOID', v_reason, before_value, stock._receipt(p_receipt));
END
$$;

-- ── 出库 ─────────────────────────────────────────────────────────────────────────
-- p_contract：只要这个合同编号的，写法不同的空格、全半角、大小写算一样
CREATE OR REPLACE FUNCTION admin_rpc.stock_shipments(p_after text, p_take integer, p_contract text) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  v_take integer;
  v_from record;
  v_items jsonb;
  v_last text;
  v_more boolean;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  v_take := stock._limit(p_take);
  SELECT s.shipped_on, s.seq INTO v_from FROM stock.shipments s WHERE s.shipment_no = p_after;
  IF NOT FOUND AND p_after IS NOT NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT jsonb_agg(stock._shipment_row(p.shipment_id) ORDER BY p.n) FILTER (WHERE p.n <= v_take),
         max(p.shipment_no) FILTER (WHERE p.n = v_take), count(*) > v_take
  INTO v_items, v_last, v_more
  FROM (SELECT s.shipment_id, s.shipment_no, row_number() OVER (ORDER BY s.shipped_on DESC, s.seq DESC) AS n
        FROM stock.shipments s
        WHERE (p_after IS NULL OR (s.shipped_on, s.seq) < (v_from.shipped_on, v_from.seq))
          AND (p_contract IS NULL OR stock._norm(s.contract_no) = stock._norm(p_contract))
        ORDER BY s.shipped_on DESC, s.seq DESC LIMIT v_take + 1) p;
  RETURN jsonb_build_object('items', coalesce(v_items, '[]'), 'next', CASE WHEN v_more THEN v_last END);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_shipment(p_shipment uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  result := stock._shipment(p_shipment);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_shipment_create(p_body jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item record;
  device record;
  old_device record;
  receiver record;
  v_recipient jsonb := p_body -> 'recipient';
  v_organization uuid;
  v_customer uuid;
  v_method text;
  v_contract text;
  v_date date;
  v_id uuid;
  v_model uuid;
  v_kind text;
  v_replaces text;
  codes text[];
  parts uuid[];
BEGIN
  SELECT * INTO op FROM stock._begin('stock.shipment.create', jsonb_build_object('body', p_body), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  PERFORM stock._keys(p_body, ARRAY['recipient', 'method', 'contract_no', 'shipped_on', 'total_amount', 'note',
                                    'document_id', 'lines', 'aliases']);
  PERFORM stock._array(p_body -> 'lines', 1, 500);
  v_date := stock._date(p_body -> 'shipped_on');
  v_method := stock._text(p_body -> 'method', 10, true);
  IF v_method NOT IN ('RETAIL', 'CONTRACT', 'REPLACE') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  v_contract := stock._text(p_body -> 'contract_no', 64);
  IF v_method = 'CONTRACT' AND v_contract IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_CONTRACT_REQUIRED'; END IF;

  -- 收货方：公司、已有客户、新客户，三选一
  PERFORM stock._keys(v_recipient, ARRAY['organization_id', 'customer_id', 'customer']);
  IF (SELECT count(*) FROM jsonb_object_keys(v_recipient)) <> 1 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  v_organization := stock._uuid(v_recipient -> 'organization_id');
  v_customer := stock._uuid(v_recipient -> 'customer_id');
  IF v_recipient ? 'customer' THEN
    v_customer := stock._add_customer(op.actor, v_recipient -> 'customer');
    PERFORM stock._log(op.actor, 'CUSTOMER', v_customer::text, 'CREATE', NULL, NULL, stock._customer(v_customer));
  ELSIF v_organization IS NOT NULL THEN
    PERFORM stock._require_company(v_organization);
  ELSIF v_customer IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  ELSIF NOT EXISTS (SELECT 1 FROM stock.customers c WHERE c.customer_id = v_customer) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;

  PERFORM stock._use_document(stock._uuid(p_body -> 'document_id'), 'SHIPMENT');
  INSERT INTO stock.shipments(shipment_no, shipped_on, organization_id, customer_id, method, contract_no,
                              total_amount, note, document_id, created_by, updated_by)
  VALUES ('CK-' || to_char(v_date, 'YYYYMMDD') || '-'
            || stock._pad(stock._take_no('CK-' || to_char(v_date, 'YYYYMMDD'), 1), 2),
          v_date, v_organization, v_customer, v_method, v_contract, stock._money(p_body -> 'total_amount'),
          stock._text(p_body -> 'note', 500), stock._uuid(p_body -> 'document_id'), op.actor, op.actor)
  RETURNING shipment_id INTO v_id;
  SELECT * INTO receiver FROM stock.shipment_holders h WHERE h.shipment_id = v_id;

  -- 先按固定顺序把要动的配件型号和设备全锁住，再逐行核对
  parts := ARRAY(SELECT m.model_id FROM stock.models m
                 WHERE m.kind = 'PART' AND m.model_id::text IN (
                   SELECT lower(btrim(l ->> 'model_id')) FROM jsonb_array_elements(p_body -> 'lines') l)
                 ORDER BY m.model_id FOR NO KEY UPDATE);
  codes := ARRAY(SELECT btrim(v.c) FROM jsonb_array_elements(p_body -> 'lines') l,
                 LATERAL (VALUES (l ->> 'device_code'), (l ->> 'replaces_code')) v(c) WHERE v.c IS NOT NULL);
  PERFORM 1 FROM stock.devices d WHERE d.device_code = ANY (codes) ORDER BY d.series, d.seq FOR UPDATE;

  FOR item IN SELECT value, ordinality FROM jsonb_array_elements(p_body -> 'lines') WITH ORDINALITY LOOP
    PERFORM stock._keys(item.value, ARRAY['device_code', 'replaces_code', 'model_id', 'quantity', 'unit_price']);
    IF item.value ? 'device_code' THEN
      IF item.value ?| ARRAY['model_id', 'quantity'] THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
      SELECT d.device_code, d.model_id, d.state INTO device FROM stock.devices d
      WHERE d.device_code = stock._text(item.value -> 'device_code', 20, true);
      IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
      IF device.state <> 'IN_STOCK' THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_DEVICE_TAKEN'; END IF;
      v_replaces := stock._text(item.value -> 'replaces_code', 20);
      IF v_replaces IS NOT NULL THEN
        IF v_method <> 'REPLACE' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
        SELECT r.state, r.organization_id, r.customer_id, r.shipment_id INTO old_device FROM stock.device_rows r
        WHERE r.device_code = v_replaces;
        -- 同一张单里刚出的设备不能当旧设备
        IF NOT FOUND OR old_device.state <> 'SHIPPED' OR old_device.shipment_id = v_id
           OR NOT coalesce(old_device.organization_id = receiver.organization_id, false)
              AND NOT coalesce(old_device.customer_id = receiver.customer_id, false) THEN
          RAISE EXCEPTION 'HUAI_REASON:STOCK_REPLACED_INVALID';
        END IF;
        UPDATE stock.devices d SET state = 'SCRAPPED', state_reason = '换新', replaced_by = v_id, version = d.version + 1
        WHERE d.device_code = v_replaces;
        PERFORM stock._log(op.actor, 'DEVICE', v_replaces, 'REPLACED', '换新',
          '{"state": "SHIPPED"}', '{"state": "SCRAPPED"}');
      END IF;
      BEGIN
        INSERT INTO stock.shipment_lines(shipment_id, line_no, model_id, device_code, quantity, unit_price, replaces_code)
        VALUES (v_id, item.ordinality, device.model_id, device.device_code, 1,
                stock._money(item.value -> 'unit_price'), v_replaces);
      EXCEPTION WHEN unique_violation THEN
        RAISE EXCEPTION 'HUAI_REASON:STOCK_DEVICE_TAKEN';
      END;
      UPDATE stock.devices d SET state = 'SHIPPED', state_reason = NULL, version = d.version + 1
      WHERE d.device_code = device.device_code;
      PERFORM stock._log(op.actor, 'DEVICE', device.device_code, 'SHIP', NULL,
        '{"state": "IN_STOCK"}', jsonb_build_object('state', 'SHIPPED', 'holder', receiver.name));
    ELSE
      IF item.value ? 'replaces_code' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
      SELECT m.model_id, m.kind INTO v_model, v_kind FROM stock.models m
      WHERE m.model_id = stock._uuid(item.value -> 'model_id');
      IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
      IF v_kind <> 'PART' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
      INSERT INTO stock.shipment_lines(shipment_id, line_no, model_id, quantity, unit_price)
      VALUES (v_id, item.ordinality, v_model, stock._quantity(item.value -> 'quantity', v_kind),
              stock._money(item.value -> 'unit_price'));
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM unnest(parts) p WHERE stock._part_stock(p) < 0) THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_PART_SHORT';
  END IF;
  PERFORM stock._save_aliases(op.actor, p_body -> 'aliases');
  RETURN stock._finish(op.actor, 'stock.shipment.create', op.key_hash, command_value, 'SHIPMENT', v_id::text,
    'CREATE', NULL, NULL, stock._shipment(v_id));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_shipment_update(
    p_shipment uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.shipments%ROWTYPE;
  v_document uuid;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.shipment.update',
    jsonb_build_object('id', p_shipment, 'patch', p_patch, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  PERFORM stock._keys(p_patch, ARRAY['contract_no', 'total_amount', 'note', 'lines', 'document_id']);
  v_document := stock._uuid(p_patch -> 'document_id');
  IF p_patch = '{}' OR (p_patch ? 'document_id' AND v_document IS NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT * INTO item FROM stock.shipments s WHERE s.shipment_id = p_shipment FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version OR item.status <> 'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
  END IF;
  IF item.method = 'CONTRACT' AND p_patch ? 'contract_no' AND stock._text(p_patch -> 'contract_no', 64) IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_CONTRACT_REQUIRED';
  END IF;
  before_value := stock._shipment(p_shipment);
  PERFORM stock._use_document(v_document, 'SHIPMENT');
  IF p_patch ? 'lines' THEN PERFORM stock._update_prices(NULL, p_shipment, p_patch -> 'lines'); END IF;
  UPDATE stock.shipments s
  SET contract_no = CASE WHEN p_patch ? 'contract_no' THEN stock._text(p_patch -> 'contract_no', 64) ELSE s.contract_no END,
      total_amount = CASE WHEN p_patch ? 'total_amount' THEN stock._money(p_patch -> 'total_amount') ELSE s.total_amount END,
      note = CASE WHEN p_patch ? 'note' THEN stock._text(p_patch -> 'note', 500) ELSE s.note END,
      document_id = coalesce(v_document, s.document_id),
      version = s.version + 1, updated_by = op.actor, updated_at = now()
  WHERE s.shipment_id = p_shipment;
  RETURN stock._finish(op.actor, 'stock.shipment.update', op.key_hash, command_value, 'SHIPMENT', p_shipment::text,
    'UPDATE', NULL, before_value, stock._shipment(p_shipment));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_shipment_void(
    p_shipment uuid, p_reason text, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.shipments%ROWTYPE;
  v_reason text;
  codes text[];
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.shipment.void',
    jsonb_build_object('id', p_shipment, 'reason', p_reason, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  v_reason := stock._text(to_jsonb(p_reason), 200, true);
  SELECT * INTO item FROM stock.shipments s WHERE s.shipment_id = p_shipment FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version OR item.status <> 'ACTIVE' THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
  END IF;
  before_value := stock._shipment(p_shipment);

  codes := ARRAY(SELECT l.device_code FROM stock.shipment_lines l
                 WHERE l.shipment_id = p_shipment AND l.device_code IS NOT NULL);
  PERFORM 1 FROM stock.devices d WHERE d.device_code = ANY (codes) OR d.replaced_by = p_shipment
  ORDER BY d.series, d.seq FOR UPDATE;
  IF EXISTS (SELECT 1 FROM stock.devices d WHERE d.device_code = ANY (codes) AND d.state = 'SCRAPPED') THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_SHIPMENT_IN_USE';
  END IF;
  UPDATE stock.shipments s SET status = 'VOID', void_reason = v_reason, version = s.version + 1,
    updated_by = op.actor, updated_at = now() WHERE s.shipment_id = p_shipment;
  UPDATE stock.shipment_lines l SET voided = true WHERE l.shipment_id = p_shipment;
  UPDATE stock.devices d SET state = 'IN_STOCK', version = d.version + 1 WHERE d.device_code = ANY (codes);
  INSERT INTO stock.change_log(actor_id, object_type, object_id, action, reason, before, after)
  SELECT op.actor, 'DEVICE', c, 'VOID_SHIPMENT', v_reason, '{"state": "SHIPPED"}', '{"state": "IN_STOCK"}'
  FROM unnest(codes) c;
  -- 被这张换新单换下的旧设备一并撤回
  WITH undone AS (
    UPDATE stock.devices d SET state = 'SHIPPED', state_reason = NULL, replaced_by = NULL, version = d.version + 1
    WHERE d.replaced_by = p_shipment RETURNING d.device_code)
  INSERT INTO stock.change_log(actor_id, object_type, object_id, action, reason, before, after)
  SELECT op.actor, 'DEVICE', u.device_code, 'UNDO_REPLACED', v_reason, '{"state": "SCRAPPED"}', '{"state": "SHIPPED"}'
  FROM undone u;
  RETURN stock._finish(op.actor, 'stock.shipment.void', op.key_hash, command_value, 'SHIPMENT', p_shipment::text,
    'VOID', v_reason, before_value, stock._shipment(p_shipment));
END
$$;

-- ── 零售客户 ───────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.stock_customers() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(stock._customer(c.customer_id) ORDER BY c.name, c.customer_id) FROM stock.customers c), '[]'));
END
$$;

-- 客户的幂等记录只存编号，完整电话只留在 stock.customers 一处；重放时按编号取当前内容
CREATE OR REPLACE FUNCTION stock._finish_customer(p_actor uuid, p_route text, p_key_hash character, command_value jsonb,
    p_customer uuid, p_action text, p_before jsonb) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  v_after jsonb := stock._customer(p_customer);
BEGIN
  PERFORM stock._log(p_actor, 'CUSTOMER', p_customer::text, p_action, NULL, p_before, v_after);
  PERFORM stock._audit(p_actor, p_route, p_key_hash, command_value, 'CUSTOMER', p_customer::text, p_before, v_after);
  PERFORM admin_rpc.finish_idempotent_write(p_actor, p_route, p_key_hash, jsonb_build_object('customer_id', p_customer));
  RETURN v_after;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_customer_create(p_body jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  v_id uuid;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.customer.create', jsonb_build_object('body', p_body), command_value);
  IF op.cached IS NOT NULL THEN RETURN stock._customer((op.cached ->> 'customer_id')::uuid); END IF;
  v_id := stock._add_customer(op.actor, p_body);
  RETURN stock._finish_customer(op.actor, 'stock.customer.create', op.key_hash, command_value, v_id, 'CREATE', NULL);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_customer_update(
    p_customer uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item stock.customers%ROWTYPE;
  v_organization uuid;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.customer.update',
    jsonb_build_object('id', p_customer, 'patch', p_patch, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN stock._customer((op.cached ->> 'customer_id')::uuid); END IF;
  PERFORM stock._keys(p_patch, ARRAY['name', 'phone', 'organization_id']);
  IF p_patch = '{}' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT * INTO item FROM stock.customers c WHERE c.customer_id = p_customer FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  v_organization := CASE WHEN p_patch ? 'organization_id' THEN stock._uuid(p_patch -> 'organization_id')
                         ELSE item.organization_id END;
  IF v_organization IS NOT NULL AND v_organization IS DISTINCT FROM item.organization_id THEN
    PERFORM stock._require_company(v_organization);
  END IF;
  before_value := stock._customer(p_customer);
  UPDATE stock.customers c
  SET name = CASE WHEN p_patch ? 'name' THEN stock._text(p_patch -> 'name', 128, true) ELSE c.name END,
      phone = CASE WHEN p_patch ? 'phone' THEN stock._text(p_patch -> 'phone', 32) ELSE c.phone END,
      organization_id = v_organization, version = c.version + 1, updated_by = op.actor, updated_at = now()
  WHERE c.customer_id = p_customer;
  RETURN stock._finish_customer(op.actor, 'stock.customer.update', op.key_hash, command_value, p_customer, 'UPDATE', before_value);
END
$$;

-- ── 单据 ─────────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.stock_documents(p_purpose text) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF p_purpose NOT IN ('RECEIPT', 'SHIPMENT') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(stock._document(d.document_id) || jsonb_build_object('party_name', d.party_name)
                     ORDER BY d.created_at DESC, d.document_id)
    FROM (SELECT x.document_id, x.created_at,
                 coalesce(x.recognized ->> 'party_name', x.recognized ->> 'contact_name') AS party_name
          FROM stock.documents x
          WHERE x.state NOT IN ('USED', 'DISCARDED') AND (p_purpose IS NULL OR x.purpose = p_purpose)
          ORDER BY x.created_at DESC, x.document_id LIMIT 50) d), '[]'));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_document(p_document uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  v_recognized jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  SELECT d.recognized INTO v_recognized FROM stock.documents d WHERE d.document_id = p_document;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN (
    WITH orders AS (
      SELECT r.receipt_id AS id, r.receipt_no AS no, r.received_on AS on_date, r.status, r.contract_no, r.document_id,
             r.created_at FROM stock.receipts r
      UNION ALL
      SELECT s.shipment_id, s.shipment_no, s.shipped_on, s.status, s.contract_no, s.document_id, s.created_at
      FROM stock.shipments s
    ), lines AS (
      SELECT l.receipt_id AS id, l.model_id, l.quantity, l.line_no FROM stock.receipt_lines l
      UNION ALL
      SELECT l.shipment_id, l.model_id, l.quantity, l.line_no FROM stock.shipment_lines l
    ), duplicates AS (
      SELECT 'FILE' AS reason, o.no, o.id, o.on_date FROM orders o
      WHERE o.status = 'ACTIVE' AND o.document_id IN (
        SELECT other.document_id FROM stock.document_files mine
        JOIN stock.document_files other ON other.sha256 = mine.sha256 AND other.document_id <> p_document
        WHERE mine.document_id = p_document)
      UNION ALL
      SELECT 'CONTRACT', o.no, o.id, o.on_date FROM orders o
      WHERE o.status = 'ACTIVE' AND o.document_id IS DISTINCT FROM p_document
        AND stock._norm(o.contract_no) = nullif(stock._norm(v_recognized ->> 'contract_no'), '')
    )
    SELECT stock._document(p_document) || jsonb_build_object(
      'recognized', v_recognized,
      'used_by', coalesce((SELECT jsonb_agg(jsonb_build_object('no', o.no, 'id', o.id, 'status', o.status,
          'lines', (SELECT jsonb_agg(jsonb_build_object('model_id', g.model_id, 'quantity', trim_scale(g.quantity)::text)
                                     ORDER BY g.first_no)
                    FROM (SELECT l.model_id, sum(l.quantity) AS quantity, min(l.line_no) AS first_no
                          FROM lines l WHERE l.id = o.id GROUP BY l.model_id) g)) ORDER BY o.created_at, o.no)
        FROM orders o WHERE o.document_id = p_document), '[]'),
      'duplicates', coalesce((SELECT jsonb_agg(jsonb_build_object('reason', x.reason, 'no', x.no, 'id', x.id,
          'on', x.on_date) ORDER BY x.reason, x.no) FROM duplicates x), '[]')));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_document_file(p_document uuid, p_file_no integer) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  -- encode 每 76 个字符换一行，去掉
  SELECT jsonb_build_object('content_type', f.content_type,
                            'content_base64', translate(encode(f.content, 'base64'), E'\n', ''))
  INTO result FROM stock.document_files f WHERE f.document_id = p_document AND f.file_no = p_file_no;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_document_create(p_purpose text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  v_id uuid;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.document.create', jsonb_build_object('purpose', p_purpose), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  IF p_purpose IS NULL OR p_purpose NOT IN ('RECEIPT', 'SHIPMENT') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  INSERT INTO stock.documents(purpose, created_by) VALUES (p_purpose, op.actor) RETURNING document_id INTO v_id;
  RETURN stock._finish(op.actor, 'stock.document.create', op.key_hash, command_value, 'DOCUMENT', v_id::text,
    'CREATE', NULL, NULL, stock._document(v_id));
END
$$;

-- 同一个 file_no 再传一次就换掉；不改版本号
CREATE OR REPLACE FUNCTION admin_rpc.stock_document_file_add(
    p_document uuid, p_file_no integer, p_content_type text, p_content bytea, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  v_sha256 text := encode(sha256(p_content), 'hex');
  v_state text;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin('stock.document.file', jsonb_build_object('id', p_document, 'file_no', p_file_no,
    'content_type', p_content_type, 'sha256', v_sha256), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  IF p_content_type IS NULL OR p_content_type NOT IN ('image/jpeg', 'image/png', 'application/pdf') THEN
    RAISE EXCEPTION 'HUAI_REASON:STOCK_DOCUMENT_TYPE';
  END IF;
  IF p_file_no IS NULL OR p_file_no < 1 OR coalesce(octet_length(p_content), 0) = 0 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF p_file_no > 10 OR octet_length(p_content) > 8388608 THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_DOCUMENT_LIMIT'; END IF;
  SELECT d.state INTO v_state FROM stock.documents d WHERE d.document_id = p_document FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_state <> 'DRAFT' THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_DOCUMENT_STATE'; END IF;
  before_value := stock._document(p_document);
  INSERT INTO stock.document_files(document_id, file_no, content_type, content, byte_size, sha256)
  VALUES (p_document, p_file_no, p_content_type, p_content, octet_length(p_content), v_sha256)
  ON CONFLICT (document_id, file_no) DO UPDATE SET content_type = excluded.content_type, content = excluded.content,
    byte_size = excluded.byte_size, sha256 = excluded.sha256;
  RETURN stock._finish(op.actor, 'stock.document.file', op.key_hash, command_value, 'DOCUMENT', p_document::text,
    'ADD_FILE', NULL, before_value, stock._document(p_document));
END
$$;

-- 提交、重新识别、丢弃共用：从哪些状态改到哪个状态
CREATE OR REPLACE FUNCTION stock._document_move(p_route text, p_document uuid, p_from text[], p_to text,
    p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  op record;
  item record;
  before_value jsonb;
BEGIN
  SELECT * INTO op FROM stock._begin(p_route,
    jsonb_build_object('id', p_document, 'version', p_expected_version), command_value);
  IF op.cached IS NOT NULL THEN RETURN op.cached; END IF;
  IF p_to IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT d.state, d.version INTO item FROM stock.documents d WHERE d.document_id = p_document FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.state <> ALL (p_from) THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_DOCUMENT_STATE'; END IF;
  IF item.version IS DISTINCT FROM p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF p_to <> 'DISCARDED' AND NOT EXISTS (SELECT 1 FROM stock.document_files f WHERE f.document_id = p_document) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  before_value := stock._document(p_document);
  UPDATE stock.documents d SET state = p_to, version = d.version + 1, lease_token = NULL, lease_until = NULL,
    error_code = CASE WHEN p_to <> 'QUEUED' THEN d.error_code END,
    queued_at = CASE WHEN p_to = 'QUEUED' THEN clock_timestamp() ELSE d.queued_at END
  WHERE d.document_id = p_document;
  RETURN stock._finish(op.actor, p_route, op.key_hash, command_value, 'DOCUMENT', p_document::text,
    p_to, NULL, before_value, stock._document(p_document));
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_document_submit(
    p_document uuid, p_recognize boolean, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT stock._document_move('stock.document.submit', p_document, ARRAY['DRAFT'],
    CASE p_recognize WHEN true THEN 'QUEUED' WHEN false THEN 'READY' END, p_expected_version, command_value)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_document_retry(
    p_document uuid, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT stock._document_move('stock.document.retry', p_document, ARRAY['FAILED'], 'QUEUED',
    p_expected_version, command_value)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.stock_document_discard(
    p_document uuid, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT stock._document_move('stock.document.discard', p_document,
    ARRAY['DRAFT', 'QUEUED', 'RUNNING', 'READY', 'FAILED'], 'DISCARDED', p_expected_version, command_value)
$$;

-- ── 识别进程 ───────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION stock.recognition_claim() RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  item record;
BEGIN
  -- 领走后没写回的可能已经计费，不自动重发，等人点“重新识别”
  UPDATE stock.documents d SET state = 'FAILED', error_code = 'STOCK_RECOGNITION_INTERRUPTED',
    lease_token = NULL, lease_until = NULL, version = d.version + 1
  WHERE d.document_id IN (SELECT x.document_id FROM stock.documents x
                          WHERE x.state = 'RUNNING' AND x.lease_until < clock_timestamp() FOR UPDATE SKIP LOCKED);
  SELECT x.document_id INTO item FROM stock.documents x WHERE x.state = 'QUEUED'
  ORDER BY x.queued_at, x.document_id LIMIT 1 FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN NULL; END IF;
  UPDATE stock.documents d SET state = 'RUNNING', lease_token = gen_random_uuid(), attempt_no = d.attempt_no + 1,
    lease_until = clock_timestamp() + interval '15 minutes', version = d.version + 1
  WHERE d.document_id = item.document_id
  RETURNING d.document_id, d.lease_token, d.purpose, d.attempt_no INTO item;
  RETURN jsonb_build_object('document_id', item.document_id, 'lease_token', item.lease_token, 'purpose', item.purpose,
    'attempt_no', item.attempt_no,
    'files', (SELECT jsonb_agg(jsonb_build_object('file_no', f.file_no, 'content_type', f.content_type,
                                                  'byte_size', f.byte_size, 'sha256', f.sha256) ORDER BY f.file_no)
              FROM stock.document_files f WHERE f.document_id = item.document_id));
END
$$;

CREATE OR REPLACE FUNCTION stock.recognition_file(p_document uuid, p_lease uuid, p_file_no integer) RETURNS bytea
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result bytea;
BEGIN
  SELECT f.content INTO result FROM stock.documents d JOIN stock.document_files f ON f.document_id = d.document_id
  WHERE d.document_id = p_document AND d.state = 'RUNNING' AND d.lease_token = p_lease
    AND d.lease_until > clock_timestamp() AND f.file_no = p_file_no;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:STOCK_DOCUMENT_STATE'; END IF;
  RETURN result;
END
$$;

-- 租约不对、单据已被用掉或丢弃时返回 false，结果丢掉
CREATE OR REPLACE FUNCTION stock.recognition_finish(p_document uuid, p_lease uuid, p_outcome text,
                                                    p_recognized jsonb, p_error_code text) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF p_outcome IS NULL OR p_outcome NOT IN ('READY', 'FAILED')
     OR (p_outcome = 'READY' AND jsonb_typeof(p_recognized) IS DISTINCT FROM 'object')
     OR (p_outcome = 'FAILED' AND coalesce(p_error_code, '') !~ '^[A-Z][A-Z0-9_]{2,63}$')
     OR octet_length(p_recognized::text) > 1048576 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  UPDATE stock.documents d SET state = p_outcome, version = d.version + 1, lease_token = NULL, lease_until = NULL,
    recognized = CASE WHEN p_outcome = 'READY' THEN p_recognized END,
    error_code = CASE WHEN p_outcome = 'FAILED' THEN p_error_code END
  WHERE d.document_id = p_document AND d.state = 'RUNNING' AND d.lease_token = p_lease;
  RETURN FOUND;
END
$$;

-- ── 函数属主和授权 ───────────────────────────────────────────────────────────────────
DO $$
DECLARE
  f record;
BEGIN
  FOR f IN SELECT p.oid::regprocedure AS signature, n.nspname, p.proname
           FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname = 'stock' OR (n.nspname = 'admin_rpc' AND p.proname LIKE 'stock\_%') LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO %I', f.signature,
      CASE f.nspname WHEN 'stock' THEN 'huahai_owner' ELSE 'huahai_admin_rpc_owner' END);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f.signature);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', f.signature,
      CASE WHEN f.nspname = 'admin_rpc' THEN 'huahai_admin_login'
           WHEN f.proname LIKE 'recognition\_%' THEN 'huahai_stock_recognition'
           ELSE 'huahai_admin_rpc_owner' END);
  END LOOP;
END $$;

-- 拍单识别的大模型花费算平台的（billing.features 见 110）；后台页面上改过的不覆盖
INSERT INTO billing.features(system_code, feature_code, name, payer, multiplier, updated_by)
VALUES ('IOT', 'STOCK_DOCUMENT', '进出库拍单识别', 'PLATFORM', 1, 'migration-151')
ON CONFLICT DO NOTHING;

COMMIT;
