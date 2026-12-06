-- 回退 081_field_device_context：四个设备登记函数（farm.pond_admin_unit、admin_rpc.pond_options、
-- farm.pond_point_options、farm.pond_gateway_relations）还原为基线快照 sql/baseline/live_schema_before_20261114.sql
-- 的原文（只认 POND，pond_admin_unit 的返回没有 unit_type），属主与授权不变；删平台作物管理函数
-- admin_rpc.crop_list / crop_create / crop_update / crop_delete 与内部的 crop_json / crop_write_audit、
-- 计数函数 farm.crop_field_counts()；删表
-- farm.field_profile_events、farm.field_profiles（连同其上的策略），再删作物清单 farm.crops 与触发器函数
-- farm.field_profiles_require_field()、farm.crops_guard()。只在这些表里已没有需保留的数据时才删
-- （见下面的数据守卫），重新执行 081 后地块档案为空、作物清单只剩内置四种。审计日志与幂等记录（iot.audit_logs、iam.idempotency_requests）里
-- crop.* 的行保留不动。
-- 拒绝执行的情形：
--   · 执行角色既不是超级用户也没有 BYPASSRLS：下面两个守卫读的 iot.gateways、iot.stations、farm.production_units
--     都强制行级安全，普通角色读到 0 行会让守卫静默放行，所以必须用能绕过行级安全的角色执行（如 huahai_owner）；
--   · 083（或更晚的迁移）还在：有 081 之外的函数引用 farm.field_profiles / farm.field_profile_events / farm.crops
--     → 先回退它们；
--   · 有盒子当前登记或部署在地块上（farm.collection_pond_assignment 当前解析到 FIELD 单元）→ 先把这些盒子移到塘口
--     或作废登记，否则回退后这些盒子会从设备登记的各个入口消失。
--   · 还有地块档案、地块档案修改记录、后台新加的作物，或有内置作物被停用 → 回退会删掉这些数据（重新执行 081
--     也会把停用的内置作物恢复启用），所以不设跳过开关、直接拒绝；确认不要时先按部署说明 §16.11.4 导出备份并清掉，
--     再重新执行本脚本。
-- 回退顺序：先回代码（后台 / 小程序不再给地块调设备登记和地块档案），再执行本脚本。
-- 不涉及历史投影函数指纹契约。可重复执行（081 未执行时只把四个函数重写为同一原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫：守卫读的表都强制行级安全，看不全就不能判断，直接拒绝（检查写法同 071）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '081 回退被拒绝：当前角色 % 不能绕过行级安全，守卫看不全数据；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 回退顺序守卫：081 之外的函数若还引用地块档案两张表或作物清单（083 的 farm.ai_report_context 等），
-- 先删表会让它们调用时报错（081 自己的触发器函数和 admin_rpc.crop_* 不算）
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname IN ('field_profiles_require_field', 'crops_guard', 'crop_field_counts'))
    AND NOT (n.nspname = 'admin_rpc' AND p.proname IN ('crop_list', 'crop_create', 'crop_update', 'crop_delete',
                                                       'crop_json', 'crop_write_audit'))
    AND p.prosrc ~ '(field_profile|farm\.crops)';
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '081 回退被拒绝：083（或更晚的迁移）仍在，这些函数还依赖地块档案或作物清单（%），先回退它们', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 地块上还有盒子时拒绝回退（只在 081 已执行、地块能登记盒子时才可能出现）
DO $$
DECLARE
  boxes text;
