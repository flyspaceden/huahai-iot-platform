-- 120：果园摄像头第 1 期——相机、视角、样本树、拍照计划
--   （设计稿 docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md §5.1；第 1 期计划 Task 1 与“约定 A”的 120 部分）。
--
--   新表（farm 模式，属主 huahai_owner；行级安全、属主、授权照 101：REVOKE PUBLIC，开启并强制行级安全，
--   策略 company_boundary = organization_id = farm.company()）：
--   farm.cameras                     一台相机一行，跟着盒子属于基地，不属于某一块地；不存相机密码。
--                                    slot_no 1–4，同一盒子同一编号只能有一台 ACTIVE；removed_at 与 REMOVED 同时有或同时无。
--                                    触发器 cameras_guard：盒子必须在 station_id 这个基地，基地必须属于本公司。
--                                    运行账号：SELECT、INSERT，UPDATE 只给型号、局域网地址、状态和版本相关列；没有 DELETE。
--   farm.sample_trees                样本树；UNIQUE(unit_id, code)，code 形如 S01。触发器 sample_trees_guard：单元必须是 FIELD。
--                                    运行账号：SELECT、INSERT，UPDATE 只给名称、备注、位置照片、状态和版本相关列。
--   farm.camera_views                视角，每行是一个版本，只追加（farm.reject_history_mutation）。
--                                    现行版本 = 同一 (camera_id, preset_no) 里 created_at 最新的一行（同时间按 view_id）。
--                                    触发器 camera_views_guard：单元是 FIELD 且和相机同基地；枪机没有预置位、球机必须有；
--                                    样本树属于同一单元。运行账号：SELECT、INSERT。
--   farm.camera_schedules            拍照计划，一台盒子一行；AI 轮次只能从拍照轮次里选。
--                                    触发器 camera_schedules_guard：盒子所在基地必须属于本公司（主键只有 gateway_id，
--                                    写错公司会占住别家盒子的位置）。
--                                    运行账号：SELECT、INSERT，UPDATE 除 gateway_id、organization_id 外各列。
--
--   新函数：
--   farm.camera_station_gateways(uuid)  只返回 farm.company() 名下这个基地的盒子；EXECUTE 只给 huahai_farm_runtime。
--   四个触发器函数 SECURITY DEFINER（运行账号读不了 iot.gateways），不授给任何人；它们绕过行级安全，
--   所以各自显式核对公司。
--
--   改约束：farm.media_assets.upload_purpose 的 CHECK 在 102 的九个值之上加
--   'CAMERA_PHOTO'、'CAMERA_THUMB'、'SAMPLE_TREE_PHOTO'（本迁移写的是并集，必须排在 102 之后）。
--
-- 依赖 farm.reject_history_mutation()、097（地块单元类型）、102（上传用途九个值）。
-- 不依赖也不改动 130–132（生产上会在它们之后执行）。
-- 不改现有表结构（只重写 upload_purpose 的 CHECK）和函数；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/120_orchard_camera_registry_down.sql（四张表有数据、或还有三种新用途的文件时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查
DO $$
BEGIN
  IF to_regclass('farm.media_assets') IS NULL
     OR to_regclass('farm.production_units') IS NULL
     OR to_regclass('iot.gateways') IS NULL
     OR to_regprocedure('farm.company()') IS NULL
     OR to_regprocedure('farm.reject_history_mutation()') IS NULL THEN
    RAISE EXCEPTION '120 被拒绝：缺少基础表或函数（media_assets / production_units / gateways / company / reject_history_mutation）'
      USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.field_profiles') IS NULL THEN
    RAISE EXCEPTION '120 被拒绝：097 尚未执行（farm.field_profiles 不存在），先执行 097' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.koi_monthly_reports') IS NULL THEN
    RAISE EXCEPTION '120 被拒绝：102 尚未执行（farm.koi_monthly_reports 不存在），先执行 102' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 文件用途：102 的九个值 + 摄像头三种 ──────────────────────────────────────────
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
  CHECK (upload_purpose IS NULL OR upload_purpose IN (
    'POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION',
    'AI_REPORT_INSURER', 'AI_REPORT_COMPANY', 'KOI_MONTHLY_REPORT',
    'CAMERA_PHOTO', 'CAMERA_THUMB', 'SAMPLE_TREE_PHOTO'));

