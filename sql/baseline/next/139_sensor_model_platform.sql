-- 139：探头型号全平台共用一份（设计稿 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 第 12 节）。
--   iot.sensor_template_platform      平台名单：已发布型号的原样内容，加显示名、用在哪、出厂地址、改地址型号、是否列出
--   iot.sensor_model_requests         公司“请平台加上”的登记；同公司同型号只留一条待处理的
--   admin_rpc.sensor_template_adopt   公司第一次用到平台型号时，把这一版原样复制到公司名下；不授给登录角色
--   admin_rpc.sensor_template_choices 一家公司加探头时能选的型号（平台 + 自己的，去重）；不授给登录角色
--   farm.sensor_platform_models()     农事侧读型号的显示名、用在哪、改地址型号、内容
--                                     （含已不列出的：在用的探头还要认）
--   改 16 个已有函数：取当前库的函数体，核对标记恰好出现 1 次后替换；对不上就中止，什么都不改。
--     发布型号、上传和识别说明书只剩平台超管能做；各公司已有的型号、已存的配置不动。
-- 不塞数据：平台人员要先在“探头型号”里把型号加进名单，新公司才有得选。先执行本迁移，再上新代码。可重复执行。
-- 回退：sql/baseline/next/rollback/139_sensor_model_platform_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 1. 两张表 ────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS iot.sensor_template_platform (
  template_id text NOT NULL CHECK (template_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  version bigint NOT NULL CHECK (version > 0),
  source_organization_id uuid NOT NULL REFERENCES iot.organizations (organization_id),
  manufacturer text NOT NULL,
  model_name text NOT NULL,
  hardware_revision text,
  protocol_type text NOT NULL,
  canonical_template jsonb NOT NULL,
  template_hash character(64) NOT NULL,
  evidence_snapshot jsonb NOT NULL,
  sample_frames_snapshot jsonb NOT NULL,
  source_draft_id uuid NOT NULL REFERENCES iot.sensor_template_drafts (draft_id),
  published_by uuid NOT NULL REFERENCES iam.admin_users (user_id),
  published_at timestamptz NOT NULL,
  display_name text NOT NULL CHECK (btrim(display_name) <> '' AND char_length(display_name) <= 64),
  use_kind text NOT NULL CHECK (use_kind IN ('WATER', 'SOIL', 'WEATHER')),
  factory_address integer CHECK (factory_address BETWEEN 1 AND 247),
  address_profile text CHECK (address_profile IN
    ('LD758C_ID_0064_V1', 'LD764C_ID_0064_V2', 'SOIL5_ID_07D0_V1', 'HK_TH_ID_000A_V1')),
  status text NOT NULL DEFAULT 'LISTED' CHECK (status IN ('LISTED', 'HIDDEN')),
  version_lock bigint NOT NULL DEFAULT 1,
  updated_by uuid NOT NULL REFERENCES iam.admin_users (user_id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (template_id, version)
);
CREATE TABLE IF NOT EXISTS iot.sensor_model_requests (
  request_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES iot.organizations (organization_id),
  requested_by uuid NOT NULL REFERENCES iam.admin_users (user_id),
  manufacturer text NOT NULL DEFAULT '' CHECK (char_length(manufacturer) <= 128),
  model_name text NOT NULL CHECK (btrim(model_name) <> '' AND char_length(model_name) <= 128),
  note text NOT NULL DEFAULT '' CHECK (char_length(note) <= 500),
  status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'DONE', 'REJECTED')),
  created_at timestamptz NOT NULL DEFAULT now(),
  handled_by uuid REFERENCES iam.admin_users (user_id),
  handled_at timestamptz,
  template_id text,
  template_version bigint,
  FOREIGN KEY (template_id, template_version) REFERENCES iot.sensor_template_platform (template_id, version),
  CHECK ((status = 'OPEN') = (handled_by IS NULL) AND (handled_by IS NULL) = (handled_at IS NULL)),
  CHECK ((status = 'DONE') = (template_id IS NOT NULL) AND (template_id IS NULL) = (template_version IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS sensor_model_requests_one_open ON iot.sensor_model_requests
  (organization_id, lower(manufacturer), lower(model_name)) WHERE status = 'OPEN';

ALTER TABLE iot.sensor_template_platform OWNER TO huahai_owner;
ALTER TABLE iot.sensor_model_requests OWNER TO huahai_owner;
ALTER TABLE iot.sensor_template_platform ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_model_requests ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE iot.sensor_template_platform, iot.sensor_model_requests FROM PUBLIC;
GRANT SELECT ON TABLE iot.sensor_template_platform
  TO huahai_admin_data_rpc_owner, huahai_farm_iot_read_owner, huahai_admin_rpc_owner;
GRANT INSERT ON TABLE iot.sensor_template_platform TO huahai_admin_rpc_owner;
GRANT UPDATE (display_name, use_kind, factory_address, address_profile, status, version_lock, updated_by, updated_at)
  ON TABLE iot.sensor_template_platform TO huahai_admin_rpc_owner;
GRANT SELECT, INSERT ON TABLE iot.sensor_model_requests TO huahai_admin_rpc_owner;
GRANT UPDATE (status, handled_by, handled_at, template_id, template_version)
  ON TABLE iot.sensor_model_requests TO huahai_admin_rpc_owner;
DROP POLICY IF EXISTS sensor_template_platform_read ON iot.sensor_template_platform;
CREATE POLICY sensor_template_platform_read ON iot.sensor_template_platform
  FOR SELECT TO huahai_admin_data_rpc_owner, huahai_farm_iot_read_owner USING (true);
DROP POLICY IF EXISTS sensor_template_platform_manage ON iot.sensor_template_platform;
CREATE POLICY sensor_template_platform_manage ON iot.sensor_template_platform
  TO huahai_admin_rpc_owner USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS sensor_model_requests_manage ON iot.sensor_model_requests;
CREATE POLICY sensor_model_requests_manage ON iot.sensor_model_requests
  TO huahai_admin_rpc_owner USING (true) WITH CHECK (true);

CREATE OR REPLACE FUNCTION iot.sensor_template_platform_guard() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO 'pg_catalog' AS $$
DECLARE editable constant text[] := ARRAY['display_name', 'use_kind', 'factory_address', 'address_profile',
  'status', 'version_lock', 'updated_by', 'updated_at'];
BEGIN
  -- 各公司名下的副本要和名单一模一样，名单里的型号内容改了就全对不上
  IF TG_OP = 'DELETE' OR to_jsonb(NEW) - editable IS DISTINCT FROM to_jsonb(OLD) - editable THEN
    RAISE EXCEPTION 'SENSOR_TEMPLATE_PLATFORM_IMMUTABLE' USING ERRCODE = '55000'; END IF;
  RETURN NEW;
END $$;
ALTER FUNCTION iot.sensor_template_platform_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.sensor_template_platform_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS sensor_template_platform_guard ON iot.sensor_template_platform;
CREATE TRIGGER sensor_template_platform_guard BEFORE UPDATE OR DELETE ON iot.sensor_template_platform
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_template_platform_guard();

-- ── 2. 农事侧和跨公司的只读函数 ───────────────────────────────────────────────────
-- 带上内容：公司可能有编号、版本都相同但内容不同的型号，只比编号会把改地址的方式给错
DROP FUNCTION IF EXISTS farm.sensor_platform_models();  -- 返回的列变过，装过本文件旧稿的库不能直接替换
CREATE FUNCTION farm.sensor_platform_models()
RETURNS TABLE(template_id text, version bigint, display_name text, use_kind text, address_profile text,
  canonical_template jsonb)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT p.template_id, p.version, p.display_name, p.use_kind, p.address_profile, p.canonical_template
  FROM iot.sensor_template_platform p
$$;
ALTER FUNCTION farm.sensor_platform_models() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_platform_models() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.sensor_platform_models() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.sensor_template_source(p_organization uuid, p_template text, p_version bigint)
RETURNS SETOF iot.sensor_template_versions
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT v.* FROM iot.sensor_template_versions v
  WHERE v.organization_id = p_organization AND v.template_id = p_template AND v.version = p_version
$$;
ALTER FUNCTION farm.sensor_template_source(uuid, text, bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_template_source(uuid, text, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.sensor_template_source(uuid, text, bigint) TO huahai_admin_rpc_owner;

-- 在用几只：没报废的盒子，按最新一版设置里开着的探头数
CREATE OR REPLACE FUNCTION farm.sensor_template_usage()
RETURNS TABLE(template_id text, version bigint, in_use bigint)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT d.value #>> '{template,template_id}', (d.value #>> '{template,version}')::bigint, count(*)
  FROM iot.sensor_configuration_state s
  JOIN iot.gateways g ON g.gateway_id = s.gateway_id AND g.auth_status <> 'REVOKED'
  JOIN iot.sensor_configuration_versions c ON c.gateway_id = s.gateway_id AND c.revision = s.desired_revision
  CROSS JOIN LATERAL jsonb_array_elements(c.canonical_payload::jsonb -> 'devices') d
  WHERE d.value -> 'enabled' IS DISTINCT FROM 'false'::jsonb AND EXISTS (  -- 通道全关也算停用
    SELECT 1 FROM jsonb_array_elements(d.value -> 'channels') c
    WHERE c.value -> 'enabled' IS DISTINCT FROM 'false'::jsonb)
  GROUP BY 1, 2
$$;
ALTER FUNCTION farm.sensor_template_usage() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_template_usage() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.sensor_template_usage() TO huahai_admin_rpc_owner;

-- ── 3. 复制到公司名下、公司能选的型号 ──────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_adopt(org uuid, devices jsonb) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE item record; stored jsonb;
BEGIN
  FOR item IN SELECT DISTINCT d.value -> 'template' AS body, d.value #>> '{template,template_id}' AS id,
      (d.value #>> '{template,version}')::bigint AS version
    FROM jsonb_array_elements(coalesce(devices, '[]')) d ORDER BY 2, 3
  LOOP
    SELECT v.canonical_template INTO stored FROM iot.sensor_template_versions v
      WHERE v.organization_id = org AND v.template_id = item.id AND v.version = item.version;
    IF NOT FOUND THEN
      INSERT INTO iot.sensor_template_versions (organization_id, template_id, version, manufacturer, model_name,
        hardware_revision, protocol_type, canonical_template, template_hash, evidence_snapshot,
        sample_frames_snapshot, source_draft_id, published_by, published_at)
      SELECT org, p.template_id, p.version, p.manufacturer, p.model_name, p.hardware_revision, p.protocol_type,
        p.canonical_template, p.template_hash, p.evidence_snapshot, p.sample_frames_snapshot, p.source_draft_id,
        p.published_by, p.published_at
      FROM iot.sensor_template_platform p
      WHERE p.template_id = item.id AND p.version = item.version AND p.status = 'LISTED'
        AND p.canonical_template = item.body
      ON CONFLICT DO NOTHING;
      -- 别人刚好同时复制了：以库里那行为准再比一次
      SELECT v.canonical_template INTO stored FROM iot.sensor_template_versions v
        WHERE v.organization_id = org AND v.template_id = item.id AND v.version = item.version;
      IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_NOT_PUBLISHED'; END IF;
    END IF;
    IF stored IS DISTINCT FROM item.body THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_PLATFORM_CONFLICT'; END IF;
  END LOOP;
END $$;
ALTER FUNCTION admin_rpc.sensor_template_adopt(uuid, jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_adopt(uuid, jsonb) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_choices(org uuid)
RETURNS TABLE(template_id text, version bigint, manufacturer text, model_name text, canonical_template jsonb,
  display_name text, use_kind text, factory_address integer, address_profile text, platform boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  -- 平台已不列出、又是从平台复制来的：不再让选。公司自己发布的同内容型号照列。已存的设置和已建的任务不查这里，照常能用
  -- 厂家用名单里的：公司那份发布时可能没填，加到名单时才填上
  WITH own AS (SELECT v.template_id, v.version, v.model_name, v.canonical_template, v.template_hash, coalesce(
      (SELECT p.manufacturer FROM iot.sensor_template_platform p WHERE p.template_id = v.template_id
        AND p.version = v.version AND p.canonical_template = v.canonical_template), v.manufacturer) AS manufacturer
    FROM iot.sensor_template_versions v WHERE v.organization_id = org AND NOT EXISTS (
    SELECT 1 FROM iot.sensor_template_platform p
    WHERE p.template_id = v.template_id AND p.version = v.version AND p.status = 'HIDDEN'
      AND p.source_draft_id = v.source_draft_id AND p.source_organization_id <> org)),
  -- 编号版本相同、内容不同的平台型号选了必报错，所以藏起来，列公司自己的
  shared AS (SELECT * FROM iot.sensor_template_platform p WHERE p.status = 'LISTED' AND NOT EXISTS (
    SELECT 1 FROM own o WHERE o.template_id = p.template_id AND o.version = p.version
      AND (o.template_hash <> p.template_hash OR o.canonical_template <> p.canonical_template)))
  SELECT s.template_id, s.version, s.manufacturer, s.model_name, s.canonical_template,
    s.display_name, s.use_kind, s.factory_address, s.address_profile, true
  FROM shared s
  UNION ALL
  SELECT o.template_id, o.version, o.manufacturer, o.model_name, o.canonical_template,
    o.model_name, NULL, NULL, NULL, false
  FROM own o WHERE NOT EXISTS (SELECT 1 FROM shared s
    WHERE (s.template_id = o.template_id AND s.version = o.version)
      OR (lower(btrim(s.manufacturer)) = lower(btrim(o.manufacturer))
        AND lower(btrim(s.model_name)) = lower(btrim(o.model_name))))
$$;
ALTER FUNCTION admin_rpc.sensor_template_choices(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_choices(uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.is_platform_admin(actor uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS (
    SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
    WHERE ur.user_id = actor AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
$$;
ALTER FUNCTION admin_rpc.is_platform_admin(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.is_platform_admin(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.is_platform_admin(uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.require_platform_admin(actor uuid) RETURNS void
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
BEGIN
  IF NOT admin_rpc.is_platform_admin(actor) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
END $$;
ALTER FUNCTION admin_rpc.require_platform_admin(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.require_platform_admin(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.require_platform_admin(uuid) TO huahai_admin_data_rpc_owner;

-- ── 4. 平台名单：看、加、改 ─────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_platform_items(p_template text, p_version bigint) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'template_id', p.template_id, 'version', p.version, 'manufacturer', p.manufacturer,
    'model_name', p.model_name, 'hardware_revision', p.hardware_revision, 'template', p.canonical_template,
    'display_name', p.display_name, 'use_kind', p.use_kind, 'factory_address', p.factory_address,
    'address_profile', p.address_profile, 'status', p.status, 'version_lock', p.version_lock,
    'source_organization', jsonb_build_object('id', o.organization_id, 'name', o.name),
    'in_use', coalesce(u.in_use, 0), 'published_at', p.published_at, 'updated_at', p.updated_at)
    ORDER BY p.use_kind, p.display_name, p.template_id, p.version DESC), '[]'::jsonb)
  FROM iot.sensor_template_platform p
  JOIN iot.organizations o ON o.organization_id = p.source_organization_id
  LEFT JOIN farm.sensor_template_usage() u ON u.template_id = p.template_id AND u.version = p.version
  WHERE (p_template IS NULL OR p.template_id = p_template) AND (p_version IS NULL OR p.version = p_version)
$$;
ALTER FUNCTION admin_rpc.sensor_template_platform_items(text, bigint) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_platform_items(text, bigint) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_platform_list() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object('items', admin_rpc.sensor_template_platform_items(NULL, NULL));
END $$;
ALTER FUNCTION admin_rpc.sensor_template_platform_list() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_platform_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_template_platform_list() TO huahai_admin_login;

-- p_manufacturer：这版发布时没填厂家的，加进来时当场填；填过的用原来的
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_platform_put(uuid, text, bigint, jsonb, jsonb);  -- 本文件旧稿的写法
CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_platform_put(p_organization uuid, p_template text,
    p_version bigint, p_manufacturer text, p_meta jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  route constant text := 'sensor.model.platform.put';
  actor uuid; key_hash character(64); cached jsonb; result jsonb;
  source iot.sensor_template_versions%ROWTYPE; stored iot.sensor_template_platform%ROWTYPE;
BEGIN
  actor := admin_rpc.role_settings_actor();
  key_hash := admin_rpc.insurer_command_key(route, command_value);
  cached := admin_rpc.begin_idempotent_write(actor, route, key_hash, encode(public.digest(jsonb_build_object(
    'organization', p_organization, 'template', p_template, 'version', p_version,
    'manufacturer', p_manufacturer, 'meta', p_meta)::text,
    'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;
  SELECT * INTO source FROM farm.sensor_template_source(p_organization, p_template, p_version);
  IF source.template_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF btrim(source.manufacturer) IN ('', '待人工确认') THEN source.manufacturer := btrim(p_manufacturer); END IF;
  IF coalesce(source.manufacturer, '') IN ('', '待人工确认') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  INSERT INTO iot.sensor_template_platform (template_id, version, source_organization_id, manufacturer, model_name,
    hardware_revision, protocol_type, canonical_template, template_hash, evidence_snapshot, sample_frames_snapshot,
    source_draft_id, published_by, published_at, display_name, use_kind, factory_address, address_profile, updated_by)
  VALUES (source.template_id, source.version, source.organization_id, source.manufacturer, source.model_name,
    source.hardware_revision, source.protocol_type, source.canonical_template, source.template_hash,
    source.evidence_snapshot, source.sample_frames_snapshot, source.source_draft_id, source.published_by,
    source.published_at, btrim(p_meta ->> 'display_name'), p_meta ->> 'use_kind',
    (p_meta ->> 'factory_address')::integer, p_meta ->> 'address_profile', actor)
  ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN
    SELECT * INTO stored FROM iot.sensor_template_platform p
      WHERE p.template_id = p_template AND p.version = p_version;
    IF stored.canonical_template IS DISTINCT FROM source.canonical_template THEN
      RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_PLATFORM_CONFLICT'; END IF;
    RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_CONFLICT';
  END IF;
  result := admin_rpc.sensor_template_platform_items(p_template, p_version) -> 0;
  PERFORM admin_rpc.write_success_audit(actor, jsonb_build_object('route_key', route,
    'idempotency_key_hash', key_hash, 'audit_event', command_value -> 'audit_event'),
    'sensor_template_platform', p_template || ':' || p_version, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, route, key_hash, result);
  RETURN result;
END $$;
ALTER FUNCTION admin_rpc.sensor_template_platform_put(uuid, text, bigint, text, jsonb, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_platform_put(uuid, text, bigint, text, jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_template_platform_put(uuid, text, bigint, text, jsonb, jsonb) TO huahai_admin_login;

-- p_patch 只带要改的项；带 null 就是清空（出厂地址、改地址型号）
CREATE OR REPLACE FUNCTION admin_rpc.sensor_template_platform_edit(p_template text, p_version bigint,
    p_patch jsonb, p_version_lock bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  route constant text := 'sensor.model.platform.edit';
  actor uuid; key_hash character(64); cached jsonb; before_value jsonb; result jsonb; current_lock bigint;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF jsonb_typeof(p_patch) IS DISTINCT FROM 'object' OR p_patch = '{}' OR p_version_lock IS NULL OR p_patch
     - ARRAY['display_name', 'use_kind', 'factory_address', 'address_profile', 'status'] <> '{}' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key(route, command_value);
  cached := admin_rpc.begin_idempotent_write(actor, route, key_hash, encode(public.digest(jsonb_build_object(
    'template', p_template, 'version', p_version, 'patch', p_patch, 'version_lock', p_version_lock)::text,
    'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;
  SELECT p.version_lock INTO current_lock FROM iot.sensor_template_platform p
    WHERE p.template_id = p_template AND p.version = p_version FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF current_lock <> p_version_lock THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  before_value := admin_rpc.sensor_template_platform_items(p_template, p_version) -> 0;
  UPDATE iot.sensor_template_platform p SET
    display_name = CASE WHEN p_patch ? 'display_name' THEN btrim(p_patch ->> 'display_name') ELSE p.display_name END,
    use_kind = CASE WHEN p_patch ? 'use_kind' THEN p_patch ->> 'use_kind' ELSE p.use_kind END,
    factory_address = CASE WHEN p_patch ? 'factory_address' THEN (p_patch ->> 'factory_address')::integer
      ELSE p.factory_address END,
    address_profile = CASE WHEN p_patch ? 'address_profile' THEN p_patch ->> 'address_profile'
      ELSE p.address_profile END,
    status = CASE WHEN p_patch ? 'status' THEN p_patch ->> 'status' ELSE p.status END,
    version_lock = p.version_lock + 1, updated_by = actor, updated_at = now()
  WHERE p.template_id = p_template AND p.version = p_version;
  result := admin_rpc.sensor_template_platform_items(p_template, p_version) -> 0;
  PERFORM admin_rpc.write_success_audit(actor, jsonb_build_object('route_key', route,
    'idempotency_key_hash', key_hash, 'audit_event', command_value -> 'audit_event'),
    'sensor_template_platform', p_template || ':' || p_version, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, route, key_hash, result);
  RETURN result;
END $$;
ALTER FUNCTION admin_rpc.sensor_template_platform_edit(text, bigint, jsonb, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_platform_edit(text, bigint, jsonb, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_template_platform_edit(text, bigint, jsonb, bigint, jsonb) TO huahai_admin_login;

-- ── 5. 公司提登记、平台处理 ─────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.sensor_model_request_json(p_request iot.sensor_model_requests) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT jsonb_build_object('request_id', p_request.request_id,
    'organization', (SELECT jsonb_build_object('id', o.organization_id, 'name', o.name) FROM iot.organizations o
      WHERE o.organization_id = p_request.organization_id),
    'requested_by_name', (SELECT a.display_name FROM iam.admin_users a WHERE a.user_id = p_request.requested_by),
    'manufacturer', p_request.manufacturer, 'model_name', p_request.model_name, 'note', p_request.note,
    'status', p_request.status, 'created_at', p_request.created_at, 'handled_at', p_request.handled_at,
    'template_id', p_request.template_id, 'template_version', p_request.template_version)
$$;
ALTER FUNCTION admin_rpc.sensor_model_request_json(iot.sensor_model_requests) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_model_request_json(iot.sensor_model_requests) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_model_request_create(p_organization uuid, p_manufacturer text,
    p_model text, p_note text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  route constant text := 'sensor.model.request.create';
  actor uuid; key_hash character(64); cached jsonb; item iot.sensor_model_requests%ROWTYPE; result jsonb;
  v_manufacturer text := btrim(coalesce(p_manufacturer, '')); v_model text := btrim(coalesce(p_model, ''));
  v_note text := btrim(coalesce(p_note, ''));
BEGIN
  actor := iam.require_capability('sensor.create');
  IF p_organization IS NULL OR NOT iam.capability_allows(p_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_model = '' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key(route, command_value);
  cached := admin_rpc.begin_idempotent_write(actor, route, key_hash, encode(public.digest(jsonb_build_object(
    'organization', p_organization, 'manufacturer', v_manufacturer, 'model', v_model, 'note', v_note)::text,
    'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;
  INSERT INTO iot.sensor_model_requests (organization_id, requested_by, manufacturer, model_name, note)
  VALUES (p_organization, actor, v_manufacturer, v_model, v_note) ON CONFLICT DO NOTHING RETURNING * INTO item;
  IF item.request_id IS NULL THEN  -- 同公司已经提过、还没处理：给回那一条
    SELECT * INTO item FROM iot.sensor_model_requests r WHERE r.organization_id = p_organization
      AND lower(r.manufacturer) = lower(v_manufacturer) AND lower(r.model_name) = lower(v_model)
      AND r.status = 'OPEN';
  END IF;
  -- 不给提登记人的姓名：给回的可能是别人提的，公司里只管几口塘的人也能提、能看
  result := admin_rpc.sensor_model_request_json(item) - 'requested_by_name';
  PERFORM admin_rpc.write_success_audit(actor, jsonb_build_object('route_key', route,
    'idempotency_key_hash', key_hash, 'audit_event', command_value -> 'audit_event'
      || jsonb_build_object('organization_id', p_organization)),
    'sensor_model_request', item.request_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, route, key_hash, result);
  RETURN result;
END $$;
ALTER FUNCTION admin_rpc.sensor_model_request_create(uuid, text, text, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_model_request_create(uuid, text, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_model_request_create(uuid, text, text, text, jsonb) TO huahai_admin_login;

-- 公司看自己的
CREATE OR REPLACE FUNCTION admin_rpc.sensor_model_request_list_company(p_organization uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
BEGIN
  PERFORM iam.require_capability('sensor.read');
  IF p_organization IS NULL OR NOT iam.capability_allows(p_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.sensor_model_request_json(r) - 'requested_by_name' ORDER BY r.created_at DESC, r.request_id)
    FROM iot.sensor_model_requests r WHERE r.organization_id = p_organization), '[]'::jsonb));
END $$;
ALTER FUNCTION admin_rpc.sensor_model_request_list_company(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_model_request_list_company(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_model_request_list_company(uuid) TO huahai_admin_login;

-- 平台看全部
CREATE OR REPLACE FUNCTION admin_rpc.sensor_model_request_list(p_status text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.sensor_model_request_json(r) ORDER BY r.created_at DESC, r.request_id)
    FROM iot.sensor_model_requests r WHERE p_status IS NULL OR r.status = p_status), '[]'::jsonb));
END $$;
ALTER FUNCTION admin_rpc.sensor_model_request_list(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_model_request_list(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_model_request_list(text) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_model_request_handle(p_request uuid, p_status text,
    p_template text, p_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  route constant text := 'sensor.model.request.handle';
  actor uuid; key_hash character(64); cached jsonb; item iot.sensor_model_requests%ROWTYPE;
  before_value jsonb; result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_status IS NULL OR p_status NOT IN ('DONE', 'REJECTED')
     OR (p_status = 'DONE') <> (p_template IS NOT NULL) OR (p_template IS NULL) <> (p_version IS NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key(route, command_value);
  cached := admin_rpc.begin_idempotent_write(actor, route, key_hash, encode(public.digest(jsonb_build_object(
    'request', p_request, 'status', p_status, 'template', p_template, 'version', p_version)::text,
    'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;
  SELECT * INTO item FROM iot.sensor_model_requests r WHERE r.request_id = p_request FOR UPDATE;
  IF NOT FOUND OR p_template IS NOT NULL AND NOT EXISTS (SELECT 1 FROM iot.sensor_template_platform p
      WHERE p.template_id = p_template AND p.version = p_version) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.status <> 'OPEN' THEN RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;
  before_value := admin_rpc.sensor_model_request_json(item);
  UPDATE iot.sensor_model_requests r SET status = p_status, handled_by = actor, handled_at = now(),
    template_id = p_template, template_version = p_version WHERE r.request_id = p_request RETURNING * INTO item;
  result := admin_rpc.sensor_model_request_json(item);
  PERFORM admin_rpc.write_success_audit(actor, jsonb_build_object('route_key', route,
    'idempotency_key_hash', key_hash, 'audit_event', command_value -> 'audit_event'
      || jsonb_build_object('organization_id', item.organization_id)),
    'sensor_model_request', p_request::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, route, key_hash, result);
  RETURN result;
END $$;
ALTER FUNCTION admin_rpc.sensor_model_request_handle(uuid, text, text, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_model_request_handle(uuid, text, text, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_model_request_handle(uuid, text, text, bigint, jsonb) TO huahai_admin_login;

-- ── 6. 接到已有函数上 ─────────────────────────────────────────────────────────
DO $patch$
DECLARE
 guard_old constant text := $old$actor := iam.require_capability('sensor.update');$old$;
 guard_new constant text := guard_old || $new$
  PERFORM admin_rpc.require_platform_admin(actor);$new$;
 edits constant text[][] := ARRAY[
  ['admin_rpc.sensor_template_draft_create(jsonb,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_template_draft_update(uuid,bigint,jsonb,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_template_draft_discard(uuid,bigint,boolean,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_template_draft_publish(uuid,bigint,boolean,jsonb,text,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_document_upload(jsonb,bytea,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_document_batch_create(jsonb,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_document_batch_extraction_enqueue(uuid,bigint,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_extraction_enqueue(uuid,bigint,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_extraction_enqueue_profiled(uuid,bigint,text,text,uuid,text,text,text)', guard_old, guard_new],
  ['admin_rpc.sensor_template_validate(uuid,text,bigint,jsonb,text)',
$old$  IF NOT FOUND THEN RETURN false; END IF;
  RETURN stored.template_hash = candidate_digest
     AND stored.canonical_template = candidate;$old$,
$new$  IF stored.template_hash = candidate_digest AND stored.canonical_template = candidate THEN RETURN true; END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.sensor_template_platform p
      WHERE p.template_id = target_template AND p.version = target_version AND p.status = 'LISTED'
        AND p.template_hash = candidate_digest AND p.canonical_template = candidate) THEN RETURN false; END IF;
  IF stored.template_id IS NOT NULL THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_PLATFORM_CONFLICT'; END IF;
  RETURN true;$new$],
  ['admin_rpc.sensor_configuration_save_pond_core_097(uuid,bigint,text,text,text,text,uuid)',
$old$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
$old$,
$new$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
 PERFORM admin_rpc.sensor_template_adopt((farm.pond_configuration_identity(target,
  current_setting('huai.pond_config_unit',true)::uuid)->>'organization_id')::uuid,body->'devices');
$new$],
  -- 不带塘号的旧保存入口：核对函数放行了平台型号，这里也要复制
  ['admin_rpc.sensor_configuration_save_pre_collection_066(uuid,bigint,text,text,text,text,uuid)',
$old$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
$old$,
$new$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
 PERFORM admin_rpc.sensor_template_adopt(
  (SELECT s.organization_id FROM iot.stations s WHERE s.station_id=gateway.station_id),body->'devices');
$new$],
  ['admin_rpc.sensor_initial_create(jsonb,text,text,uuid)',
$old$ SELECT * INTO template_value FROM iot.sensor_template_versions WHERE$old$,
$new$ IF NOT EXISTS(SELECT 1 FROM iot.sensor_template_versions v WHERE v.organization_id=(identity->>'organization_id')::uuid
  AND v.template_id=body->>'template_id' AND v.version=(body->>'template_version')::bigint) THEN
  PERFORM admin_rpc.sensor_template_adopt((identity->>'organization_id')::uuid,
   (SELECT jsonb_agg(jsonb_build_object('template',p.canonical_template)) FROM iot.sensor_template_platform p
    WHERE p.template_id=body->>'template_id' AND p.version=(body->>'template_version')::bigint AND p.status='LISTED'));
 END IF;
 SELECT * INTO template_value FROM iot.sensor_template_versions WHERE$new$],
  ['admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
$old$'manufacturer',v.manufacturer,$old$,
$new$'manufacturer',v.manufacturer,'display_name',v.display_name,
  'use_kind',v.use_kind,'factory_address',v.factory_address,'address_profile',v.address_profile,'platform',v.platform,$new$],
  ['admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
$old$FROM iot.sensor_template_versions WHERE organization_id=(identity->>'organization_id')::uuid ORDER BY$old$,
$new$FROM admin_rpc.sensor_template_choices((identity->>'organization_id')::uuid) ORDER BY$new$],
  -- 从别家复制来的型号：证据和样例里有对方的盒子编号、现场原始帧，只给平台人员看
  ['admin_rpc.sensor_template_version_json(uuid,text,bigint)',
$old$    'published_at', version_row.published_at
  )
$old$,
$new$    'published_at', version_row.published_at
  ) - CASE WHEN EXISTS (SELECT 1 FROM iot.sensor_template_platform p
      WHERE p.template_id = version_row.template_id AND p.version = version_row.version
        AND p.source_draft_id = version_row.source_draft_id
        AND p.source_organization_id <> version_row.organization_id)
    AND NOT admin_rpc.is_platform_admin(iam.require_capability('sensor.read'))
    THEN ARRAY['evidence', 'sample_frames', 'source_draft_id', 'published_by'] ELSE ARRAY[]::text[] END
$new$],
  ['admin_rpc.sensor_template_catalog_summary(uuid)',
$old$        'organization_id', organization_id,
        'manufacturer', manufacturer,
        'model_name', model_name,
        'template', canonical_template
      ) ORDER BY template_id, version DESC)
      FROM iot.sensor_template_versions
      WHERE organization_id = target_organization
$old$,
$new$        'organization_id', target_organization,
        'manufacturer', manufacturer,
        'model_name', model_name,
        'template', canonical_template,
        'display_name', display_name, 'use_kind', use_kind, 'factory_address', factory_address,
        'address_profile', address_profile, 'platform', platform
      ) ORDER BY template_id, version DESC)
      FROM admin_rpc.sensor_template_choices(target_organization)
$new$],
  -- 同一份说明书常有好几份没核对完的草稿，要靠时间挑
  ['admin_rpc.sensor_template_catalog_summary(uuid)',
$old$        'status', status
      ) ORDER BY created_at DESC, draft_id)
$old$,
$new$        'status', status, 'created_at', created_at
      ) ORDER BY created_at DESC, draft_id)
$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '139 被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过（有几处新文里包含原文）
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '139 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;
COMMIT;
