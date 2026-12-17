-- 回退 138：8 个函数换回原文，删掉新加的 8 个函数，收回补的列授权（134 还在时留下它也要用的四列）。不动任何数据，可重复执行。
-- 先把后台切回不调用新函数的版本，再执行本文件；要回 134、132、130 的先回 138。
-- 已经由别人重开、还没装完的会话留着，但续不下去：只能等它到期或取消。回退前最好先确认没有这种会话。
-- 已经装好的不受影响。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 后面的迁移还要用这里的函数：它们还在就先退它们，不然它们的功能会跟着坏
DO $later$
DECLARE still text;
BEGIN
  SELECT string_agg(number, '、' ORDER BY number DESC) INTO still FROM (VALUES
    ('146', to_regprocedure('iot.mqtt_extend_identity_auto(uuid)') IS NOT NULL),
    ('141', to_regprocedure('admin_rpc.platform_gateway_versions()') IS NOT NULL)) AS later(number, there) WHERE there;
  IF still IS NOT NULL THEN
    RAISE EXCEPTION '138 回退被拒绝：% 还在，按编号从大到小先退', still USING ERRCODE = '55000'; END IF;
END $later$;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.gateway_initial_onboarding_actor(uuid,boolean)',
$old$ -- 归属计划不可改，上面永远是第一次登记的人和会话；重开的会话按盒子找计划，本会话仍必须是本人的。
 SELECT * INTO p FROM farm.gateway_pond_targets WHERE gateway_id=s.gateway_id;
 IF s.id IS NULL OR p.target_id IS NULL OR p.basis<>'REGISTERED_PLAN' OR s.actor_id<>actor
  OR p.unit_id<>selected_unit OR p.station_id<>s.station_id
  OR p.onboarding_id IS NOT DISTINCT FROM s.id AND (p.recorded_by<>actor OR p.recorded_at<s.created_at)
  OR p.onboarding_id IS DISTINCT FROM s.id AND s.previous_session_id IS NULL
  OR writing AND EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id
   AND (other.phase NOT IN('CANCELLED','EXPIRED') OR other.ready_at IS NOT NULL)) THEN
$old$,
$new$ SELECT * INTO p FROM farm.gateway_pond_targets WHERE onboarding_id=session_value;
 IF s.id IS NULL OR p.target_id IS NULL OR p.basis<>'REGISTERED_PLAN' OR p.recorded_by<>actor OR s.actor_id<>actor
  OR p.unit_id<>selected_unit OR p.gateway_id<>s.gateway_id OR p.station_id<>s.station_id OR p.recorded_at<s.created_at
  OR writing AND EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id) THEN
$new$],
  ['admin_rpc.gateway_initial_onboarding_list(uuid,uuid)',
$old$ FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.gateway_id=p.gateway_id
 WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN'
  AND s.actor_id=actor AND s.station_id=p.station_id
  AND (p.onboarding_id=s.id AND p.recorded_by=actor AND p.recorded_at>=s.created_at
   OR p.onboarding_id IS DISTINCT FROM s.id AND s.previous_session_id IS NOT NULL)
  AND (s.ready_at IS NOT NULL OR s.phase='READY' OR
   NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.control_epoch>s.control_epoch)
$old$,
$new$ FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.id=p.onboarding_id
 WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN' AND p.recorded_by=actor
  AND s.actor_id=actor AND p.gateway_id=s.gateway_id AND p.recorded_at>=s.created_at
  AND (s.ready_at IS NOT NULL OR s.phase='READY' OR
   NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id)
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$    AND old.gateway_id=s.gateway_id AND old.ready_at IS NULL
$old$,
$new$    AND old.gateway_id=s.gateway_id AND old.actor_id=actor AND old.ready_at IS NULL
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$   AND old.gateway_id=s.gateway_id
   AND old.phase IN ('CANCELLED','EXPIRED') AND old.ready_at IS NULL
   AND old.hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
  -- 重开的只能是同一台盒子：换一台来接，会把原来那台的登记和凭据挪给它。
  IF EXISTS(SELECT 1 FROM iot.gateway_onboardings old WHERE old.gateway_id=s.gateway_id AND old.id<>s.id
   AND old.hardware_hash<>encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
$old$,
$new$   AND old.gateway_id=s.gateway_id AND old.actor_id=actor
   AND old.phase IN ('CANCELLED','EXPIRED') AND old.ready_at IS NULL
   AND old.hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
$new$],
  ['admin_rpc.gateway_initial_mqtt_guard(jsonb)',
$old$ -- 没有凭据只能申请第一份；有凭据只能换掉上一条会话留下、已经停用的那一份（准备安装时刚从停用改成待换）。
 IF s.phase<>'DETECTED' OR NOT (
   body IS NOT DISTINCT FROM jsonb_build_object('gateway_id',s.gateway_id,'station_id',s.station_id,
    'action','ENROLL','expected_version',0,'reason','后台新网关接入')
   AND NOT EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id)
  OR s.previous_session_id IS NOT NULL
   AND body IS NOT DISTINCT FROM jsonb_build_object('gateway_id',s.gateway_id,'station_id',s.station_id,
    'action','ROTATE','expected_version',s.previous_credential_version,'reason','后台新网关接入')
   AND EXISTS(SELECT 1 FROM iot.mqtt_identities i WHERE i.gateway_id=s.gateway_id AND i.status='PENDING'
    AND i.sync_status='SYNCED' AND i.approval_id=s.previous_approval_id
    AND i.credential_version=s.previous_credential_version)) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
$old$,
$new$ IF s.phase<>'DETECTED' OR body IS DISTINCT FROM jsonb_build_object('gateway_id',s.gateway_id,'station_id',s.station_id,
   'action','ENROLL','expected_version',0,'reason','后台新网关接入')
  OR EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
$new$],
  ['admin_rpc.gateway_onboarding_review_actor(uuid)',
$old$  'action',CASE WHEN EXISTS(SELECT 1 FROM iot.mqtt_identities i WHERE i.gateway_id=s.gateway_id) THEN 'ROTATE' ELSE 'ENROLL' END,
  'expected_version',coalesce((SELECT i.credential_version FROM iot.mqtt_identities i WHERE i.gateway_id=s.gateway_id),0),
  'reason','后台新网关接入'));
