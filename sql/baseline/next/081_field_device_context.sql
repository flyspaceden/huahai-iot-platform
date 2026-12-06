-- 081：地块底座第 2 期——平台作物清单、地块档案表、设备登记放开到地块
--   （计划 docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md Task 1 与“数据约定 A”的 081 部分；
--   作物部分按补充 docs/plans/INSURER_FIELD_CROPS_ADDENDUM_20261205.md“A'. 数据库”，覆盖原“五选一、other 手填”）。
--
--   作物清单（全平台共用一份，不按公司隔离，不开行级安全；属主 huahai_owner，REVOKE PUBLIC）：
--   farm.crops                       crop_code text PK（^[a-z][a-z0-9_]{1,39}$；后台新加的由数据库生成 c_ + 12 位
--                                    小写十六进制）；name 去空格后 1–20 字，btrim(name) 唯一；builtin 默认 false；
--                                    status ACTIVE / DISABLED；sort_order 默认 100；version、建改人和时间照 farm.insurers。
--                                    种子：内置四种 lychee 荔枝 / longan 龙眼 / cherry_tomato 圣女果 / agarwood 沉香
--                                    （builtin=true，sort_order 10/20/30/40；已有则不动）。
--                                    触发器 crops_guard（函数 farm.crops_guard()）：内置的不能改名、不能删
--                                    （HUAI_REASON:CROP_BUILTIN）；crop_code、builtin 建好后不能改（HUAI_REASON:CROP_IMMUTABLE）。
--                                    授 huahai_farm_runtime：只有 SELECT；写只能经下面的 admin_rpc.crop_* 函数。
--                                    授 huahai_admin_rpc_owner：SELECT、DELETE，INSERT / UPDATE 只给需要的列。
--
--   新表（farm 模式，属主 huahai_owner；行级安全、属主、授权照 farm.unit_profile_revisions 这一类公司内表：
--   REVOKE PUBLIC，开启并强制行级安全，策略 company_boundary = organization_id = farm.company()）：
--   farm.field_profiles              一个地块一行：PK(organization_id, unit_id)，外键 → farm.production_units；
--                                    crop_code → farm.crops(crop_code)（ON DELETE RESTRICT：有地块在用的作物删不掉），
--                                    名字一律从 farm.crops 取（没有 crop_name 列）；
--                                    soil_texture 可空，∈ SAND / LOAM / CLAY；
--                                    field_capacity_pct numeric(5,2) 可空，(0, 100]（按体积含水率填）；
--                                    version 从 1 起；updated_by → farm.business_users；updated_at。
--                                    触发器 field_profiles_require_field（函数 farm.field_profiles_require_field()）：
--                                    单元不是 FIELD 时拒绝写入（HUAI_REASON:FIELD_PROFILE_UNIT_NOT_FIELD）。
--                                    授 huahai_farm_runtime：SELECT / INSERT / UPDATE。
--                                    后台函数属主 huahai_admin_rpc_owner 不能直接读这张表；作物管理页的“几个地块在用”
--                                    经下面的 farm.crop_field_counts() 取（所有公司合计，只给数字）。
--   farm.field_profile_events        修改记录，只追加（farm.reject_history_mutation）：event_id bigserial、organization_id、
--                                    unit_id、version、before_value（第一次填写为空）、after_value、actor、created_at；
--                                    UNIQUE(organization_id, unit_id, version)。授 huahai_farm_runtime：SELECT / INSERT、
--                                    序列 USAGE。before_value / after_value 由程序记 crop_code 和当时的 crop_name。
--
--   平台作物管理函数（照 070 的 admin_rpc.insurer_*：属主 huahai_admin_rpc_owner，SECURITY DEFINER，
--   search_path=pg_catalog，全限定名，REVOKE PUBLIC，只授 huahai_admin_login；开头
--   actor := admin_rpc.role_settings_actor()，非平台超管 ROLE_FORBIDDEN）：
--   admin_rpc.crop_list()                                    {items:[{crop_code,name,builtin,status,sort_order,version,
--                                                            field_count}]}，按 sort_order, name
--   admin_rpc.crop_create(name, command)                     重名 CROP_NAME_TAKEN；名字去空格后 1–20 字
--   admin_rpc.crop_update(crop_code, patch, expected_version, command)
--                                                            patch 只允许 name / status / sort_order；内置改名
--                                                            CROP_BUILTIN；版本不对 VERSION_CONFLICT；重名 CROP_NAME_TAKEN
--   admin_rpc.crop_delete(crop_code, expected_version, command)
--                                                            内置 CROP_BUILTIN；有地块在用 CROP_IN_USE
--   内部计数（照 016 farm.role_member_counts / 070 farm.insurer_grant_unit_rows：属主 huahai_owner，SECURITY DEFINER，
--     search_path=pg_catalog，REVOKE PUBLIC，只授 EXECUTE 给 huahai_admin_rpc_owner）：
--     farm.crop_field_counts() → TABLE(crop_code, field_count)：每种作物的地块档案数（所有公司合计）。
--   内部（不授任何运行角色）：admin_rpc.crop_json(crop_code)（单行返回形状）、
--     admin_rpc.crop_write_audit(...)（同 070 admin_rpc.insurer_write_audit，只是对象编号是作物编码文本）。
--   幂等与审计同 070：admin_rpc.insurer_command_key（command_id → sha256('<route_key>:'||command_id)，否则
--   idempotency_key_hash）+ begin_idempotent_write / finish_idempotent_write，同一操作编号重放第一次结果、换了内容
--   IDEMPOTENCY_KEY_REUSED；审计 admin_rpc.write_success_audit，route_key crop.create / crop.update / crop.delete，
--   object_type crop，带前后值。
--
--   放开设备登记总闸（函数名不改）：
--   farm.pond_admin_unit(uuid, uuid)                 u.unit_type='POND' → u.unit_type IN ('POND','FIELD')；
--                                                    返回多一个 'unit_type'
--   admin_rpc.pond_options(uuid, text)               同上的条件；每一项取自 pond_admin_unit，自然带上 unit_type
--   farm.pond_point_options(uuid, timestamptz)       同上的条件
--   farm.pond_gateway_relations(uuid, timestamptz)   同上的条件
--   四个函数逐字继承基线快照 sql/baseline/live_schema_before_20261114.sql 的现行定义（:10642、:24416、:24616、:24879），
--   只改上面写明的几处。已核对：这四个函数在 077 之后没有被重定义过（sql/baseline/next/ 里没有任何迁移重定义它们，
--   078–080 也没有）。属主与授权照原样重设一遍：
--     farm.pond_admin_unit / pond_point_options / pond_gateway_relations：属主 huahai_farm_iot_read_owner，
--       只授 huahai_admin_data_rpc_owner；
--     admin_rpc.pond_options：属主 huahai_admin_data_rpc_owner，只授 huahai_admin_login。
--   其余约 35 个函数（admin_rpc.require_pond、各 *_for_pond）都经过 pond_admin_unit，自己不看类型，不改。
--   COOP / OTHER 单元仍然拿不到（返回 NULL / 不进列表 / RESOURCE_NOT_FOUND）。
--
-- 依赖 077（顺序前置）、farm.reject_history_mutation()（007）、016（admin_rpc.role_settings_actor）、
-- 070（admin_rpc.insurer_command_key）。不依赖 078–080：和第 1 期谁先上线都行。
-- 注意：本文件改版（作物清单）前的 081 只在本机测试库执行过、没有上线；执行过旧版的库（farm.field_profiles 带
-- crop_name 列）开头直接报错，先用回退脚本退掉再执行本文件。
-- 不在历史投影函数指纹契约内。可重复执行。回退：sql/baseline/next/rollback/081_field_device_context_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：077 必须已执行（不检查 078–080）
DO $$
BEGIN
  IF to_regclass('iam.insurer_display_accounts') IS NULL
     OR to_regprocedure('farm.insurer_display_view()') IS NULL THEN
    RAISE EXCEPTION '081 被拒绝：077 尚未执行，先执行 077' USING ERRCODE = '55000';
  END IF;
