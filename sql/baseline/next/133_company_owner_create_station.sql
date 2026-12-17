-- 133：公司负责人能新建基地。
--   （计划 docs/plans/DEVICE_MANAGEMENT_STEP1_PLACES_PLAN_20261216.md Task 1）
--   三个 admin_rpc.create_station（11、12、13 个参数）原来只认平台超管 / 组织管理员，11 个参数的另认个人授权；
--   现在统一成同一段判断：公司负责人（只限自己公司）和平台超管（全局要求二次验证时须已绑定）优先放行，
--   停用成员时留下的个人设置不挡他们；其余的人，单独关掉 station:update 的拒绝，单独授权或原来两种角色放行。
--   只换函数开头的权限判断，其余是原文；签名、返回、属主、SECURITY DEFINER、search_path 和授权不变。
-- 不改表和数据，可重复执行。
-- 回退：sql/baseline/next/rollback/133_company_owner_create_station_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 11 个参数 ──
CREATE OR REPLACE FUNCTION admin_rpc.create_station(organization_id_value uuid, station_code_value text, name_value text, station_type_value text, subtype_value text, province_value text, city_value text, district_value text, latitude_value double precision, longitude_value double precision, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE item iot.stations%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('station.create');
  IF (iam.function_override(actor,organization_id_value,'station:update') IS FALSE
      AND NOT iam.company_full_access_active(actor,organization_id_value)) OR NOT (
    iam.function_override(actor,organization_id_value,'station:update') IS TRUE
    OR iam.company_full_access_active(actor,organization_id_value)
    OR EXISTS (SELECT 1 FROM iam.user_roles AS binding JOIN iam.roles AS role ON role.role_id = binding.role_id
      WHERE binding.user_id = actor AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN')
        AND binding.valid_from <= now() AND (binding.valid_until IS NULL OR binding.valid_until > now()))
  ) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.organizations WHERE organization_id = organization_id_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  INSERT INTO iot.stations (
    organization_id, station_code, name, station_type, subtype, province,
    city, district, latitude, longitude, status, source_type, data_truth,
    truth_label, field_telemetry_verified
  ) VALUES (
    organization_id_value, station_code_value, name_value, station_type_value,
    subtype_value, province_value, city_value, district_value, latitude_value,
    longitude_value, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false
  ) RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:STATION_CODE_CONFLICT';
END
$function$;

-- ── 12 个参数：带详细地址 ──
CREATE OR REPLACE FUNCTION admin_rpc.create_station(organization_id_value uuid, station_code_value text, name_value text, station_type_value text, subtype_value text, province_value text, city_value text, district_value text, latitude_value double precision, longitude_value double precision, address_detail_value text, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE item iot.stations%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('station.create');
  IF (iam.function_override(actor,organization_id_value,'station:update') IS FALSE
      AND NOT iam.company_full_access_active(actor,organization_id_value)) OR NOT (
    iam.function_override(actor,organization_id_value,'station:update') IS TRUE
    OR iam.company_full_access_active(actor,organization_id_value)
    OR EXISTS (SELECT 1 FROM iam.user_roles AS binding JOIN iam.roles AS role ON role.role_id = binding.role_id
      WHERE binding.user_id = actor AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN')
        AND binding.valid_from <= now() AND (binding.valid_until IS NULL OR binding.valid_until > now()))
  ) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.organizations WHERE organization_id = organization_id_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  INSERT INTO iot.stations (
    organization_id, station_code, name, station_type, subtype, province,
    city, district, address_detail, latitude, longitude, status, source_type, data_truth,
    truth_label, field_telemetry_verified
  ) VALUES (
    organization_id_value, station_code_value, name_value, station_type_value,
    subtype_value, province_value, city_value, district_value, address_detail_value, latitude_value,
    longitude_value, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false
  ) RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:STATION_CODE_CONFLICT';
END
$function$;

-- ── 13 个参数：带详细地址和遥感监测 ──
CREATE OR REPLACE FUNCTION admin_rpc.create_station(organization_id_value uuid, station_code_value text, name_value text, station_type_value text, subtype_value text, province_value text, city_value text, district_value text, latitude_value double precision, longitude_value double precision, address_detail_value text, remote_monitoring_value jsonb, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE item iot.stations%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('station.create');
  IF (iam.function_override(actor,organization_id_value,'station:update') IS FALSE
      AND NOT iam.company_full_access_active(actor,organization_id_value)) OR NOT (
    iam.function_override(actor,organization_id_value,'station:update') IS TRUE
    OR iam.company_full_access_active(actor,organization_id_value)
    OR EXISTS (SELECT 1 FROM iam.user_roles AS binding JOIN iam.roles AS role ON role.role_id = binding.role_id
      WHERE binding.user_id = actor AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN')
        AND binding.valid_from <= now() AND (binding.valid_until IS NULL OR binding.valid_until > now()))
  ) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.organizations WHERE organization_id = organization_id_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  INSERT INTO iot.stations (
    organization_id, station_code, name, station_type, subtype, province,
    city, district, address_detail, latitude, longitude, remote_monitoring, status, source_type, data_truth,
    truth_label, field_telemetry_verified
  ) VALUES (
    organization_id_value, station_code_value, name_value, station_type_value,
    subtype_value, province_value, city_value, district_value, address_detail_value, latitude_value,
    longitude_value, admin_rpc.remote_monitoring_config(NULL, remote_monitoring_value, longitude_value, latitude_value, actor), 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false
  ) RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:STATION_CODE_CONFLICT';
END
$function$;

COMMIT;
