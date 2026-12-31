-- 157：盒子联网设置（设计稿 docs/plans/BOX_NETWORK_SWITCH_DESIGN_20261226.md §5.5；计划 BOX_NETWORK_SWITCH_PLAN_20261231.md Task 9）。
--
--   新表（farm 模式，属主 huahai_owner，REVOKE PUBLIC，开启并强制行级安全、不建策略；不授给任何运行角色，只走下面的函数）：
--   farm.gateway_network_settings  一台盒子一行，只留最新一版。wifi_password_sealed 是浏览器用公钥加密后的 WiFi 密码
--                                  （384 字节），库里没有钥匙；盒子换好、解不开、或存满 7 天就清掉。
--   farm.gateway_network_reports   盒子最近一次报上来的联网状态，一台一行。
--   farm.gateway_network_events    联网记录：SAVED / APPLIED / FAILED / SWITCHED / EXPIRED。内容里没有密码，也没有密文。
--                                  SWITCHED（自动换网）每台每小时最多记 6 条，只留 180 天；别的不删。
--
--   函数（SECURITY DEFINER，属主 huahai_owner，search_path pg_catalog, pg_temp，出错 HUAI_REASON:<码>）：
--   给 huahai_camera_intake（收图服务，盒子请求）：
--     farm.gateway_network_exchange(p_node text, p_nonce text, p_report jsonb) RETURNS jsonb
--       {gateway_id, desired_version, settings}；settings 为 null 或
--       {schema, version, primary, backup, lte:{apn}, wifi: null | {ssid_hex, wifi_password_sealed: base64 | null}}
--       码：BAD_NONCE、NONCE_REPLAYED、GATEWAY_NOT_IN_SERVICE、VALIDATION_FAILED
--     farm.gateway_network_unreadable(p_gateway uuid, p_version integer) RETURNS void
--     farm.gateway_network_purge() RETURNS integer    清了几台
--   给 huahai_farm_runtime（农事接口，先设 farm.organization_id；写的两个还要 farm.actor_id）：
--     farm.gateway_network_save(p_gateway uuid, p_primary text, p_backup boolean, p_lte_apn text, p_wifi_ssid_hex text,
--                               p_sealed bytea, p_keep_password boolean, p_via text) RETURNS jsonb
--       码：RESOURCE_NOT_FOUND、VALIDATION_FAILED、WIFI_PASSWORD_REQUIRED
--     farm.gateway_network_retry(p_gateway uuid) RETURNS jsonb    码：RESOURCE_NOT_FOUND、NETWORK_RETRY_UNAVAILABLE
--     farm.gateway_network_view(p_gateway uuid) RETURNS jsonb     码：RESOURCE_NOT_FOUND
--       三个都返回 {support, desired, reported, events}；desired、reported 没有就是 null，events 是最近 20 条、新的在前，SWITCHED 最多占 10 条。
--     “加盒子”权限（farm.device_replacement_allowed()）由接口核对，这里只核对盒子属于本公司。
--   下划线开头的 6 个是内部函数，不授给任何人。
--
--   并发：保存、再试一次、盒子来取，都先拿收图那把按盒子的事务锁（camera-intake:<gateway_id>），一台盒子一次只做一件。
--   名称和密文在同一行、同一条语句里一起换，所以取到的名称和密文总是同一版的。
--
-- 依赖 121（随机数表、收图账号）、149（hello 表按盒子查的索引）。不改已有的表和函数，不动 farm.history_projection_contract
-- 登记的对象。可重复执行。
-- 回退：sql/baseline/next/rollback/157_gateway_network_settings_down.sql（有哪台盒子的设置还在路上时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m157_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 前置检查
DO $$
BEGIN
  -- 新表强制行级安全、没有策略，属主 huahai_owner 的函数要能看全
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_owner' AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '157 被拒绝：huahai_owner 必须是超级用户或带 BYPASSRLS' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.camera_upload_nonces') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_camera_intake') THEN
    RAISE EXCEPTION '157 被拒绝：121 尚未执行（随机数表或 huahai_camera_intake 不存在）' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('iot.sensor_control_hello_events_gateway_received_idx') IS NULL THEN
    RAISE EXCEPTION '157 被拒绝：149 尚未执行（hello 表缺按盒子查的索引）' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 表 ───────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.gateway_network_settings (
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),   -- 保存那一刻盒子所在的公司
    version integer NOT NULL,
    primary_link text NOT NULL,
    backup boolean NOT NULL,                       -- 真：另一种网当备用
    lte_apn text NOT NULL DEFAULT '',
    wifi_ssid_hex text,                            -- 主用、备用都不是 WiFi 时为空
    wifi_password_sealed bytea,                    -- 为空：盒子沿用自己存的（或来源是 USB）
    sealed_at timestamptz,                         -- 密文第一次存进来的时间，沿用和再试一次都不重算
    via text NOT NULL,
    status text NOT NULL DEFAULT 'PENDING',
    reason_code text,
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    fetched_at timestamptz,
    settled_at timestamptz,
    CONSTRAINT gateway_network_settings_pkey PRIMARY KEY (gateway_id),
    CONSTRAINT gateway_network_settings_version_check CHECK (version >= 1),
    CONSTRAINT gateway_network_settings_primary_check CHECK (primary_link IN ('LTE', 'WIFI')),
    CONSTRAINT gateway_network_settings_apn_check CHECK (lte_apn ~ '^[A-Za-z0-9._-]{0,100}$'),
    CONSTRAINT gateway_network_settings_ssid_check CHECK (wifi_ssid_hex ~ '^([0-9a-f]{2}){1,32}$'),
    CONSTRAINT gateway_network_settings_wifi_check
      CHECK ((primary_link = 'WIFI' OR backup) = (wifi_ssid_hex IS NOT NULL)),
    CONSTRAINT gateway_network_settings_sealed_check CHECK (
      (wifi_password_sealed IS NULL) = (sealed_at IS NULL)
      AND (wifi_password_sealed IS NULL OR (octet_length(wifi_password_sealed) = 384 AND wifi_ssid_hex IS NOT NULL
           AND via = 'REMOTE' AND status IN ('PENDING', 'FETCHED', 'FAILED')))),
    CONSTRAINT gateway_network_settings_via_check CHECK (via IN ('REMOTE', 'USB')),
    CONSTRAINT gateway_network_settings_status_check
      CHECK (status IN ('PENDING', 'FETCHED', 'APPLIED', 'FAILED', 'EXPIRED', 'OVERRIDDEN')),
    CONSTRAINT gateway_network_settings_reason_check CHECK (
      (status = 'FAILED') = (reason_code IS NOT NULL)
      AND (reason_code IS NULL OR reason_code IN ('WIFI_NOT_FOUND', 'WIFI_AUTH_FAILED', 'WIFI_FAILED',
        'WIFI_PASSWORD_MISSING', 'LTE_NO_SIM', 'LTE_NO_SIGNAL', 'LTE_CONNECT_FAILED', 'PLATFORM_UNREACHABLE',
        'SETTINGS_INVALID', 'POWER_LOST', 'LAN_SUBNET_CLASH', 'PASSWORD_UNREADABLE')))
);