END $$;

-- 前置检查：执行过旧版 081 的本机库（地块档案带 crop_name 列）不能就地升级
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
             WHERE a.attrelid = to_regclass('farm.field_profiles') AND a.attname = 'crop_name'
               AND a.attnum > 0 AND NOT a.attisdropped) THEN
    RAISE EXCEPTION '081 被拒绝：库里是旧版 081 的地块档案表（带 crop_name），先执行回退 rollback/081_field_device_context_down.sql 再执行本文件'
      USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 作物清单（全平台共用）──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.crops (
    crop_code text PRIMARY KEY DEFAULT ('c_' || substr(replace(gen_random_uuid()::text, '-', ''), 1, 12))
      CONSTRAINT crops_code_check CHECK (crop_code ~ '^[a-z][a-z0-9_]{1,39}$'),
    name text NOT NULL CONSTRAINT crops_name_check CHECK (char_length(btrim(name)) BETWEEN 1 AND 20),
    builtin boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'ACTIVE' CONSTRAINT crops_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    sort_order integer NOT NULL DEFAULT 100,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS crops_name_key ON farm.crops (btrim(name));

INSERT INTO farm.crops(crop_code, name, builtin, sort_order) VALUES
  ('lychee', '荔枝', true, 10),
  ('longan', '龙眼', true, 20),
  ('cherry_tomato', '圣女果', true, 30),
  ('agarwood', '沉香', true, 40)
ON CONFLICT (crop_code) DO NOTHING;

-- 内置的不能改名、不能删；编码和“是否内置”建好后不能改
CREATE OR REPLACE FUNCTION farm.crops_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.builtin THEN RAISE EXCEPTION 'HUAI_REASON:CROP_BUILTIN' USING ERRCODE = '23514'; END IF;
    RETURN OLD;
  END IF;
  IF NEW.crop_code IS DISTINCT FROM OLD.crop_code OR NEW.builtin IS DISTINCT FROM OLD.builtin THEN
    RAISE EXCEPTION 'HUAI_REASON:CROP_IMMUTABLE' USING ERRCODE = '23514';
  END IF;
  IF OLD.builtin AND NEW.name IS DISTINCT FROM OLD.name THEN
    RAISE EXCEPTION 'HUAI_REASON:CROP_BUILTIN' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.crops_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.crops_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS crops_guard ON farm.crops;
CREATE TRIGGER crops_guard BEFORE UPDATE OR DELETE ON farm.crops
    FOR EACH ROW EXECUTE FUNCTION farm.crops_guard();

ALTER TABLE farm.crops OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.crops FROM PUBLIC;
REVOKE ALL ON TABLE farm.crops FROM huahai_farm_runtime;
GRANT SELECT ON TABLE farm.crops TO huahai_farm_runtime;
GRANT SELECT, DELETE ON TABLE farm.crops TO huahai_admin_rpc_owner;
GRANT INSERT (name, created_by, updated_by),
      UPDATE (name, status, sort_order, version, updated_by, updated_at) ON TABLE farm.crops TO huahai_admin_rpc_owner;

-- ── 地块档案 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.field_profiles (
    organization_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    crop_code text NOT NULL CONSTRAINT field_profiles_crop_code_fkey
      REFERENCES farm.crops(crop_code) ON DELETE RESTRICT,
    soil_texture text,
    field_capacity_pct numeric(5,2),
    version bigint NOT NULL DEFAULT 1,
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT field_profiles_pkey PRIMARY KEY (organization_id, unit_id),
    CONSTRAINT field_profiles_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT field_profiles_soil_texture_check
      CHECK (soil_texture IS NULL OR soil_texture IN ('SAND', 'LOAM', 'CLAY')),
    CONSTRAINT field_profiles_field_capacity_check
      CHECK (field_capacity_pct IS NULL OR (field_capacity_pct > 0 AND field_capacity_pct <= 100)),
    CONSTRAINT field_profiles_version_check CHECK (version >= 1)
);
CREATE INDEX IF NOT EXISTS field_profiles_crop_code_idx ON farm.field_profiles (crop_code);

-- 单元不是地块时拒绝写入（调用人身份执行，读不到单元同样拒绝）
CREATE OR REPLACE FUNCTION farm.field_profiles_require_field() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM farm.production_units u
    WHERE u.organization_id = NEW.organization_id AND u.unit_id = NEW.unit_id AND u.unit_type = 'FIELD'
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:FIELD_PROFILE_UNIT_NOT_FIELD' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.field_profiles_require_field() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.field_profiles_require_field() FROM PUBLIC;
DROP TRIGGER IF EXISTS field_profiles_require_field ON farm.field_profiles;
CREATE TRIGGER field_profiles_require_field
    BEFORE INSERT OR UPDATE OF organization_id, unit_id ON farm.field_profiles
    FOR EACH ROW EXECUTE FUNCTION farm.field_profiles_require_field();

ALTER TABLE farm.field_profiles OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.field_profiles FROM PUBLIC;
ALTER TABLE farm.field_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.field_profiles FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.field_profiles;
CREATE POLICY company_boundary ON farm.field_profiles
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
GRANT SELECT, INSERT, UPDATE ON TABLE farm.field_profiles TO huahai_farm_runtime;

-- ── 地块档案修改记录（只追加）─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.field_profile_events (
    event_id bigserial PRIMARY KEY,
    organization_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    version bigint NOT NULL,
    before_value jsonb,
    after_value jsonb NOT NULL,
    actor uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT field_profile_events_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT field_profile_events_version_key UNIQUE (organization_id, unit_id, version),
    CONSTRAINT field_profile_events_version_check CHECK (version >= 1),
    CONSTRAINT field_profile_events_before_check
      CHECK (before_value IS NULL OR jsonb_typeof(before_value) = 'object'),
    CONSTRAINT field_profile_events_after_check CHECK (jsonb_typeof(after_value) = 'object')
);
DROP TRIGGER IF EXISTS immutable_history ON farm.field_profile_events;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.field_profile_events
    FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

ALTER TABLE farm.field_profile_events OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.field_profile_events FROM PUBLIC;
REVOKE ALL ON SEQUENCE farm.field_profile_events_event_id_seq FROM PUBLIC;
ALTER TABLE farm.field_profile_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.field_profile_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.field_profile_events;
CREATE POLICY company_boundary ON farm.field_profile_events
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
GRANT SELECT, INSERT ON TABLE farm.field_profile_events TO huahai_farm_runtime;
GRANT USAGE ON SEQUENCE farm.field_profile_events_event_id_seq TO huahai_farm_runtime;

-- ── 平台作物管理（照 070 admin_rpc.insurer_*）──────────────────────────────────────────
-- 内部：写审计（同 070 admin_rpc.insurer_write_audit；对象编号是作物编码文本，不是 uuid）
CREATE OR REPLACE FUNCTION admin_rpc.crop_write_audit(
    p_actor uuid, p_route text, p_key_hash character, command_value jsonb, p_crop_code text,
    p_before jsonb, p_after jsonb) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  v_command text := nullif(btrim(coalesce(command_value ->> 'command_id', '')), '');
  v_event jsonb := CASE WHEN jsonb_typeof(command_value -> 'audit_event') = 'object'
    THEN command_value -> 'audit_event' ELSE '{}'::jsonb END;
BEGIN
  v_event := v_event || jsonb_build_object(
    'trace_id', coalesce(nullif(v_event ->> 'trace_id', ''), v_command::uuid::text, gen_random_uuid()::text),
    'occurred_at', coalesce(nullif(v_event ->> 'occurred_at', ''), now()::text));
  PERFORM admin_rpc.write_success_audit(p_actor,
    jsonb_build_object('route_key', p_route, 'idempotency_key_hash', p_key_hash, 'audit_event', v_event),
    'crop', p_crop_code, p_before, p_after);
END
$$;
ALTER FUNCTION admin_rpc.crop_write_audit(uuid, text, character, jsonb, text, jsonb, jsonb)
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.crop_write_audit(uuid, text, character, jsonb, text, jsonb, jsonb) FROM PUBLIC;

-- 内部计数：每种作物的地块档案数（所有公司合计，只给数字；照 016 farm.role_member_counts，不授任何运行角色）
CREATE OR REPLACE FUNCTION farm.crop_field_counts() RETURNS TABLE(crop_code text, field_count bigint)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT f.crop_code, count(*) FROM farm.field_profiles f GROUP BY f.crop_code
$$;
ALTER FUNCTION farm.crop_field_counts() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.crop_field_counts() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.crop_field_counts() TO huahai_admin_rpc_owner;

-- 内部：返回形状；field_count 取自 farm.crop_field_counts()
CREATE OR REPLACE FUNCTION admin_rpc.crop_json(p_crop_code text) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'crop_code', c.crop_code, 'name', c.name, 'builtin', c.builtin, 'status', c.status,
    'sort_order', c.sort_order, 'version', c.version,
    'field_count', coalesce((SELECT n.field_count FROM farm.crop_field_counts() n
                             WHERE n.crop_code = c.crop_code), 0))
  FROM farm.crops c WHERE c.crop_code = p_crop_code
