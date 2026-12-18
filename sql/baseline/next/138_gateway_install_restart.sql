-- 138：装到一半的盒子别人能接着装；插上来先认盒子；安装包标出每个型号最新的一条。
--   （docs/plans/DEVICE_MANAGEMENT_STEPS234_PLAN_20261216.md Task 6）
-- 能被别人接手的只有：从没上线过、以前的会话都已收尾、没被平台停用、还在原来那口塘、在接手人范围内的同一台盒子。
-- 旧凭据在收尾时已停用，重开后准备安装时换成新的一版，旧的连不上。
--   改 8 个已有函数（6 个接入函数，2 个安装包列表）：取当前库的函数体，核对标记恰好出现 1 次后替换；对不上就中止，什么都不改。
--     CREATE OR REPLACE 保留属主、SECURITY DEFINER、search_path 和授权。
--   admin_rpc.gateway_onboarding_restart         重新开始装，只要“加盒子”
--   admin_rpc.gateway_hardware_lookup            按硬件摘要认盒子；别家的、没权限看的只说“登记过”
--   admin_rpc.gateway_initial_onboarding_others  这口塘里别人装到一半的：姓名、盒子名、阶段、到期、能否重开
--   admin_rpc.gateway_restart_prior、farm.gateway_retirement、farm.gateway_hardware_facts、
--   farm.onboarding_actor_name                   只给上面几个用，不授给登录角色
--   farm.gateway_unfinished_unit                 没装完的盒子登记在哪口塘；换塘时用来拦住装到别处
--   farm.gateway_retirement 和 Python collection_service.retirement() 是同一条规则，改一边要改另一边。
-- 依赖 130、132。和 134 都给 huahai_farm_iot_read_owner 授了 id、actor_id、expires_at、ready_at 四列：
-- 回退 138 时 134 还在就留着这四列；回退 134 会收走它们，所以要先回 138。
-- 不改已有数据，可重复执行。先执行本迁移，再上新代码；旧代码不受影响。
-- 回退：sql/baseline/next/rollback/138_gateway_install_restart_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 1. 已有函数 ─────────────────────────────────────────────────────────
DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.gateway_initial_onboarding_actor(uuid,boolean)',
$old$ SELECT * INTO p FROM farm.gateway_pond_targets WHERE onboarding_id=session_value;
 IF s.id IS NULL OR p.target_id IS NULL OR p.basis<>'REGISTERED_PLAN' OR p.recorded_by<>actor OR s.actor_id<>actor
  OR p.unit_id<>selected_unit OR p.gateway_id<>s.gateway_id OR p.station_id<>s.station_id OR p.recorded_at<s.created_at
  OR writing AND EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id) THEN
$old$,
$new$ -- 归属计划不可改，上面永远是第一次登记的人和会话；重开的会话按盒子找计划，本会话仍必须是本人的。
 SELECT * INTO p FROM farm.gateway_pond_targets WHERE gateway_id=s.gateway_id;
 IF s.id IS NULL OR p.target_id IS NULL OR p.basis<>'REGISTERED_PLAN' OR s.actor_id<>actor
  OR p.unit_id<>selected_unit OR p.station_id<>s.station_id
  OR p.onboarding_id IS NOT DISTINCT FROM s.id AND (p.recorded_by<>actor OR p.recorded_at<s.created_at)
  OR p.onboarding_id IS DISTINCT FROM s.id AND s.previous_session_id IS NULL
  OR writing AND EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id
   AND (other.phase NOT IN('CANCELLED','EXPIRED') OR other.ready_at IS NOT NULL)) THEN