CREATE TABLE IF NOT EXISTS farm.gateway_network_reports (
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),   -- 盒子转公司后，原公司时报的不给新公司看
    reported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    report jsonb NOT NULL,
    switch_count integer NOT NULL,
    CONSTRAINT gateway_network_reports_pkey PRIMARY KEY (gateway_id),
    CONSTRAINT gateway_network_reports_report_check
      CHECK (jsonb_typeof(report) = 'object' AND octet_length(report::text) <= 4096),
    CONSTRAINT gateway_network_reports_count_check CHECK (switch_count >= 0)
);

CREATE TABLE IF NOT EXISTS farm.gateway_network_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY,
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    actor_id uuid REFERENCES farm.business_users(user_id),       -- 只有人保存的才有
    CONSTRAINT gateway_network_events_pkey PRIMARY KEY (event_id),
    CONSTRAINT gateway_network_events_kind_check
      CHECK (kind IN ('SAVED', 'APPLIED', 'FAILED', 'SWITCHED', 'EXPIRED')),
    CONSTRAINT gateway_network_events_detail_check
      CHECK (jsonb_typeof(detail) = 'object' AND octet_length(detail::text) <= 2048),
    CONSTRAINT gateway_network_events_actor_check CHECK ((kind = 'SAVED') = (actor_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS gateway_network_events_gateway_at_idx
  ON farm.gateway_network_events (gateway_id, at DESC);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['gateway_network_settings', 'gateway_network_reports', 'gateway_network_events'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE farm.%I FROM PUBLIC, huahai_farm_runtime, huahai_camera_intake', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

-- ── 内部函数 ─────────────────────────────────────────────────────────────────────
-- 盒子请求的入口，照 farm._camera_intake_enter，只是不要求盒子有相机。
-- 随机数表和锁都和收图共用：同一次签名请求换个地址再发也会被拒
CREATE OR REPLACE FUNCTION farm._gateway_network_enter(p_node text, p_nonce text,
                                                       OUT gateway_id uuid, OUT organization_id uuid)
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
#variable_conflict use_column
DECLARE
  box record;
BEGIN
  IF p_nonce IS NULL OR p_nonce !~ '^[A-Za-z0-9_-]{16,64}$' THEN RAISE EXCEPTION 'HUAI_REASON:BAD_NONCE'; END IF;
  SELECT g.gateway_id, s.organization_id INTO box
  FROM iot.gateways g
  JOIN iot.stations s ON s.station_id = g.station_id
  JOIN iot.organizations o ON o.organization_id = s.organization_id
  WHERE g.node_id = p_node AND g.auth_status = 'ACTIVE' AND s.status = 'ACTIVE' AND o.status = 'ACTIVE';
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_NOT_IN_SERVICE'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('camera-intake:' || box.gateway_id::text, 0));
  DELETE FROM farm.camera_upload_nonces n
  WHERE n.gateway_id = box.gateway_id AND n.seen_at < clock_timestamp() - interval '1 hour';
  INSERT INTO farm.camera_upload_nonces(gateway_id, nonce) VALUES (box.gateway_id, p_nonce) ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:NONCE_REPLAYED'; END IF;
  _gateway_network_enter.gateway_id := box.gateway_id;
  _gateway_network_enter.organization_id := box.organization_id;
END
$$;

-- 是不是范围内的整数；先看类型和写法再转，1e999 这类不会报错
CREATE OR REPLACE FUNCTION farm._gateway_network_is_int(p_value jsonb, p_low bigint, p_high bigint) RETURNS boolean
    LANGUAGE sql IMMUTABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT CASE WHEN jsonb_typeof(p_value) = 'number' AND p_value::text ~ '^-?[0-9]{1,12}$'
              THEN p_value::text::bigint BETWEEN p_low AND p_high ELSE false END
$$;

-- 核对盒子的报告（盒子可控，一律当不可信）：大小、键、类型、范围、枚举；缺的键补成 null 后返回，不合格报 VALIDATION_FAILED
CREATE OR REPLACE FUNCTION farm._gateway_network_check(p_report jsonb) RETURNS jsonb
    LANGUAGE plpgsql IMMUTABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  -- PASSWORD_UNREADABLE 只由平台写，盒子报的不收
  reasons constant text[] := ARRAY['WIFI_NOT_FOUND', 'WIFI_AUTH_FAILED', 'WIFI_FAILED', 'WIFI_PASSWORD_MISSING',
    'LTE_NO_SIM', 'LTE_NO_SIGNAL', 'LTE_CONNECT_FAILED', 'PLATFORM_UNREACHABLE', 'SETTINGS_INVALID', 'POWER_LOST',
    'LAN_SUBNET_CLASH'];
  switches constant text[] := ARRAY['PRIMARY_DOWN', 'PRIMARY_BACK', 'BOTH_DOWN', 'LAST_RESORT', 'SETTINGS_APPLIED',
    'DEVICE_CONFIG_CHANGED'];
  blank constant jsonb := '{"schema":null,"active_version":null,"trying_version":null,"rejected":null,"link":null,
    "role":null,"signal":null,"wifi_ssid_hex":null,"backup_ok":null,"backup_reason":null,"switch_count":null,
    "last_switch":null,"blocked":null,"override":null}';
  nothing constant jsonb := 'null';
  r jsonb;
  part jsonb;
  ok boolean;
BEGIN
  -- 接口已限 2 KB；jsonb 转文本会多出空格，这里放宽到 4 KB
  IF p_report IS NULL OR jsonb_typeof(p_report) <> 'object' OR octet_length(p_report::text) > 4096 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  r := blank || p_report;
  ok := (r - ARRAY(SELECT jsonb_object_keys(blank))) = '{}'::jsonb
    AND r -> 'schema' = '"HH-NETWORK-REPORT-v1"'::jsonb
    AND farm._gateway_network_is_int(r -> 'active_version', 0, 1000000000)
    AND (r -> 'trying_version' = nothing OR farm._gateway_network_is_int(r -> 'trying_version', 1, 1000000000))
    AND r -> 'link' IN ('"LTE"'::jsonb, '"WIFI"'::jsonb)
    AND r -> 'role' IN ('"PRIMARY"'::jsonb, '"BACKUP"'::jsonb, '"FALLBACK"'::jsonb, '"LEGACY"'::jsonb)
    AND (r -> 'signal' = nothing OR farm._gateway_network_is_int(r -> 'signal', -200, 100))
    AND (r -> 'wifi_ssid_hex' = nothing OR (jsonb_typeof(r -> 'wifi_ssid_hex') = 'string'
         AND r ->> 'wifi_ssid_hex' ~ '^([0-9a-f]{2}){1,32}$'))
    AND jsonb_typeof(r -> 'backup_ok') IN ('null', 'boolean')
    AND (r -> 'backup_reason' = nothing OR (jsonb_typeof(r -> 'backup_reason') = 'string'
         AND r ->> 'backup_reason' = ANY (reasons)))
    AND farm._gateway_network_is_int(r -> 'switch_count', 0, 2147483647)
    AND r -> 'blocked' IN (nothing, '"CREDENTIAL_PENDING"'::jsonb, '"APP_TRIAL"'::jsonb)
    AND r -> 'override' IN (nothing, '"DEVICE_CONFIG"'::jsonb);
  IF ok IS NOT TRUE THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

  part := r -> 'rejected';
  IF part <> nothing THEN
    IF jsonb_typeof(part) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
    ok := (part - ARRAY['version', 'reason']) = '{}'::jsonb
      AND farm._gateway_network_is_int(part -> 'version', 1, 1000000000)
      AND jsonb_typeof(part -> 'reason') = 'string' AND part ->> 'reason' = ANY (reasons);
    IF ok IS NOT TRUE THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  END IF;

  part := r -> 'last_switch';
  IF part <> nothing THEN
    IF jsonb_typeof(part) <> 'object' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
    part := '{"at":null,"from":null,"to":null}'::jsonb || part;
    ok := (part - ARRAY['at', 'reason', 'from', 'to']) = '{}'::jsonb
      AND (part -> 'at' = nothing OR farm._gateway_network_is_int(part -> 'at', 0, 9999999999))
      AND jsonb_typeof(part -> 'reason') = 'string' AND part ->> 'reason' = ANY (switches)
      AND part -> 'from' IN (nothing, '"LTE"'::jsonb, '"WIFI"'::jsonb)
      AND part -> 'to' IN (nothing, '"LTE"'::jsonb, '"WIFI"'::jsonb);
    IF ok IS NOT TRUE THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
    r := jsonb_set(r, '{last_switch}', part);
  END IF;
  RETURN r;
END
$$;

CREATE OR REPLACE FUNCTION farm._gateway_network_event(p_gateway uuid, p_organization uuid, p_kind text, p_detail jsonb,
                                                       p_actor uuid) RETURNS void
    LANGUAGE sql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  INSERT INTO farm.gateway_network_events(gateway_id, organization_id, kind, detail, actor_id)
  VALUES (p_gateway, p_organization, p_kind, p_detail, p_actor)
$$;

-- 下一个版本号：至少是当前的 Unix 分钟数。回退后重装 157 时表是空的，从 1 起会和盒子里存着的旧版本撞号，
-- 盒子没拿到却会标成已换好。不看盒子报的号。现在约三千万，离盒子报告核对的上限 10 亿还有一千多年
CREATE OR REPLACE FUNCTION farm._gateway_network_next_version(p_last integer) RETURNS integer
    LANGUAGE sql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT greatest(p_last + 1, floor(extract(epoch FROM clock_timestamp()) / 60)::integer)
$$;

-- 能不能再试一次：没换成、7 天内、并且再试有密码可用（密码解不开、盒子里没存着密码的，只能重新填）
CREATE OR REPLACE FUNCTION farm._gateway_network_can_retry(s farm.gateway_network_settings) RETURNS boolean
    LANGUAGE sql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT coalesce(s.status = 'FAILED' AND s.via = 'REMOTE'
    AND s.reason_code NOT IN ('PASSWORD_UNREADABLE', 'WIFI_PASSWORD_MISSING')
    AND coalesce(s.sealed_at, s.settled_at) > clock_timestamp() - interval '7 days', false)
$$;

-- ── 盒子报状态、取设置 ─────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.gateway_network_exchange(p_node text, p_nonce text, p_report jsonb) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  box record;
  r jsonb;
  s farm.gateway_network_settings%ROWTYPE;
  last_count integer;
  active integer;
  rejected integer;
  settings jsonb;
BEGIN
  SELECT * INTO box FROM farm._gateway_network_enter(p_node, p_nonce);   -- 按盒子串行
  r := farm._gateway_network_check(p_report);
  active := (r ->> 'active_version')::integer;
  rejected := (r -> 'rejected' ->> 'version')::integer;

  -- 第一次报（或刚换公司）只记下次数，不知道以前换了几次，不算换网
  SELECT p.switch_count INTO last_count FROM farm.gateway_network_reports p
  WHERE p.gateway_id = box.gateway_id AND p.organization_id = box.organization_id;
  -- 次数是盒子自己报的：每小时最多记 6 条，免得有盒子钥匙的人刷满表。超过的只更新下面的当前状态
  IF (r ->> 'switch_count')::integer > last_count AND (
      SELECT count(*) FROM farm.gateway_network_events e WHERE e.gateway_id = box.gateway_id AND e.kind = 'SWITCHED'
        AND e.at > clock_timestamp() - interval '1 hour') < 6 THEN
    DELETE FROM farm.gateway_network_events e WHERE e.gateway_id = box.gateway_id AND e.kind = 'SWITCHED'
      AND e.at < clock_timestamp() - interval '180 days';
    PERFORM farm._gateway_network_event(box.gateway_id, box.organization_id, 'SWITCHED',
      CASE WHEN jsonb_typeof(r -> 'last_switch') = 'object' THEN r -> 'last_switch' ELSE '{}'::jsonb END, NULL);
  END IF;
  INSERT INTO farm.gateway_network_reports(gateway_id, organization_id, report, switch_count)
  VALUES (box.gateway_id, box.organization_id, r, (r ->> 'switch_count')::integer)
  ON CONFLICT (gateway_id) DO UPDATE SET organization_id = EXCLUDED.organization_id,
    reported_at = EXCLUDED.reported_at, report = EXCLUDED.report, switch_count = EXCLUDED.switch_count;

  -- 盒子转到别的公司后，原公司存的那一版不给也不结算
  SELECT * INTO s FROM farm.gateway_network_settings n
  WHERE n.gateway_id = box.gateway_id AND n.organization_id = box.organization_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('gateway_id', box.gateway_id, 'desired_version', 0, 'settings', NULL);
  END IF;

  -- 结算：只认版本号正好是最新那一版的。EXPIRED 也算：密文删掉之前盒子已经取走，后来换好了
  IF active = s.version AND s.status IN ('PENDING', 'FETCHED', 'EXPIRED') THEN
    UPDATE farm.gateway_network_settings n SET status = 'APPLIED', reason_code = NULL, wifi_password_sealed = NULL,
      sealed_at = NULL, settled_at = clock_timestamp()
    WHERE n.gateway_id = s.gateway_id RETURNING * INTO s;
    PERFORM farm._gateway_network_event(s.gateway_id, s.organization_id, 'APPLIED',
      jsonb_build_object('version', s.version, 'primary', s.primary_link, 'backup', s.backup), NULL);
  ELSIF rejected = s.version AND s.status IN ('PENDING', 'FETCHED') THEN
    UPDATE farm.gateway_network_settings n SET status = 'FAILED', reason_code = r -> 'rejected' ->> 'reason',
      settled_at = clock_timestamp()
    WHERE n.gateway_id = s.gateway_id RETURNING * INTO s;
    PERFORM farm._gateway_network_event(s.gateway_id, s.organization_id, 'FAILED',
      jsonb_build_object('version', s.version, 'reason_code', s.reason_code), NULL);
  ELSIF s.status = 'APPLIED' AND active <> s.version AND (active = 0 OR r ->> 'override' = 'DEVICE_CONFIG') THEN
    -- 现场改过 WiFi，或盒子的设置文件坏了、没了（报 0）。版本号还是这一版就说明它仍在用：盒子可能还留着上次的标记
    UPDATE farm.gateway_network_settings n SET status = 'OVERRIDDEN', settled_at = clock_timestamp()
    WHERE n.gateway_id = s.gateway_id RETURNING * INTO s;
  ELSIF s.status = 'OVERRIDDEN' AND active = s.version AND r -> 'override' = 'null'::jsonb THEN
    -- 盒子某次没读到设置文件、重启后又正常了：还是这一版在用，不另记事件
    UPDATE farm.gateway_network_settings n SET status = 'APPLIED', settled_at = clock_timestamp()
    WHERE n.gateway_id = s.gateway_id RETURNING * INTO s;
  END IF;

  -- 密文满 7 天就不再下发，不等每小时的清理
  IF s.sealed_at <= clock_timestamp() - interval '7 days' THEN
    UPDATE farm.gateway_network_settings n SET status = 'EXPIRED', reason_code = NULL, wifi_password_sealed = NULL,
      sealed_at = NULL, settled_at = clock_timestamp()
    WHERE n.gateway_id = s.gateway_id RETURNING * INTO s;
    PERFORM farm._gateway_network_event(s.gateway_id, s.organization_id, 'EXPIRED',
      jsonb_build_object('version', s.version), NULL);
  END IF;

  IF s.status IN ('PENDING', 'FETCHED') AND s.via = 'REMOTE' AND s.version > active
     AND s.version IS DISTINCT FROM rejected AND r -> 'blocked' = 'null'::jsonb THEN
    IF s.status = 'PENDING' THEN
      UPDATE farm.gateway_network_settings n SET status = 'FETCHED', fetched_at = clock_timestamp()
      WHERE n.gateway_id = s.gateway_id RETURNING * INTO s;
    END IF;
    settings := jsonb_build_object('schema', 'HH-NETWORK-SETTINGS-v1', 'version', s.version,
      'primary', s.primary_link, 'backup', s.backup, 'lte', jsonb_build_object('apn', s.lte_apn),
      'wifi', CASE WHEN s.wifi_ssid_hex IS NOT NULL THEN jsonb_build_object('ssid_hex', s.wifi_ssid_hex,
        -- encode 每 76 个字符插一个换行
        'wifi_password_sealed', replace(encode(s.wifi_password_sealed, 'base64'), E'\n', '')) END);
  END IF;
  RETURN jsonb_build_object('gateway_id', box.gateway_id, 'desired_version', s.version, 'settings', settings);
END
$$;

-- 收图服务解不开密码时调：只认还在路上的那一版，期间存了新版就不动
CREATE OR REPLACE FUNCTION farm.gateway_network_unreadable(p_gateway uuid, p_version integer) RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid;
BEGIN
  UPDATE farm.gateway_network_settings n SET status = 'FAILED', reason_code = 'PASSWORD_UNREADABLE',
    wifi_password_sealed = NULL, sealed_at = NULL, settled_at = clock_timestamp()
  WHERE n.gateway_id = p_gateway AND n.version = p_version AND n.status IN ('PENDING', 'FETCHED')
  RETURNING n.organization_id INTO org;
  IF FOUND THEN
    PERFORM farm._gateway_network_event(p_gateway, org, 'FAILED',
      jsonb_build_object('version', p_version, 'reason_code', 'PASSWORD_UNREADABLE'), NULL);
  END IF;
END
$$;

-- 密文最多放 7 天；换好的早就清了，这里剩的都是没换好的
CREATE OR REPLACE FUNCTION farm.gateway_network_purge() RETURNS integer
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  gone record;
  total integer := 0;
BEGIN
  FOR gone IN
    UPDATE farm.gateway_network_settings n SET status = 'EXPIRED', reason_code = NULL, wifi_password_sealed = NULL,
      sealed_at = NULL, settled_at = clock_timestamp()
    WHERE n.sealed_at <= clock_timestamp() - interval '7 days'
    RETURNING n.gateway_id, n.organization_id, n.version
  LOOP
    PERFORM farm._gateway_network_event(gone.gateway_id, gone.organization_id, 'EXPIRED',
      jsonb_build_object('version', gone.version), NULL);
    total := total + 1;
  END LOOP;
  RETURN total;
END
$$;

-- ── 盒子页 ───────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.gateway_network_view(p_gateway uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  org uuid := farm.company();
  s farm.gateway_network_settings%ROWTYPE;
  p farm.gateway_network_reports%ROWTYPE;
  desired jsonb;
  reported jsonb;
  capable boolean;
  utc constant text := 'YYYY-MM-DD"T"HH24:MI:SS"Z"';
BEGIN
  IF org IS NULL OR NOT EXISTS (
      SELECT 1 FROM iot.gateways g JOIN iot.stations t ON t.station_id = g.station_id
      WHERE g.gateway_id = p_gateway AND t.organization_id = org) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;

  SELECT * INTO s FROM farm.gateway_network_settings n WHERE n.gateway_id = p_gateway AND n.organization_id = org;
  IF FOUND THEN
    desired := jsonb_build_object('version', s.version, 'primary', s.primary_link, 'backup', s.backup,
      'lte_apn', s.lte_apn, 'wifi_ssid_hex', s.wifi_ssid_hex, 'via', s.via, 'status', s.status,
      'reason_code', s.reason_code, 'can_retry', farm._gateway_network_can_retry(s),
      'updated_at', to_char(s.updated_at AT TIME ZONE 'UTC', utc),
      'updated_by_name', (SELECT u.display_name FROM farm.business_users u WHERE u.user_id = s.updated_by));
  END IF;

  SELECT * INTO p FROM farm.gateway_network_reports n WHERE n.gateway_id = p_gateway AND n.organization_id = org;
  IF FOUND THEN
    reported := (p.report - ARRAY['schema', 'trying_version', 'rejected', 'switch_count', 'override'])
      || jsonb_build_object('at', to_char(p.reported_at AT TIME ZONE 'UTC', utc));
  END IF;

  -- 能力的查法照 149 的 farm.camera_ptz_box_state：当前启动轮次最新一条 hello；不看在不在线，离线也能先存
  capable := p.gateway_id IS NOT NULL
    AND EXISTS (SELECT 1 FROM iot.sensor_app_gateway_capabilities c
                WHERE c.gateway_id = p_gateway AND c.hardware = 'ED2-V1')
    AND (SELECT h.capabilities -> 'network_switch_v1' FROM (
           SELECT e.control_epoch, e.boot_nonce, e.boot_id, e.capabilities, e.received_at
           FROM iot.sensor_control_hello_events e WHERE e.gateway_id = p_gateway
           ORDER BY e.received_at DESC LIMIT 20) h
         JOIN iot.sensor_control_state st ON st.gateway_id = p_gateway AND h.control_epoch = st.control_epoch
           AND h.boot_nonce = st.current_boot_nonce AND h.boot_id = st.boot_id
         ORDER BY h.received_at DESC, h.capabilities -> 'network_switch_v1' = 'true'::jsonb DESC NULLS LAST
         LIMIT 1) = 'true'::jsonb;

  RETURN jsonb_build_object(
    'support', CASE WHEN capable THEN 'READY' ELSE 'UNSUPPORTED' END,
    'desired', desired, 'reported', reported,
    'events', coalesce((
      SELECT jsonb_agg(jsonb_build_object('event_id', e.event_id, 'at', to_char(e.at AT TIME ZONE 'UTC', utc),
                                          'kind', e.kind, 'detail', e.detail, 'actor_name', e.actor_name)
                       ORDER BY e.at DESC, e.event_id DESC)
      -- 自动换网最多占 10 条，不把“谁改过、换成没换成”挤掉
      FROM (SELECT v.event_id, v.at, v.kind, v.detail, u.display_name AS actor_name
            FROM ((SELECT * FROM farm.gateway_network_events a
                   WHERE a.gateway_id = p_gateway AND a.organization_id = org AND a.kind = 'SWITCHED'
                   ORDER BY a.at DESC, a.event_id DESC LIMIT 10)
                  UNION ALL
                  (SELECT * FROM farm.gateway_network_events a
                   WHERE a.gateway_id = p_gateway AND a.organization_id = org AND a.kind <> 'SWITCHED'
                   ORDER BY a.at DESC, a.event_id DESC LIMIT 20)) v
            LEFT JOIN farm.business_users u ON u.user_id = v.actor_id
            ORDER BY v.at DESC, v.event_id DESC LIMIT 20) e), '[]'::jsonb));
END
$$;

-- ── 后台保存 ─────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.gateway_network_save(p_gateway uuid, p_primary text, p_backup boolean, p_lte_apn text,
    p_wifi_ssid_hex text, p_sealed bytea, p_keep_password boolean, p_via text) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  org uuid := farm.company();
  who uuid := farm.actor();
  old farm.gateway_network_settings%ROWTYPE;
  box jsonb;
  mine boolean;
  same_name boolean;
  sealed bytea := p_sealed;
  since timestamptz := CASE WHEN p_sealed IS NOT NULL THEN clock_timestamp() END;
  next_version integer;
BEGIN
  IF org IS NULL OR NOT EXISTS (
      SELECT 1 FROM iot.gateways g JOIN iot.stations t ON t.station_id = g.station_id
      WHERE g.gateway_id = p_gateway AND t.organization_id = org) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF who IS NULL OR p_primary IS NULL OR p_primary NOT IN ('LTE', 'WIFI') OR p_backup IS NULL
     OR p_keep_password IS NULL OR p_via IS NULL OR p_via NOT IN ('REMOTE', 'USB')
     OR coalesce(p_lte_apn, '') !~ '^[A-Za-z0-9._-]{0,100}$'
     OR (p_primary = 'WIFI' OR p_backup) <> (p_wifi_ssid_hex IS NOT NULL)
     OR p_wifi_ssid_hex !~ '^([0-9a-f]{2}){1,32}$'
     -- 有新密码：只能是远程改、要用 WiFi、正好 384 字节，不能又说沿用旧的
     OR (p_sealed IS NOT NULL AND (octet_length(p_sealed) <> 384 OR p_via = 'USB' OR p_keep_password
                                   OR p_wifi_ssid_hex IS NULL)) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;

  -- 和盒子来取用同一把锁：取到一半存了新的，要等那次取完
  PERFORM pg_advisory_xact_lock(hashtextextended('camera-intake:' || p_gateway::text, 0));
  SELECT * INTO old FROM farm.gateway_network_settings n WHERE n.gateway_id = p_gateway FOR UPDATE;
  mine := FOUND AND old.organization_id = org;   -- 盒子转过公司的，原公司的名称和密文都不沿用
  SELECT n.report INTO box FROM farm.gateway_network_reports n
  WHERE n.gateway_id = p_gateway AND n.organization_id = org;

  IF p_wifi_ssid_hex IS NOT NULL AND p_sealed IS NULL AND p_via = 'REMOTE' THEN
    same_name := mine AND old.wifi_ssid_hex IS NOT DISTINCT FROM p_wifi_ssid_hex;
    IF same_name AND (old.status = 'EXPIRED' OR old.reason_code IN ('WIFI_AUTH_FAILED', 'WIFI_PASSWORD_MISSING',
                                                                    'PASSWORD_UNREADABLE')) THEN
      -- 上一版的密码不对、没有或已删：盒子里就算还存着同名 WiFi 的旧密码也不沿用
      RAISE EXCEPTION 'HUAI_REASON:WIFI_PASSWORD_REQUIRED';
    ELSIF p_keep_password AND same_name AND old.sealed_at > clock_timestamp() - interval '7 days' THEN
      sealed := old.wifi_password_sealed;
      since := old.sealed_at;
    ELSIF p_keep_password AND (box ->> 'wifi_ssid_hex' IS NOT DISTINCT FROM p_wifi_ssid_hex
                               OR (same_name AND old.status = 'APPLIED')) THEN
      NULL;   -- 盒子里存着这个 WiFi 的密码，沿用
    ELSE
      RAISE EXCEPTION 'HUAI_REASON:WIFI_PASSWORD_REQUIRED';
    END IF;
  END IF;

  next_version := farm._gateway_network_next_version(old.version);
  INSERT INTO farm.gateway_network_settings AS n (gateway_id, organization_id, version, primary_link, backup, lte_apn,
    wifi_ssid_hex, wifi_password_sealed, sealed_at, via, updated_by)
  VALUES (p_gateway, org, next_version, p_primary, p_backup, coalesce(p_lte_apn, ''), p_wifi_ssid_hex, sealed, since,
          p_via, who)
  ON CONFLICT (gateway_id) DO UPDATE SET organization_id = EXCLUDED.organization_id, version = EXCLUDED.version,
    primary_link = EXCLUDED.primary_link, backup = EXCLUDED.backup, lte_apn = EXCLUDED.lte_apn,
    wifi_ssid_hex = EXCLUDED.wifi_ssid_hex, wifi_password_sealed = EXCLUDED.wifi_password_sealed,
    sealed_at = EXCLUDED.sealed_at, via = EXCLUDED.via, status = 'PENDING', reason_code = NULL,
    updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at, fetched_at = NULL, settled_at = NULL;
  PERFORM farm._gateway_network_event(p_gateway, org, 'SAVED', jsonb_build_object('version', next_version,
    'primary', p_primary, 'backup', p_backup, 'wifi_ssid_hex', p_wifi_ssid_hex, 'via', p_via, 'retry', false), who);
  RETURN farm.gateway_network_view(p_gateway);
END
$$;

-- 再试一次：内容和密文不动，只换版本号（盒子不会再试它已经放弃的那一版）
CREATE OR REPLACE FUNCTION farm.gateway_network_retry(p_gateway uuid) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  org uuid := farm.company();
  who uuid := farm.actor();
  s farm.gateway_network_settings%ROWTYPE;
BEGIN
  IF org IS NULL OR NOT EXISTS (
      SELECT 1 FROM iot.gateways g JOIN iot.stations t ON t.station_id = g.station_id
      WHERE g.gateway_id = p_gateway AND t.organization_id = org) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF who IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('camera-intake:' || p_gateway::text, 0));
  SELECT * INTO s FROM farm.gateway_network_settings n
  WHERE n.gateway_id = p_gateway AND n.organization_id = org FOR UPDATE;
  IF NOT FOUND OR NOT farm._gateway_network_can_retry(s) THEN
    RAISE EXCEPTION 'HUAI_REASON:NETWORK_RETRY_UNAVAILABLE';
  END IF;
  UPDATE farm.gateway_network_settings n SET version = farm._gateway_network_next_version(n.version), status = 'PENDING', reason_code = NULL,
    updated_by = who, updated_at = clock_timestamp(), fetched_at = NULL, settled_at = NULL
  WHERE n.gateway_id = p_gateway RETURNING * INTO s;
  PERFORM farm._gateway_network_event(p_gateway, org, 'SAVED', jsonb_build_object('version', s.version,
    'primary', s.primary_link, 'backup', s.backup, 'wifi_ssid_hex', s.wifi_ssid_hex, 'via', s.via, 'retry', true), who);
  RETURN farm.gateway_network_view(p_gateway);
END
$$;

-- ── 函数属主和授权 ────────────────────────────────────────────────────────────────
DO $$
DECLARE
  f text;
BEGIN
  FOREACH f IN ARRAY ARRAY[
    '_gateway_network_enter(text,text)', '_gateway_network_is_int(jsonb,bigint,bigint)', '_gateway_network_check(jsonb)',
    '_gateway_network_event(uuid,uuid,text,jsonb,uuid)', '_gateway_network_next_version(integer)',
    '_gateway_network_can_retry(farm.gateway_network_settings)',
    'gateway_network_exchange(text,text,jsonb)', 'gateway_network_unreadable(uuid,integer)', 'gateway_network_purge()',
    'gateway_network_save(uuid,text,boolean,text,text,bytea,boolean,text)', 'gateway_network_retry(uuid)',
    'gateway_network_view(uuid)'] LOOP
    EXECUTE format('ALTER FUNCTION farm.%s OWNER TO huahai_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION farm.%s FROM PUBLIC', f);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION farm.gateway_network_exchange(text, text, jsonb), farm.gateway_network_unreadable(uuid, integer),
  farm.gateway_network_purge() TO huahai_camera_intake;
GRANT EXECUTE ON FUNCTION farm.gateway_network_save(uuid, text, boolean, text, text, bytea, boolean, text),
  farm.gateway_network_retry(uuid), farm.gateway_network_view(uuid) TO huahai_farm_runtime;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m157_contract) THEN
    RAISE EXCEPTION '157 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