$$;
ALTER FUNCTION admin_rpc.crop_json(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.crop_json(text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.crop_list() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.crop_json(c.crop_code) ORDER BY c.sort_order, c.name, c.crop_code)
    FROM farm.crops c), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.crop_list() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.crop_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.crop_list() TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.crop_create(p_name text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_name text := btrim(coalesce(p_name, ''));
  key_hash character(64);
  cached jsonb;
  new_code text;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF char_length(v_name) NOT BETWEEN 1 AND 20 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('crop.create', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'crop.create', key_hash,
    encode(public.digest(jsonb_build_object('name', v_name)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  BEGIN
    INSERT INTO farm.crops(name, created_by, updated_by) VALUES (v_name, actor, actor)
    RETURNING crop_code INTO new_code;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:CROP_NAME_TAKEN';
  END;
  result := admin_rpc.crop_json(new_code);
  PERFORM admin_rpc.crop_write_audit(actor, 'crop.create', key_hash, command_value, new_code, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'crop.create', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.crop_create(text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.crop_create(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.crop_create(text, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.crop_update(
    p_crop_code text, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.crops%ROWTYPE;
  v_name text;
  v_status text;
  v_sort integer;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_crop_code IS NULL OR p_expected_version IS NULL OR jsonb_typeof(p_patch) IS DISTINCT FROM 'object'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_patch) k WHERE k NOT IN ('name', 'status', 'sort_order'))
     OR (p_patch ? 'name' AND (jsonb_typeof(p_patch -> 'name') <> 'string'
                               OR char_length(btrim(p_patch ->> 'name')) NOT BETWEEN 1 AND 20))
     OR (p_patch ? 'status' AND coalesce(p_patch ->> 'status', '') NOT IN ('ACTIVE', 'DISABLED'))
     OR (p_patch ? 'sort_order' AND (jsonb_typeof(p_patch -> 'sort_order') <> 'number'
                                     OR (p_patch ->> 'sort_order') !~ '^-?[0-9]{1,9}$')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('crop.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'crop.update', key_hash,
    encode(public.digest(jsonb_build_object('crop_code', p_crop_code, 'patch', p_patch,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.crops c WHERE c.crop_code = p_crop_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  v_name := CASE WHEN p_patch ? 'name' THEN btrim(p_patch ->> 'name') ELSE item.name END;
  IF item.builtin AND v_name IS DISTINCT FROM item.name THEN RAISE EXCEPTION 'HUAI_REASON:CROP_BUILTIN'; END IF;
  v_status := coalesce(p_patch ->> 'status', item.status);
  v_sort := coalesce((p_patch ->> 'sort_order')::integer, item.sort_order);
  before_value := admin_rpc.crop_json(p_crop_code);

  BEGIN
    UPDATE farm.crops c
    SET name = v_name, status = v_status, sort_order = v_sort, version = c.version + 1,
        updated_by = actor, updated_at = now()
    WHERE c.crop_code = p_crop_code;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:CROP_NAME_TAKEN';
  END;
  result := admin_rpc.crop_json(p_crop_code);
  PERFORM admin_rpc.crop_write_audit(actor, 'crop.update', key_hash, command_value, p_crop_code,
    before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'crop.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.crop_update(text, jsonb, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.crop_update(text, jsonb, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.crop_update(text, jsonb, bigint, jsonb) TO huahai_admin_login;

-- 有地块在用只能停用：先经 farm.crop_field_counts() 查一遍给出明确原因，外键（ON DELETE RESTRICT）兜住
-- 并发新加的地块档案（foreign_key_violation 同样报 CROP_IN_USE）
CREATE OR REPLACE FUNCTION admin_rpc.crop_delete(
    p_crop_code text, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.crops%ROWTYPE;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_crop_code IS NULL OR p_expected_version IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('crop.delete', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'crop.delete', key_hash,
    encode(public.digest(jsonb_build_object('crop_code', p_crop_code,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.crops c WHERE c.crop_code = p_crop_code FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF item.builtin THEN RAISE EXCEPTION 'HUAI_REASON:CROP_BUILTIN'; END IF;
  IF EXISTS (SELECT 1 FROM farm.crop_field_counts() n WHERE n.crop_code = p_crop_code) THEN
    RAISE EXCEPTION 'HUAI_REASON:CROP_IN_USE';
  END IF;
  before_value := admin_rpc.crop_json(p_crop_code);

  BEGIN
    DELETE FROM farm.crops c WHERE c.crop_code = p_crop_code;
  EXCEPTION WHEN foreign_key_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:CROP_IN_USE';
  END;
  result := jsonb_build_object('crop_code', p_crop_code, 'deleted', true);
  PERFORM admin_rpc.crop_write_audit(actor, 'crop.delete', key_hash, command_value, p_crop_code,
    before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'crop.delete', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.crop_delete(text, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.crop_delete(text, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.crop_delete(text, bigint, jsonb) TO huahai_admin_login;

-- ── 设备登记总闸放开到地块（逐字继承基线快照，只改 unit_type 条件与返回的 unit_type）────────────────
CREATE OR REPLACE FUNCTION farm.pond_admin_unit(selected_unit uuid, actor uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'farm', 'iam', 'iot'
    AS $$
DECLARE item farm.production_units%ROWTYPE;business uuid;global_scope boolean;
BEGIN
 SELECT u.* INTO item FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id)
 JOIN iot.organizations o USING(organization_id)
 WHERE u.unit_id=selected_unit AND u.unit_type IN ('POND','FIELD') AND s.status='ACTIVE' AND o.status='ACTIVE';
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT b.user_id INTO business FROM farm.business_users b WHERE b.linked_admin_user_id=actor AND b.status='ACTIVE';
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
  OR iam.company_permission_owner_active(actor,item.organization_id) INTO global_scope;
 IF NOT global_scope AND NOT EXISTS(
  SELECT 1 FROM farm.company_memberships m WHERE m.user_id=business AND m.organization_id=item.organization_id
   AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
    WHERE s.organization_id=m.organization_id AND s.membership_id=m.membership_id
     AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
     AND (s.unit_id=item.unit_id OR s.station_id=item.station_id OR s.group_id=item.group_id)))) THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('unit_id',item.unit_id,'station_id',item.station_id,'organization_id',item.organization_id,
  'code',item.code,'name',item.name,'status',item.status,'business_user_id',business,'unit_type',item.unit_type);
END $$;
ALTER FUNCTION farm.pond_admin_unit(uuid, uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_admin_unit(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_admin_unit(uuid, uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.pond_options(station uuid, action text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'farm'
    AS $$
DECLARE actor uuid;rows jsonb;
BEGIN
 IF action IS NULL OR action NOT IN('gateway.read','sensor.read','telemetry.read','gateway.create','sensor.create') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action);
 IF NOT iam.capability_allows_station(station) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(x.item-'business_user_id' ORDER BY x.item->>'code',x.item->>'unit_id'),'[]') INTO rows
 FROM (SELECT farm.pond_admin_unit(u.unit_id,actor) AS item FROM farm.production_units u
  WHERE u.station_id=station AND u.unit_type IN ('POND','FIELD')) x
 WHERE x.item IS NOT NULL AND iam.function_row_allows(actor,(x.item->>'organization_id')::uuid,action);
 RETURN jsonb_build_object('items',rows,'station_id',station,'has_more',false,'read_only',true);
END $$;
ALTER FUNCTION admin_rpc.pond_options(uuid, text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_options(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_options(uuid, text) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION farm.pond_gateway_relations(selected_unit uuid, selected_at timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'farm', 'iot'
    AS $$
DECLARE unit farm.production_units%ROWTYPE;rows jsonb;
BEGIN
 SELECT * INTO unit FROM farm.production_units WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD');
 IF unit.unit_id IS NULL OR selected_at IS NULL OR selected_at>clock_timestamp()
  OR farm.company() IS NOT NULL AND unit.organization_id IS DISTINCT FROM farm.company() THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH eligible AS MATERIALIZED(
  SELECT g.gateway_id,g.gateway_code,g.display_name,g.auth_status,g.version
  FROM iot.gateways g JOIN iot.stations st USING(station_id) WHERE st.organization_id=unit.organization_id
 ), assigned AS MATERIALIZED(
  SELECT g.*,farm.collection_pond_assignment(g.gateway_id,selected_at) AS proof FROM eligible g
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',g.gateway_id,'station_id',unit.station_id,
  'gateway_code',g.gateway_code,'display_name',coalesce(g.display_name,g.gateway_code),
  'auth_status',g.auth_status,'version',g.version,'unit_id',selected_unit,'assignment_basis',proof->>'basis',
  'target_registered_at',proof->'recorded_at','control_eligible',false) ORDER BY g.gateway_code),'[]') INTO rows
 FROM assigned g WHERE proof->>'resolution_state'='RESOLVED' AND proof->>'unit_id'=selected_unit::text
  AND proof->>'organization_id'=unit.organization_id::text AND proof->>'station_id'=unit.station_id::text;
 RETURN rows;
END $$;
ALTER FUNCTION farm.pond_gateway_relations(uuid, timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_gateway_relations(uuid, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_gateway_relations(uuid, timestamptz) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION farm.pond_point_options(selected_unit uuid, selected_at timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'farm', 'iot'
    AS $$
DECLARE unit farm.production_units%ROWTYPE;rows jsonb;
BEGIN
 SELECT * INTO unit FROM farm.production_units WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD');
 IF unit.unit_id IS NULL OR selected_at IS NULL OR selected_at>clock_timestamp()
  OR farm.company() IS NOT NULL AND unit.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH eligible AS MATERIALIZED(
  SELECT c.* FROM farm.sensor_channel_instances c WHERE c.organization_id=unit.organization_id
 ), resolved AS MATERIALIZED(
  SELECT c.point_id,farm.resolve_collection_source(c.gateway_id,1,c.config_revision,c.config_hash,c.technical_asset_id,
   c.channel_id,c.binding_revision,selected_at,c.metric_code) AS proof FROM eligible c
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',p.point_id,'name',p.name) ORDER BY p.name,p.point_id),'[]') INTO rows
 FROM iot.measurement_points p WHERE
  (EXISTS(SELECT 1 FROM farm.pond_measurement_points b JOIN iot.stations s
   ON s.station_id=p.station_id AND s.organization_id=b.organization_id
   WHERE b.unit_id=selected_unit AND b.point_id=p.point_id AND b.organization_id=unit.organization_id)
   OR (p.station_id=unit.station_id AND EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id
    AND b.valid_from<=selected_at AND (b.valid_until IS NULL OR b.valid_until>selected_at))))
  OR EXISTS(SELECT 1 FROM resolved r WHERE r.point_id=p.point_id::text AND r.proof->>'resolution_state'='RESOLVED'
   AND r.proof->>'unit_id'=selected_unit::text AND r.proof->>'business_station_id'=unit.station_id::text);
 RETURN rows;
END $$;
ALTER FUNCTION farm.pond_point_options(uuid, timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_point_options(uuid, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_point_options(uuid, timestamptz) TO huahai_admin_data_rpc_owner;

COMMIT;