$new$],
  ['admin_rpc.gateway_initial_onboarding_list(uuid,uuid)',
$old$ FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.id=p.onboarding_id
 WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN' AND p.recorded_by=actor
  AND s.actor_id=actor AND p.gateway_id=s.gateway_id AND p.recorded_at>=s.created_at
  AND (s.ready_at IS NOT NULL OR s.phase='READY' OR
   NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id)
$old$,
$new$ FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.gateway_id=p.gateway_id
 WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN'
  AND s.actor_id=actor AND s.station_id=p.station_id
  AND (p.onboarding_id=s.id AND p.recorded_by=actor AND p.recorded_at>=s.created_at
   OR p.onboarding_id IS DISTINCT FROM s.id AND s.previous_session_id IS NOT NULL)
  AND (s.ready_at IS NOT NULL OR s.phase='READY' OR
   NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.control_epoch>s.control_epoch)
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$    AND old.gateway_id=s.gateway_id AND old.actor_id=actor AND old.ready_at IS NULL
$old$,
$new$    AND old.gateway_id=s.gateway_id AND old.ready_at IS NULL
$new$],
  ['admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
$old$   AND old.gateway_id=s.gateway_id AND old.actor_id=actor
   AND old.phase IN ('CANCELLED','EXPIRED') AND old.ready_at IS NULL
   AND old.hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
$old$,
$new$   AND old.gateway_id=s.gateway_id
   AND old.phase IN ('CANCELLED','EXPIRED') AND old.ready_at IS NULL
   AND old.hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
  -- 重开的只能是同一台盒子：换一台来接，会把原来那台的登记和凭据挪给它。
  IF EXISTS(SELECT 1 FROM iot.gateway_onboardings old WHERE old.gateway_id=s.gateway_id AND old.id<>s.id
   AND old.hardware_hash<>encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
$new$],
  ['admin_rpc.gateway_initial_mqtt_guard(jsonb)',
$old$ IF s.phase<>'DETECTED' OR body IS DISTINCT FROM jsonb_build_object('gateway_id',s.gateway_id,'station_id',s.station_id,
   'action','ENROLL','expected_version',0,'reason','后台新网关接入')
  OR EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
$old$,
$new$ -- 没有凭据只能申请第一份；有凭据只能换掉上一条会话留下、已经停用的那一份（准备安装时刚从停用改成待换）。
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
$new$],
  ['admin_rpc.gateway_onboarding_review_actor(uuid)',
$old$  'action','ENROLL','expected_version',0,'reason','后台新网关接入'));
$old$,
$new$  'action',CASE WHEN EXISTS(SELECT 1 FROM iot.mqtt_identities i WHERE i.gateway_id=s.gateway_id) THEN 'ROTATE' ELSE 'ENROLL' END,
  'expected_version',coalesce((SELECT i.credential_version FROM iot.mqtt_identities i WHERE i.gateway_id=s.gateway_id),0),
  'reason','后台新网关接入'));
$new$],
  ['iot.mqtt_initial_retry_authorized(uuid)',
$old$   AND s.phase='PROVISIONING' AND s.actor_id=q.actor_id AND prior.actor_id=s.actor_id
$old$,
$new$   AND s.phase='PROVISIONING' AND s.actor_id=q.actor_id
$new$],
  ['iot.mqtt_initial_retry_authorized(uuid)',
$old$   AND original.action IN ('ENROLL','ROTATE') AND original.status='APPLIED'
$old$,
$new$   AND original.action IN ('ENROLL','ROTATE')
   -- 换到一半中断又取消的申请停在 FAILED；上一条会话已收尾，说明那一版也确认停用了。上线过的仍由最后一条挡住。
   AND (original.status='APPLIED' OR original.status='FAILED' AND original.id=prior.mqtt_request_id)
$new$],
  ['admin_rpc.gateway_install_bundles()',
$old$'min_free_bytes',p.min_free_bytes)),'[]')$old$,
$new$'min_free_bytes',p.min_free_bytes,
  'latest',NOT EXISTS(SELECT 1 FROM iot.gateway_install_bundles newer JOIN iot.sensor_app_releases nr USING(release_id)
   JOIN iot.gateway_hardware_profiles np ON np.hardware=newer.hardware AND np.vendor_firmware=newer.vendor_firmware AND np.status='ACTIVE'
   WHERE newer.hardware=b.hardware
    AND (nr.registered_at,newer.created_at,newer.bundle_id)>(r.registered_at,b.created_at,b.bundle_id)))),'[]')$new$],
  ['admin_rpc.gateway_initial_install_bundles(uuid)',
$old$'min_free_bytes',p.min_free_bytes)),'[]')$old$,
$new$'min_free_bytes',p.min_free_bytes,
  'latest',NOT EXISTS(SELECT 1 FROM iot.gateway_install_bundles newer JOIN iot.sensor_app_releases nr USING(release_id)
   JOIN iot.gateway_hardware_profiles np ON np.hardware=newer.hardware AND np.vendor_firmware=newer.vendor_firmware AND np.status='ACTIVE'
   WHERE newer.hardware=b.hardware
    AND (nr.registered_at,newer.created_at,newer.bundle_id)>(r.registered_at,b.created_at,b.bundle_id)))),'[]')$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '138 被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '138 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