BEGIN
  SELECT string_agg(g.gateway_code, ', ' ORDER BY g.gateway_code) INTO boxes
  FROM iot.gateways g JOIN iot.stations st ON st.station_id = g.station_id
  CROSS JOIN LATERAL farm.collection_pond_assignment(g.gateway_id, clock_timestamp()) AS proof
  JOIN farm.production_units u ON u.unit_id::text = proof->>'unit_id' AND u.organization_id = st.organization_id
  WHERE EXISTS (SELECT 1 FROM farm.production_units f
                WHERE f.organization_id = st.organization_id AND f.unit_type = 'FIELD')
    AND proof->>'resolution_state' = 'RESOLVED'
    AND u.unit_type = 'FIELD';
  IF boxes IS NOT NULL THEN
    RAISE EXCEPTION '081 回退被拒绝：这些盒子当前登记在地块上（%），先把盒子移到塘口或作废登记', boxes
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：还有地块档案、修改记录、后台新加的作物或被停用的内置作物时拒绝（照 078“还有 AI 报告文件”的先例，
-- 不设跳过开关）。必须放在执行角色守卫之后：两张地块档案表强制行级安全，看不全会读成 0 条。
-- 081 未执行时表不存在，用 to_regclass 判断后再读（PL/pgSQL 语句按需才解析），脚本仍可重复执行。
-- 确认不要这些数据时的做法见部署说明 §16.11.4：先导出备份，再清空修改记录和地块档案、删掉后台新加的作物、
-- 把内置作物恢复启用，然后重新执行本脚本。
DO $$
DECLARE
  profiles bigint := 0;
  events bigint := 0;
  crops text;
BEGIN
  IF to_regclass('farm.field_profiles') IS NOT NULL THEN
    SELECT count(*) INTO profiles FROM farm.field_profiles;
  END IF;
  IF to_regclass('farm.field_profile_events') IS NOT NULL THEN
    SELECT count(*) INTO events FROM farm.field_profile_events;
  END IF;
  IF to_regclass('farm.crops') IS NOT NULL THEN
    SELECT string_agg(c.crop_code || ' ' || c.name || CASE WHEN c.builtin THEN '（内置，已停用）' ELSE '' END,
                      '、' ORDER BY c.sort_order, c.crop_code)
      INTO crops FROM farm.crops c WHERE NOT c.builtin OR c.status <> 'ACTIVE';
  END IF;
  IF profiles > 0 OR events > 0 OR crops IS NOT NULL THEN
    RAISE EXCEPTION '081 回退被拒绝：还有地块档案 % 条、修改记录 % 条、需保留的作物（%）；回退会把它们一并删掉。确认不要时先按部署说明 §16.11.4 导出备份，再清空修改记录和地块档案、删掉后台新加的作物、把内置作物恢复启用，然后重新回退',
      profiles, events, coalesce(crops, '无') USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 四个设备登记函数还原为基线快照原文 ─────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.pond_admin_unit(selected_unit uuid, actor uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'farm', 'iam', 'iot'
    AS $$
DECLARE item farm.production_units%ROWTYPE;business uuid;global_scope boolean;
BEGIN
 SELECT u.* INTO item FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id)
 JOIN iot.organizations o USING(organization_id)
 WHERE u.unit_id=selected_unit AND u.unit_type='POND' AND s.status='ACTIVE' AND o.status='ACTIVE';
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
  'code',item.code,'name',item.name,'status',item.status,'business_user_id',business);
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
  WHERE u.station_id=station AND u.unit_type='POND') x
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
 SELECT * INTO unit FROM farm.production_units WHERE unit_id=selected_unit AND unit_type='POND';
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
 SELECT * INTO unit FROM farm.production_units WHERE unit_id=selected_unit AND unit_type='POND';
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

-- ── 删平台作物管理函数 ───────────────────────────────────────────────────────────
DROP FUNCTION IF EXISTS admin_rpc.crop_delete(text, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.crop_update(text, jsonb, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.crop_create(text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.crop_list();
DROP FUNCTION IF EXISTS admin_rpc.crop_json(text);
DROP FUNCTION IF EXISTS admin_rpc.crop_write_audit(uuid, text, character, jsonb, text, jsonb, jsonb);
DROP FUNCTION IF EXISTS farm.crop_field_counts();

-- ── 删地块档案两张表、作物清单（地块档案外键引用作物清单，先删档案）与触发器函数 ─────────────────
DROP TABLE IF EXISTS farm.field_profile_events;
DROP TABLE IF EXISTS farm.field_profiles;
DROP FUNCTION IF EXISTS farm.field_profiles_require_field();
DROP TABLE IF EXISTS farm.crops;
DROP FUNCTION IF EXISTS farm.crops_guard();

COMMIT;
