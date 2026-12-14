-- 回退 130：5 个函数换回原文、安装包恢复两条写死的 CHECK、删外键、检测函数和两张名单表。
-- 顺序：先回代码（装机服务、下发配置服务、后台），再回 131，最后回 130。
-- 回代码之前先确认没有 ED2 装机记录处于 INSTALLING 或 WAITING_DEVICE：旧 handle_hello 会把 ED2 盒子记成 ED1-V2 / 2.1.6；
-- 同理，装机服务和下发配置服务没有都跑新代码时，不得登记 ED2 安装包。
-- 有下面任何一种就拒绝，什么都不改；那之后只能往前修：
--   · ED1-V2 以外的安装包或装机记录（130 之前不可能有）；
--   · ED1-V1、ED1-V2 以外的能力行（这两种 130 之前就有，回退不影响它们）。
-- 可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

LOCK TABLE iot.gateway_onboardings, iot.gateway_install_bundles, iot.sensor_app_gateway_capabilities
  IN SHARE ROW EXCLUSIVE MODE;
DO $$
DECLARE bundles bigint; sessions bigint; capabilities bigint;
BEGIN
  -- 131 的 iot.gateway_bus_ids 要读型号名单；先删名单，所有配置读取和保存都会报错
  IF to_regprocedure('iot.gateway_bus_ids(uuid)') IS NOT NULL THEN
    RAISE EXCEPTION '130 回退被拒绝：131 还在，请先执行 131_gateway_multi_bus_down.sql'; END IF;
  SELECT count(*) INTO bundles FROM iot.gateway_install_bundles WHERE hardware <> 'ED1-V2';
  SELECT count(*) INTO sessions FROM iot.gateway_onboardings WHERE probe->>'hardware' <> 'ED1-V2';
  SELECT count(*) INTO capabilities FROM iot.sensor_app_gateway_capabilities
    WHERE hardware NOT IN ('ED1-V1', 'ED1-V2');
  IF bundles + sessions + capabilities > 0 THEN
    RAISE EXCEPTION '130 回退被拒绝：已有新型号的安装包 % 个、装机记录 % 条、能力行 % 条',
      bundles, sessions, capabilities USING ERRCODE = 'P0001';
  END IF;
END $$;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)',
$old$  IF NOT iot.gateway_probe_accepted(body)
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$'
$old$,
$new$  IF body->>'vendor_firmware' IS DISTINCT FROM '2.1.6' OR body->>'hardware' IS DISTINCT FROM 'ED1-V2'
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$' OR coalesce((body->>'free_bytes')::bigint,0)<524288
$new$],
  ['admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)',
$old$      OR NOT iot.gateway_probe_accepted(s.probe) THEN
$old$,
$new$      OR s.probe->>'hardware'<>'ED1-V2' OR s.probe->>'vendor_firmware'<>'2.1.6'
      OR coalesce((s.probe->>'free_bytes')::bigint,0)<524288 THEN
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$  IF NOT iot.gateway_probe_accepted(body)
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$'
$old$,
$new$  IF body->>'vendor_firmware' IS DISTINCT FROM '2.1.6' OR body->>'hardware' IS DISTINCT FROM 'ED1-V2'
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$' OR coalesce((body->>'free_bytes')::bigint,0)<524288
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$      OR NOT iot.gateway_probe_accepted(s.probe) THEN
$old$,
$new$      OR s.probe->>'hardware'<>'ED1-V2' OR s.probe->>'vendor_firmware'<>'2.1.6'
      OR coalesce((s.probe->>'free_bytes')::bigint,0)<524288 THEN
$new$],
  ['operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)',
$old$ OR m->>'vendor_firmware_min' IS DISTINCT FROM m->>'vendor_firmware_max'
 OR NOT EXISTS(SELECT 1 FROM iot.gateway_hardware_profiles p WHERE p.hardware=m->>'target_hardware'
  AND p.vendor_firmware=m->>'vendor_firmware_min' AND p.status='ACTIVE')
$old$,
$new$ OR m->>'target_hardware' IS DISTINCT FROM 'ED1-V2'
 OR m->>'vendor_firmware_min' IS DISTINCT FROM '2.1.6'
 OR m->>'vendor_firmware_max' IS DISTINCT FROM '2.1.6'
$new$],
  ['operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)',
$old$ AND hardware=m->>'target_hardware' AND vendor_firmware=m->>'vendor_firmware_min';
$old$,
$new$ AND hardware='ED1-V2' AND vendor_firmware='2.1.6';
$new$],
  ['operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)',
$old$  VALUES(r.release_id,m->>'target_hardware',m->>'vendor_firmware_min',m,f) RETURNING$old$,
$new$  VALUES(r.release_id,'ED1-V2','2.1.6',m,f) RETURNING$new$],
  ['admin_rpc.gateway_install_bundles()',
$old$'package_sha256',r.package_sha256,
  'display_name',h.display_name,'network_mode',h.network_mode,'uid_source',h.uid_source,'bus_ids',h.bus_ids,
  'uname_machine',p.uname_machine,'min_free_bytes',p.min_free_bytes)),'[]')$old$,
$new$'package_sha256',r.package_sha256)),'[]')$new$],
  ['admin_rpc.gateway_install_bundles()',
$old$iot.sensor_app_releases r USING(release_id)
  JOIN iot.gateway_hardware_profiles p ON p.hardware=b.hardware AND p.vendor_firmware=b.vendor_firmware AND p.status='ACTIVE'
  JOIN iot.gateway_hardware_models h ON h.hardware=b.hardware);$old$,
$new$iot.sensor_app_releases r USING(release_id));$new$],
  ['admin_rpc.gateway_initial_install_bundles(uuid)',
$old$'package_sha256',r.package_sha256,
  'display_name',h.display_name,'network_mode',h.network_mode,'uid_source',h.uid_source,'bus_ids',h.bus_ids,
  'uname_machine',p.uname_machine,'min_free_bytes',p.min_free_bytes)),'[]')$old$,
$new$'package_sha256',r.package_sha256)),'[]')$new$],
  ['admin_rpc.gateway_initial_install_bundles(uuid)',
$old$iot.sensor_app_releases r USING(release_id)
  JOIN iot.gateway_hardware_profiles p ON p.hardware=b.hardware AND p.vendor_firmware=b.vendor_firmware AND p.status='ACTIVE'
  JOIN iot.gateway_hardware_models h ON h.hardware=b.hardware);$old$,
$new$iot.sensor_app_releases r USING(release_id));$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '130 回退被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '130 回退被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

ALTER TABLE iot.gateway_install_bundles
  DROP CONSTRAINT IF EXISTS gateway_install_bundles_profile_fkey,
  DROP CONSTRAINT IF EXISTS gateway_install_bundles_hardware_check,
  DROP CONSTRAINT IF EXISTS gateway_install_bundles_vendor_firmware_check,
  ADD CONSTRAINT gateway_install_bundles_hardware_check CHECK (hardware = 'ED1-V2'),
  ADD CONSTRAINT gateway_install_bundles_vendor_firmware_check CHECK (vendor_firmware = '2.1.6');
DROP FUNCTION IF EXISTS iot.gateway_probe_accepted(jsonb);
DROP TABLE IF EXISTS iot.gateway_hardware_profiles;
DROP TABLE IF EXISTS iot.gateway_hardware_models;
COMMIT;