-- ── 2. 只读帮手 ─────────────────────────────────────────────────────────
-- 行策略 farm_device_link_read 是 132 加的。这里补认盒子要用的列；密钥摘要、检测内容仍读不到。
GRANT SELECT (id, station_id, actor_id, hardware_hash, display_name, control_epoch, expires_at, ready_at)
  ON iot.gateway_onboardings TO huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION farm.onboarding_actor_name(session_value uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT u.display_name FROM iot.gateway_onboardings s JOIN iam.admin_users u ON u.user_id = s.actor_id
  WHERE s.id = session_value
$$;

CREATE OR REPLACE FUNCTION farm.gateway_retirement(target uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT CASE WHEN last.change_kind = 'RETIRE' THEN last.payload->>'disposition' END
  FROM (SELECT c.change_kind, c.payload
    FROM iot.gateways g JOIN iot.stations s USING (station_id)
    JOIN farm.collection_changes c ON c.organization_id = s.organization_id
    WHERE g.gateway_id = target
      AND c.resources @> jsonb_build_array(jsonb_build_object('kind', 'GATEWAY', 'id', target::text))
      AND c.operation <> 'VOID' AND c.change_kind IN ('DEPLOY', 'RETIRE')
      AND c.payload->>'gateway_id' = target::text
      AND NOT EXISTS (SELECT 1 FROM farm.collection_changes n WHERE n.supersedes_change_id = c.change_id)
    ORDER BY c.occurred_at DESC, c.change_id DESC LIMIT 1) last
$$;

-- 装过、但一次都没上线的盒子，返回登记时那口塘；上线过的、没有接入会话的、没有登记塘的、别家公司的都返回空。
CREATE OR REPLACE FUNCTION farm.gateway_unfinished_unit(target uuid) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT p.unit_id FROM farm.gateway_pond_targets p
  WHERE p.gateway_id = target AND p.basis = 'REGISTERED_PLAN' AND p.organization_id = farm.company()
    AND EXISTS (SELECT 1 FROM iot.gateway_onboardings s WHERE s.gateway_id = target)
    AND NOT EXISTS (SELECT 1 FROM iot.gateway_onboardings s WHERE s.gateway_id = target AND s.ready_at IS NOT NULL)
$$;

-- 别家公司的盒子只回 {"registered": true}，连编号都不往外带。
CREATE OR REPLACE FUNCTION farm.gateway_hardware_facts(uid_hash text, marker_session uuid, org uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE found_gateway uuid; result jsonb; last_station uuid;
BEGIN
 SELECT s.gateway_id INTO found_gateway FROM iot.gateway_onboardings s WHERE s.hardware_hash = uid_hash
  ORDER BY (s.phase NOT IN ('CANCELLED', 'EXPIRED')) DESC, (s.id IS NOT DISTINCT FROM marker_session) DESC,
   s.created_at DESC, s.control_epoch DESC LIMIT 1;
 IF found_gateway IS NULL THEN RETURN NULL; END IF;
 -- 盒子上写着的会话和硬件对不上：身份说不清，当作“登记过”。
 IF marker_session IS NOT NULL AND NOT EXISTS (SELECT 1 FROM iot.gateway_onboardings s
   WHERE s.id = marker_session AND s.hardware_hash = uid_hash) THEN
  RETURN jsonb_build_object('registered', true); END IF;
 IF NOT EXISTS (SELECT 1 FROM iot.gateways g JOIN iot.stations st USING (station_id)
   WHERE g.gateway_id = found_gateway AND st.organization_id = org) THEN
  RETURN jsonb_build_object('registered', true); END IF;
 SELECT d.station_id INTO last_station FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
   ON r.kind = 'GATEWAY' AND r.id = d.gateway_id AND r.timeline_version = d.version
  WHERE d.gateway_id = found_gateway ORDER BY d.valid_from DESC LIMIT 1;
 SELECT jsonb_build_object('registered', true, 'gateway_id', g.gateway_id, 'name', coalesce(g.display_name, s.display_name),
   'session_id', s.id, 'phase', s.phase, 'actor_id', s.actor_id, 'expires_at', s.expires_at,
   'ready', EXISTS (SELECT 1 FROM iot.gateway_onboardings r WHERE r.gateway_id = g.gateway_id AND r.ready_at IS NOT NULL),
   'retirement', farm.gateway_retirement(g.gateway_id), 'base_station_id', b.station_id, 'base_station_name', b.name,
   'unit_id', farm.collection_pond_assignment(g.gateway_id, clock_timestamp())->'unit_id') INTO result
  FROM iot.gateways g JOIN iot.stations b ON b.station_id = coalesce(last_station, g.station_id)
  JOIN LATERAL (SELECT o.id, o.phase, o.actor_id, o.expires_at, o.display_name FROM iot.gateway_onboardings o
    WHERE o.gateway_id = g.gateway_id
    ORDER BY (o.phase NOT IN ('CANCELLED', 'EXPIRED')) DESC, o.control_epoch DESC LIMIT 1) s ON true
  WHERE g.gateway_id = found_gateway;
 RETURN result;
END $$;

-- 能重开时返回要接着的那条会话，不能时返回空。有凭据时必须是发出那份凭据的会话，而且凭据已经停用。
-- 取消得太早的会话没换过凭据，所以不一定是最近一条。
CREATE OR REPLACE FUNCTION admin_rpc.gateway_restart_prior(target uuid) RETURNS iot.gateway_onboardings
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT old FROM iot.gateway_onboardings old JOIN iot.gateways g USING (gateway_id)
   LEFT JOIN iot.mqtt_identities i ON i.gateway_id = old.gateway_id
  WHERE old.gateway_id = target AND g.auth_status IN ('PENDING', 'ACTIVE')
   AND NOT EXISTS (SELECT 1 FROM iot.gateway_onboardings s WHERE s.gateway_id = target
     AND (s.phase NOT IN ('CANCELLED', 'EXPIRED') OR s.ready_at IS NOT NULL))
   AND (i.gateway_id IS NULL AND old.credential_version IS NULL
    OR i.status = 'REVOKED' AND i.sync_status = 'SYNCED' AND i.approval_id = old.mqtt_request_id
     AND i.credential_version = old.credential_version)
  ORDER BY old.control_epoch DESC LIMIT 1
$$;

-- ── 3. 给后台用的三个函数 ───────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.gateway_onboarding_restart(previous uuid, selected_unit uuid, name_value text,
    position_value text, key_hash_value text, trace uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'admin_rpc', 'farm', 'iam', 'iot' AS $$
DECLARE actor uuid; item jsonb; plan farm.gateway_pond_targets%ROWTYPE; old iot.gateway_onboardings%ROWTYPE;
 prior iot.gateway_onboardings%ROWTYPE; s iot.gateway_onboardings%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.create');
 SELECT * INTO old FROM iot.gateway_onboardings WHERE id=previous;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=old.gateway_id;
 IF old.id IS NULL OR plan.target_id IS NULL OR plan.basis<>'REGISTERED_PLAN' OR plan.unit_id<>selected_unit
  OR plan.station_id<>old.station_id OR NOT iam.capability_allows_station(old.station_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 item:=admin_rpc.pond_assert_gateway(old.gateway_id,selected_unit,'gateway.create');
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 PERFORM pg_advisory_xact_lock(hashtextextended(old.gateway_id::text,73211));
 SELECT * INTO s FROM iot.gateway_onboardings WHERE actor_id=actor AND key_hash=key_hash_value;
 IF FOUND THEN
  IF s.gateway_id<>old.gateway_id OR s.previous_session_id IS NULL OR s.display_name<>name_value
   OR s.install_position<>position_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
 ELSE
  IF EXISTS(SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id=old.gateway_id AND o.ready_at IS NOT NULL) THEN
   RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
  IF EXISTS(SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id=old.gateway_id
   AND o.phase NOT IN('CANCELLED','EXPIRED')) THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_ALREADY_STARTED'; END IF;
  prior:=admin_rpc.gateway_restart_prior(old.gateway_id);
  IF prior.id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
  INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,display_name,install_position,
    previous_session_id,previous_approval_id,previous_credential_version,control_epoch)
   VALUES(old.gateway_id,old.station_id,actor,key_hash_value,name_value,position_value,
    prior.id,prior.mqtt_request_id,prior.credential_version,
    (SELECT max(o.control_epoch)+1 FROM iot.gateway_onboardings o WHERE o.gateway_id=old.gateway_id)) RETURNING * INTO s;
  UPDATE iot.gateways SET display_name=name_value,install_position=position_value WHERE gateway_id=old.gateway_id;
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.onboarding.restart',
   'audit_event',jsonb_build_object('occurred_at',now(),'trace_id',trace,'reason_code','GATEWAY_ONBOARDING_RESTARTED',
    'station_id',s.station_id,'organization_id',item->>'organization_id')),
   'gateway_onboarding',s.id::text,iot.gateway_onboarding_json(prior),iot.gateway_onboarding_json(s));
 END IF;
 RETURN iot.gateway_onboarding_json(s)||jsonb_build_object('unit_id',selected_unit,'assignment_basis',plan.basis,
  'target_registered_at',plan.recorded_at,'control_eligible',false,'initial_access',true);
-- 同时点时，后到的等到锁后看的还是旧快照，由唯一索引挡住。按“可重试”报出去，后台用新快照重来：
-- 同一请求编号会拿到原结果，别人的会得到 ONBOARDING_ALREADY_STARTED。
EXCEPTION WHEN unique_violation THEN
 RAISE EXCEPTION 'HUAI_REASON:SERIALIZATION_CONFLICT' USING ERRCODE='serialization_failure';
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.gateway_initial_onboarding_others(station uuid, selected_unit uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'admin_rpc', 'farm', 'iam', 'iot' AS $$
DECLARE item jsonb; actor uuid;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.create');actor:=iam.require_capability('gateway.create');
 IF item->>'station_id' IS DISTINCT FROM station::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN(SELECT coalesce(jsonb_agg(jsonb_build_object('actor_name',farm.onboarding_actor_name(s.id),
   'display_name',coalesce(g.display_name,s.display_name),'phase',s.phase,'expires_at',s.expires_at,
   'restartable',(admin_rpc.gateway_restart_prior(s.gateway_id)).id IS NOT NULL) ORDER BY s.created_at DESC),'[]')
  FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.gateway_id=p.gateway_id
  JOIN iot.gateways g ON g.gateway_id=p.gateway_id
  WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN' AND s.actor_id<>actor
   AND NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id
    AND (other.control_epoch>s.control_epoch OR other.ready_at IS NOT NULL))
   AND farm.collection_pond_assignment(s.gateway_id,clock_timestamp())->>'unit_id'=selected_unit::text);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.gateway_hardware_lookup(selected_unit uuid, uid_hash text, marker_session uuid,
    has_identity boolean, trace uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'admin_rpc', 'farm', 'iam', 'iot' AS $$
DECLARE actor uuid; item jsonb; f jsonb; seen jsonb; place text;
 result jsonb:='{"state":"REGISTERED"}';
BEGIN
 IF uid_hash IS NULL OR uid_hash !~ '^[0-9a-f]{64}$' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 actor:=iam.require_capability('gateway.create');item:=admin_rpc.require_pond(selected_unit,'gateway.create');
 f:=farm.gateway_hardware_facts(uid_hash,marker_session,(item->>'organization_id')::uuid);
 IF f IS NULL THEN
  IF marker_session IS NULL AND has_identity IS NOT TRUE THEN result:='{"state":"NEW"}'; END IF;
 ELSIF f->>'gateway_id' IS NOT NULL THEN
  IF f->>'retirement' IS NOT NULL THEN
   -- 拆回的盒子不在任何塘，要管整个基地才看得到，和设备列表一致。
   IF iam.capability_allows_whole_station((f->>'base_station_id')::uuid) THEN
    IF f->>'retirement'='SCRAPPED' THEN result:='{"state":"SCRAPPED"}';
    ELSIF f->>'base_station_id'<>item->>'station_id' THEN
     result:=jsonb_build_object('state','DETACHED_OTHER_BASE','name',f->'name','station_name',f->'base_station_name');
    ELSIF (f->>'ready')::boolean THEN
     result:=jsonb_build_object('state','DETACHED_SAME_BASE','gateway_id',f->'gateway_id','name',f->'name','unfinished',false);
    ELSE
     -- 没上线过：盒子里没有能用的程序，只能先装回登记时那口塘，再接着装。
     SELECT farm.pond_admin_unit(p.unit_id,actor) INTO seen FROM farm.gateway_pond_targets p
      WHERE p.gateway_id=(f->>'gateway_id')::uuid AND p.basis='REGISTERED_PLAN' AND p.station_id=(f->>'base_station_id')::uuid;
     IF seen IS NOT NULL THEN
      result:=jsonb_build_object('state','DETACHED_SAME_BASE','gateway_id',f->'gateway_id','name',f->'name','unfinished',true,
       'unit_id',seen->'unit_id','unit_name',seen->'name');
     END IF;
    END IF;
   END IF;
  ELSE
   seen:=farm.pond_admin_unit((f->>'unit_id')::uuid,actor);
   IF seen IS NOT NULL AND iam.capability_allows_station((seen->>'station_id')::uuid) THEN
    IF (f->>'ready')::boolean THEN
     SELECT st.name||' · '||(seen->>'name') INTO place FROM iot.stations st WHERE st.station_id=(seen->>'station_id')::uuid;
     result:=jsonb_build_object('state','INSTALLED','gateway_id',f->'gateway_id','name',f->'name','place',place);
    ELSIF f->>'phase' NOT IN('CANCELLED','EXPIRED') THEN
     result:=CASE WHEN f->>'actor_id'=actor::text
      THEN jsonb_build_object('state','IN_PROGRESS_MINE','session_id',f->'session_id','unit_id',seen->'unit_id','unit_name',seen->'name')
      ELSE jsonb_build_object('state','IN_PROGRESS_OTHER','actor_name',farm.onboarding_actor_name((f->>'session_id')::uuid),
       'expires_at',f->'expires_at') END;
    ELSIF (has_identity IS NOT TRUE OR marker_session IS NOT NULL)
     AND (admin_rpc.gateway_restart_prior((f->>'gateway_id')::uuid)).id IS NOT NULL
     AND EXISTS(SELECT 1 FROM farm.gateway_pond_targets p WHERE p.gateway_id=(f->>'gateway_id')::uuid
      AND p.basis='REGISTERED_PLAN' AND p.unit_id=(seen->>'unit_id')::uuid) THEN
     result:=jsonb_build_object('state','RESTARTABLE','session_id',f->'session_id','name',f->'name',
      'unit_id',seen->'unit_id','unit_name',seen->'name');
    END IF;
   END IF;
  END IF;
 END IF;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.onboarding.lookup',
  'audit_event',jsonb_build_object('occurred_at',now(),'trace_id',trace,'reason_code','GATEWAY_LOOKUP_'||(result->>'state'),
   'station_id',item->>'station_id','organization_id',item->>'organization_id')),
  'gateway_hardware',uid_hash,NULL,result);
 RETURN result;
END $$;

-- ── 4. 属主和授权 ───────────────────────────────────────────────────────
ALTER FUNCTION farm.onboarding_actor_name(uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.gateway_retirement(uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.gateway_unfinished_unit(uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.gateway_hardware_facts(text,uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION admin_rpc.gateway_restart_prior(uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.gateway_onboarding_restart(uuid,uuid,text,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.gateway_initial_onboarding_others(uuid,uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.gateway_hardware_lookup(uuid,text,uuid,boolean,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION farm.onboarding_actor_name(uuid), farm.gateway_retirement(uuid),
  farm.gateway_unfinished_unit(uuid),
  farm.gateway_hardware_facts(text,uuid,uuid), admin_rpc.gateway_restart_prior(uuid),
  admin_rpc.gateway_onboarding_restart(uuid,uuid,text,text,text,uuid),
  admin_rpc.gateway_initial_onboarding_others(uuid,uuid),
  admin_rpc.gateway_hardware_lookup(uuid,text,uuid,boolean,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.onboarding_actor_name(uuid), farm.gateway_hardware_facts(text,uuid,uuid)
  TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION farm.gateway_unfinished_unit(uuid) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_onboarding_restart(uuid,uuid,text,text,text,uuid),
  admin_rpc.gateway_initial_onboarding_others(uuid,uuid),
  admin_rpc.gateway_hardware_lookup(uuid,text,uuid,boolean,uuid) TO huahai_admin_login;

COMMIT;
