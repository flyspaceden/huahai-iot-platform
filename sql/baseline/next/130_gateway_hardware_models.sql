-- 130：盒子型号名单。装机时按核对名单认盒子，不再把 ED1-V2 / 2.1.6 写死在函数里；新增 ED2-V1 / 0.1.1。
--   （计划 docs/plans/ED2_GATEWAY_DUAL_RS485_PLAN_20261214.md Task 1）
--   iot.gateway_hardware_models     型号：显示名、485 总线、联网方式、唯一编号来源、程序包上限
--   iot.gateway_hardware_profiles   核对过的“型号 + 厂家固件”：盒子自报字符串、最少剩余空间、是否停用
--   iot.gateway_install_bundles     两条写死的 CHECK 换成指向核对名单的外键
--   iot.gateway_probe_accepted(jsonb)  检测结果是否在名单里；普通接入、首次接入两份状态机共用，不授给登录角色。
--     没带自报字符串的旧网页只放行 ED1-V2 / 2.1.6，行为与改动前相同。
--   改 5 个已有函数：取当前库的函数体，核对标记恰好出现 1 次后整句替换；对不上就中止，什么都不改。
--     CREATE OR REPLACE 保留属主、SECURITY DEFINER、search_path 和授权。
-- 先执行本迁移，再上新代码（新代码的下发查询要读型号名单）。可重复执行。
-- 装机服务和下发配置服务（跑 handle_hello）都换成新代码之前，不得登记 ED2 安装包：旧 handle_hello 会把 ED2 盒子
-- 记成 ED1-V2 / 2.1.6。之后要退回其中任何一个的代码，先确认没有 ED2 装机记录处于 INSTALLING 或 WAITING_DEVICE。
-- 回退：sql/baseline/next/rollback/130_gateway_hardware_models_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 1. 名单表 ────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS iot.gateway_hardware_models (
  hardware text PRIMARY KEY,
  display_name text NOT NULL,
  bus_ids jsonb NOT NULL CHECK (jsonb_typeof(bus_ids) = 'array'),
  network_mode text NOT NULL CHECK (network_mode IN ('LTE', 'WIFI')),
  uid_source text NOT NULL CHECK (uid_source IN ('UNIQUE_ID', 'WIFI_MAC')),
  max_package_bytes integer NOT NULL CHECK (max_package_bytes > 0)
);
CREATE TABLE IF NOT EXISTS iot.gateway_hardware_profiles (
  hardware text NOT NULL REFERENCES iot.gateway_hardware_models (hardware),
  vendor_firmware text NOT NULL,
  uname_machine text NOT NULL UNIQUE,
  min_free_bytes bigint NOT NULL CHECK (min_free_bytes > 0),
  status text NOT NULL CHECK (status IN ('ACTIVE', 'RETIRED')),
  PRIMARY KEY (hardware, vendor_firmware)
);
INSERT INTO iot.gateway_hardware_models
  (hardware, display_name, bus_ids, network_mode, uid_source, max_package_bytes) VALUES
  ('ED1-V2', 'ED1 V2', '["rs485-1"]', 'LTE', 'UNIQUE_ID', 131072),
  ('ED2-V1', 'ED2 V1', '["rs485-1","rs485-2"]', 'WIFI', 'WIFI_MAC', 262144)
ON CONFLICT DO NOTHING;
INSERT INTO iot.gateway_hardware_profiles
  (hardware, vendor_firmware, uname_machine, min_free_bytes, status) VALUES
  ('ED1-V2', '2.1.6', 'HaaS506-ED1 module V2.1.6 with ESP32S3', 524288, 'ACTIVE'),
  ('ED2-V1', '0.1.1', 'HaaS506-ED2 module V0.1.1 NONE with ESP32S31', 1572864, 'ACTIVE')
ON CONFLICT DO NOTHING;
ALTER TABLE iot.gateway_hardware_models OWNER TO huahai_owner;
ALTER TABLE iot.gateway_hardware_profiles OWNER TO huahai_owner;
REVOKE ALL ON TABLE iot.gateway_hardware_models, iot.gateway_hardware_profiles FROM PUBLIC;
GRANT SELECT ON TABLE iot.gateway_hardware_models, iot.gateway_hardware_profiles
  TO huahai_admin_data_rpc_owner, huahai_config_dispatch_owner, huahai_gateway_onboarding_worker;

-- ── 2. 安装包只能指向核对过的型号和厂家固件 ───────────────────────────────────────
ALTER TABLE iot.gateway_install_bundles
  DROP CONSTRAINT IF EXISTS gateway_install_bundles_hardware_check,
  DROP CONSTRAINT IF EXISTS gateway_install_bundles_vendor_firmware_check,
  DROP CONSTRAINT IF EXISTS gateway_install_bundles_profile_fkey,
  ADD CONSTRAINT gateway_install_bundles_profile_fkey FOREIGN KEY (hardware, vendor_firmware)
    REFERENCES iot.gateway_hardware_profiles (hardware, vendor_firmware);

