-- 081：地块底座第 2 期——地块档案表、设备登记放开到地块
--   （计划 docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md Task 1 与“数据约定 A”的 081 部分）。
--
--   新表（farm 模式，属主 huahai_owner；行级安全、属主、授权照 farm.unit_profile_revisions 这一类公司内表：
--   REVOKE PUBLIC，开启并强制行级安全，策略 company_boundary = organization_id = farm.company()）：
--   farm.field_profiles              一个地块一行：PK(organization_id, unit_id)，外键 → farm.production_units；
--                                    crop_code ∈ lychee / longan / cherry_tomato / agarwood / other；
--                                    crop_name 1–40 字（前四种由程序填中文名，other 由人填）；
--                                    soil_texture 可空，∈ SAND / LOAM / CLAY；
--                                    field_capacity_pct numeric(5,2) 可空，(0, 100]（按体积含水率填）；
--                                    version 从 1 起；updated_by → farm.business_users；updated_at。
--                                    触发器 field_profiles_require_field（函数 farm.field_profiles_require_field()）：
--                                    单元不是 FIELD 时拒绝写入（HUAI_REASON:FIELD_PROFILE_UNIT_NOT_FIELD）。
--                                    授 huahai_farm_runtime：SELECT / INSERT / UPDATE。
--   farm.field_profile_events        修改记录，只追加（farm.reject_history_mutation）：event_id bigserial、organization_id、
--                                    unit_id、version、before_value（第一次填写为空）、after_value、actor、created_at；
--                                    UNIQUE(organization_id, unit_id, version)。授 huahai_farm_runtime：SELECT / INSERT、
--                                    序列 USAGE。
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
-- 依赖 077（顺序前置）、farm.reject_history_mutation()（007）。不依赖 078–080：和第 1 期谁先上线都行。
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

-- ── 地块档案 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.field_profiles (
    organization_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    crop_code text NOT NULL,
    crop_name text NOT NULL,
    soil_texture text,
    field_capacity_pct numeric(5,2),
    version bigint NOT NULL DEFAULT 1,
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT field_profiles_pkey PRIMARY KEY (organization_id, unit_id),
    CONSTRAINT field_profiles_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT field_profiles_crop_code_check
      CHECK (crop_code IN ('lychee', 'longan', 'cherry_tomato', 'agarwood', 'other')),
    CONSTRAINT field_profiles_crop_name_check
      CHECK (char_length(btrim(crop_name)) >= 1 AND char_length(crop_name) <= 40),
    CONSTRAINT field_profiles_soil_texture_check
      CHECK (soil_texture IS NULL OR soil_texture IN ('SAND', 'LOAM', 'CLAY')),
    CONSTRAINT field_profiles_field_capacity_check
      CHECK (field_capacity_pct IS NULL OR (field_capacity_pct > 0 AND field_capacity_pct <= 100)),
    CONSTRAINT field_profiles_version_check CHECK (version >= 1)
);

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