-- ── 相机 ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.cameras (
    camera_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    station_id uuid NOT NULL,
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    slot_no smallint NOT NULL,
    kind text NOT NULL,
    model text NOT NULL DEFAULT '',
    lan_address inet NOT NULL,
    status text NOT NULL DEFAULT 'ACTIVE',
    activated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    removed_at timestamptz,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT cameras_pkey PRIMARY KEY (camera_id),
    CONSTRAINT cameras_organization_key UNIQUE (organization_id, camera_id),
    CONSTRAINT cameras_station_fkey FOREIGN KEY (organization_id, station_id)
      REFERENCES iot.stations(organization_id, station_id),
    CONSTRAINT cameras_slot_check CHECK (slot_no BETWEEN 1 AND 4),
    CONSTRAINT cameras_kind_check CHECK (kind IN ('BULLET', 'PTZ')),
    CONSTRAINT cameras_model_check CHECK (char_length(model) <= 64),
    CONSTRAINT cameras_status_check CHECK (status IN ('ACTIVE', 'REMOVED')),
    CONSTRAINT cameras_removed_check CHECK ((status = 'REMOVED') = (removed_at IS NOT NULL)),
    CONSTRAINT cameras_version_check CHECK (version >= 1)
);
CREATE UNIQUE INDEX IF NOT EXISTS cameras_active_slot_uq
    ON farm.cameras (gateway_id, slot_no) WHERE status = 'ACTIVE';
CREATE INDEX IF NOT EXISTS cameras_station_idx ON farm.cameras (organization_id, station_id);

CREATE OR REPLACE FUNCTION farm.cameras_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
    WHERE g.gateway_id = NEW.gateway_id AND g.station_id = NEW.station_id
      AND s.organization_id = NEW.organization_id
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_GATEWAY_INVALID' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.cameras_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.cameras_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS cameras_guard ON farm.cameras;
CREATE TRIGGER cameras_guard
    BEFORE INSERT OR UPDATE OF organization_id, station_id, gateway_id ON farm.cameras
    FOR EACH ROW EXECUTE FUNCTION farm.cameras_guard();

-- ── 样本树 ───────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.sample_trees (
    tree_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    code text NOT NULL,
    name text NOT NULL,
    note text NOT NULL DEFAULT '',
    location_asset_id uuid,
    status text NOT NULL DEFAULT 'ACTIVE',
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT sample_trees_pkey PRIMARY KEY (tree_id),
    CONSTRAINT sample_trees_organization_key UNIQUE (organization_id, tree_id),
    CONSTRAINT sample_trees_code_key UNIQUE (unit_id, code),
    CONSTRAINT sample_trees_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT sample_trees_location_asset_fkey FOREIGN KEY (organization_id, location_asset_id)
      REFERENCES farm.media_assets(organization_id, asset_id),
    CONSTRAINT sample_trees_code_check CHECK (code ~ '^S[0-9]{2,3}$'),
    CONSTRAINT sample_trees_name_check CHECK (char_length(name) <= 40),
    CONSTRAINT sample_trees_note_check CHECK (char_length(note) <= 200),
    CONSTRAINT sample_trees_status_check CHECK (status IN ('ACTIVE', 'INACTIVE')),
    CONSTRAINT sample_trees_version_check CHECK (version >= 1)
);

CREATE OR REPLACE FUNCTION farm.sample_trees_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM farm.production_units u
    WHERE u.organization_id = NEW.organization_id AND u.unit_id = NEW.unit_id AND u.unit_type = 'FIELD'
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:SAMPLE_TREE_UNIT_NOT_FIELD' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.sample_trees_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.sample_trees_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS sample_trees_guard ON farm.sample_trees;
CREATE TRIGGER sample_trees_guard
    BEFORE INSERT OR UPDATE OF organization_id, unit_id ON farm.sample_trees
    FOR EACH ROW EXECUTE FUNCTION farm.sample_trees_guard();

-- ── 视角（每行是一个版本，只追加）──────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_views (
    view_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    camera_id uuid NOT NULL,
    preset_no smallint,
    unit_id uuid NOT NULL,
    purpose text NOT NULL,
    sample_tree_id uuid,
    name text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_views_pkey PRIMARY KEY (view_id),
    CONSTRAINT camera_views_camera_fkey FOREIGN KEY (organization_id, camera_id)
      REFERENCES farm.cameras(organization_id, camera_id),
    CONSTRAINT camera_views_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT camera_views_tree_fkey FOREIGN KEY (organization_id, sample_tree_id)
      REFERENCES farm.sample_trees(organization_id, tree_id),
    CONSTRAINT camera_views_preset_check CHECK (preset_no BETWEEN 1 AND 300),
    CONSTRAINT camera_views_purpose_check CHECK (purpose IN ('PANORAMA', 'TREE')),
    CONSTRAINT camera_views_tree_check CHECK ((purpose = 'TREE') = (sample_tree_id IS NOT NULL)),
    CONSTRAINT camera_views_name_check CHECK (char_length(name) <= 40)
);
-- 找现行版本
CREATE INDEX IF NOT EXISTS camera_views_current_idx
    ON farm.camera_views (camera_id, preset_no, created_at DESC, view_id DESC);