$old$,
$new$  'action','ENROLL','expected_version',0,'reason','后台新网关接入'));
$new$],
  ['iot.mqtt_initial_retry_authorized(uuid)',
$old$   AND s.phase='PROVISIONING' AND s.actor_id=q.actor_id
$old$,
$new$   AND s.phase='PROVISIONING' AND s.actor_id=q.actor_id AND prior.actor_id=s.actor_id
$new$],
  ['iot.mqtt_initial_retry_authorized(uuid)',
$old$   AND original.action IN ('ENROLL','ROTATE')
   -- 换到一半中断又取消的申请停在 FAILED；上一条会话已收尾，说明那一版也确认停用了。上线过的仍由最后一条挡住。
   AND (original.status='APPLIED' OR original.status='FAILED' AND original.id=prior.mqtt_request_id)
$old$,
$new$   AND original.action IN ('ENROLL','ROTATE') AND original.status='APPLIED'
$new$],
  ['admin_rpc.gateway_install_bundles()',
$old$'min_free_bytes',p.min_free_bytes,
  'latest',NOT EXISTS(SELECT 1 FROM iot.gateway_install_bundles newer JOIN iot.sensor_app_releases nr USING(release_id)
   JOIN iot.gateway_hardware_profiles np ON np.hardware=newer.hardware AND np.vendor_firmware=newer.vendor_firmware AND np.status='ACTIVE'
   WHERE newer.hardware=b.hardware
    AND (nr.registered_at,newer.created_at,newer.bundle_id)>(r.registered_at,b.created_at,b.bundle_id)))),'[]')$old$,
$new$'min_free_bytes',p.min_free_bytes)),'[]')$new$],
  ['admin_rpc.gateway_initial_install_bundles(uuid)',
$old$'min_free_bytes',p.min_free_bytes,
  'latest',NOT EXISTS(SELECT 1 FROM iot.gateway_install_bundles newer JOIN iot.sensor_app_releases nr USING(release_id)
   JOIN iot.gateway_hardware_profiles np ON np.hardware=newer.hardware AND np.vendor_firmware=newer.vendor_firmware AND np.status='ACTIVE'
   WHERE newer.hardware=b.hardware
    AND (nr.registered_at,newer.created_at,newer.bundle_id)>(r.registered_at,b.created_at,b.bundle_id)))),'[]')$old$,
$new$'min_free_bytes',p.min_free_bytes)),'[]')$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '138 回退被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '138 回退被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

DROP FUNCTION IF EXISTS admin_rpc.gateway_hardware_lookup(uuid,text,uuid,boolean,uuid);
DROP FUNCTION IF EXISTS admin_rpc.gateway_initial_onboarding_others(uuid,uuid);
DROP FUNCTION IF EXISTS admin_rpc.gateway_onboarding_restart(uuid,uuid,text,text,text,uuid);
DROP FUNCTION IF EXISTS admin_rpc.gateway_restart_prior(uuid);
DROP FUNCTION IF EXISTS farm.gateway_hardware_facts(text,uuid,uuid);
DROP FUNCTION IF EXISTS farm.gateway_unfinished_unit(uuid);
DROP FUNCTION IF EXISTS farm.gateway_retirement(uuid);
DROP FUNCTION IF EXISTS farm.onboarding_actor_name(uuid);
REVOKE SELECT (station_id, hardware_hash, display_name, control_epoch)
  ON iot.gateway_onboardings FROM huahai_farm_iot_read_owner;
DO $$ BEGIN
 IF to_regprocedure('farm.device_box_facts(uuid[])') IS NULL THEN  -- 134 的函数
  REVOKE SELECT (id, actor_id, expires_at, ready_at) ON iot.gateway_onboardings FROM huahai_farm_iot_read_owner;
 END IF;
END $$;

COMMIT;