-- ── 3. 检测结果是否在名单里 ────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION iot.gateway_probe_accepted(probe jsonb) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog', 'iot' AS $$
  SELECT EXISTS (SELECT 1 FROM iot.gateway_hardware_profiles p
    WHERE p.status = 'ACTIVE'
      AND p.hardware = probe->>'hardware' AND p.vendor_firmware = probe->>'vendor_firmware'
      AND coalesce((probe->>'free_bytes')::bigint, 0) >= p.min_free_bytes
      AND (p.uname_machine = probe->>'uname_machine'
           OR (probe->>'uname_machine' IS NULL AND p.hardware = 'ED1-V2' AND p.vendor_firmware = '2.1.6')))
$$;
ALTER FUNCTION iot.gateway_probe_accepted(jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION iot.gateway_probe_accepted(jsonb) FROM PUBLIC;

-- ── 4. 两份状态机、安装包登记、两个安装包列表 ──────────────────────────────────────
DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)',
$old$  IF body->>'vendor_firmware' IS DISTINCT FROM '2.1.6' OR body->>'hardware' IS DISTINCT FROM 'ED1-V2'
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$' OR coalesce((body->>'free_bytes')::bigint,0)<524288
$old$,
$new$  IF NOT iot.gateway_probe_accepted(body)
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$'
$new$],
  ['admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)',
$old$      OR s.probe->>'hardware'<>'ED1-V2' OR s.probe->>'vendor_firmware'<>'2.1.6'
      OR coalesce((s.probe->>'free_bytes')::bigint,0)<524288 THEN
$old$,
$new$      OR NOT iot.gateway_probe_accepted(s.probe) THEN
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$  IF body->>'vendor_firmware' IS DISTINCT FROM '2.1.6' OR body->>'hardware' IS DISTINCT FROM 'ED1-V2'
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$' OR coalesce((body->>'free_bytes')::bigint,0)<524288
$old$,
$new$  IF NOT iot.gateway_probe_accepted(body)
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$'
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$      OR s.probe->>'hardware'<>'ED1-V2' OR s.probe->>'vendor_firmware'<>'2.1.6'
      OR coalesce((s.probe->>'free_bytes')::bigint,0)<524288 THEN
$old$,
$new$      OR NOT iot.gateway_probe_accepted(s.probe) THEN
$new$],
  ['operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)',
$old$ OR m->>'target_hardware' IS DISTINCT FROM 'ED1-V2'
 OR m->>'vendor_firmware_min' IS DISTINCT FROM '2.1.6'
 OR m->>'vendor_firmware_max' IS DISTINCT FROM '2.1.6'
$old$,
$new$ OR m->>'vendor_firmware_min' IS DISTINCT FROM m->>'vendor_firmware_max'
 OR NOT EXISTS(SELECT 1 FROM iot.gateway_hardware_profiles p WHERE p.hardware=m->>'target_hardware'
  AND p.vendor_firmware=m->>'vendor_firmware_min' AND p.status='ACTIVE')
$new$],
  ['operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)',
$old$ AND hardware='ED1-V2' AND vendor_firmware='2.1.6';
$old$,
$new$ AND hardware=m->>'target_hardware' AND vendor_firmware=m->>'vendor_firmware_min';
$new$],
  ['operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)',
$old$  VALUES(r.release_id,'ED1-V2','2.1.6',m,f) RETURNING$old$,
$new$  VALUES(r.release_id,m->>'target_hardware',m->>'vendor_firmware_min',m,f) RETURNING$new$],
  ['admin_rpc.gateway_install_bundles()',
$old$'package_sha256',r.package_sha256)),'[]')$old$,
$new$'package_sha256',r.package_sha256,
  'display_name',h.display_name,'network_mode',h.network_mode,'uid_source',h.uid_source,'bus_ids',h.bus_ids,
  'uname_machine',p.uname_machine,'min_free_bytes',p.min_free_bytes)),'[]')$new$],
  ['admin_rpc.gateway_install_bundles()',
$old$iot.sensor_app_releases r USING(release_id));$old$,
$new$iot.sensor_app_releases r USING(release_id)
  JOIN iot.gateway_hardware_profiles p ON p.hardware=b.hardware AND p.vendor_firmware=b.vendor_firmware AND p.status='ACTIVE'
  JOIN iot.gateway_hardware_models h ON h.hardware=b.hardware);$new$],
  ['admin_rpc.gateway_initial_install_bundles(uuid)',
$old$'package_sha256',r.package_sha256)),'[]')$old$,
$new$'package_sha256',r.package_sha256,
  'display_name',h.display_name,'network_mode',h.network_mode,'uid_source',h.uid_source,'bus_ids',h.bus_ids,
  'uname_machine',p.uname_machine,'min_free_bytes',p.min_free_bytes)),'[]')$new$],
  ['admin_rpc.gateway_initial_install_bundles(uuid)',
$old$iot.sensor_app_releases r USING(release_id));$old$,
$new$iot.sensor_app_releases r USING(release_id)
  JOIN iot.gateway_hardware_profiles p ON p.hardware=b.hardware AND p.vendor_firmware=b.vendor_firmware AND p.status='ACTIVE'
  JOIN iot.gateway_hardware_models h ON h.hardware=b.hardware);$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '130 被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '130 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;
COMMIT;