CREATE OR REPLACE FUNCTION farm.camera_views_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  camera_kind text;
  camera_station uuid;
BEGIN
  SELECT c.kind, c.station_id INTO camera_kind, camera_station
  FROM farm.cameras c
  WHERE c.organization_id = NEW.organization_id AND c.camera_id = NEW.camera_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_VIEW_CAMERA_INVALID' USING ERRCODE = '23514';
  END IF;
  IF (NEW.preset_no IS NULL) <> (camera_kind = 'BULLET') THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_VIEW_PRESET_INVALID' USING ERRCODE = '23514';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM farm.production_units u
    WHERE u.organization_id = NEW.organization_id AND u.unit_id = NEW.unit_id
      AND u.station_id = camera_station AND u.unit_type = 'FIELD'
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_VIEW_UNIT_INVALID' USING ERRCODE = '23514';
  END IF;
  IF NEW.sample_tree_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM farm.sample_trees t
    WHERE t.organization_id = NEW.organization_id AND t.tree_id = NEW.sample_tree_id AND t.unit_id = NEW.unit_id
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_VIEW_TREE_INVALID' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.camera_views_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_views_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS camera_views_guard ON farm.camera_views;
CREATE TRIGGER camera_views_guard BEFORE INSERT ON farm.camera_views
    FOR EACH ROW EXECUTE FUNCTION farm.camera_views_guard();
DROP TRIGGER IF EXISTS immutable_history ON farm.camera_views;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.camera_views
    FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

-- ── 拍照计划（按盒子）─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_schedules (
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    capture_hours smallint[] NOT NULL DEFAULT '{7,9,11,13,15,17}',
    ai_hours smallint[] NOT NULL DEFAULT '{11,15}',
    night_start time NOT NULL DEFAULT '19:00',
    night_end time NOT NULL DEFAULT '06:00',
    version bigint NOT NULL DEFAULT 1,
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_schedules_pkey PRIMARY KEY (gateway_id),
    -- 数组里有空值时 <@ 为假，同样拒绝
    CONSTRAINT camera_schedules_capture_hours_check CHECK (
      cardinality(capture_hours) BETWEEN 1 AND 12
      AND capture_hours <@ '{0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23}'::smallint[]),
    CONSTRAINT camera_schedules_ai_hours_check CHECK (ai_hours <@ capture_hours),
    CONSTRAINT camera_schedules_version_check CHECK (version >= 1)
);

CREATE OR REPLACE FUNCTION farm.camera_schedules_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
    WHERE g.gateway_id = NEW.gateway_id AND s.organization_id = NEW.organization_id
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_GATEWAY_INVALID' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.camera_schedules_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_schedules_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS camera_schedules_guard ON farm.camera_schedules;
CREATE TRIGGER camera_schedules_guard
    BEFORE INSERT OR UPDATE OF organization_id, gateway_id ON farm.camera_schedules
    FOR EACH ROW EXECUTE FUNCTION farm.camera_schedules_guard();

-- ── 属主、行级安全、授权 ──────────────────────────────────────────────────────────
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['cameras', 'sample_trees', 'camera_views', 'camera_schedules'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE farm.%I FROM PUBLIC', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
    EXECUTE format('CREATE POLICY company_boundary ON farm.%I '
                   'USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company())', t);
    EXECUTE format('GRANT SELECT, INSERT ON TABLE farm.%I TO huahai_farm_runtime', t);
  END LOOP;
END $$;
GRANT UPDATE (model, lan_address, status, removed_at, version, updated_by, updated_at)
  ON TABLE farm.cameras TO huahai_farm_runtime;
GRANT UPDATE (name, note, location_asset_id, status, version, updated_by, updated_at)
  ON TABLE farm.sample_trees TO huahai_farm_runtime;
GRANT UPDATE (capture_hours, ai_hours, night_start, night_end, version, updated_by, updated_at)
  ON TABLE farm.camera_schedules TO huahai_farm_runtime;

-- ── 本公司某个基地的盒子（登记相机时选）────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.camera_station_gateways(p_station uuid)
RETURNS TABLE(gateway_id uuid, gateway_code text, display_name text, auth_status text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT g.gateway_id, g.gateway_code::text, g.display_name::text, g.auth_status
  FROM iot.gateways g
  JOIN iot.stations s ON s.station_id = g.station_id
  WHERE g.station_id = p_station AND s.organization_id = farm.company()
  ORDER BY g.gateway_code
$$;
ALTER FUNCTION farm.camera_station_gateways(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_station_gateways(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.camera_station_gateways(uuid) TO huahai_farm_runtime;

COMMIT;
