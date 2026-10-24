-- 新增权限仅完成本人新盒的不可变初始会话，不授予旧盒修改或重新初始化。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION admin_rpc.gateway_initial_onboarding_actor(session_value uuid,writing boolean) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE actor uuid;selected_unit uuid;s iot.gateway_onboardings%ROWTYPE;p farm.gateway_pond_targets%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.create');
 selected_unit:=nullif(current_setting('farm.request_unit_id',true),'')::uuid;
 IF selected_unit IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:POND_REQUIRED'; END IF;
 SELECT * INTO s FROM iot.gateway_onboardings WHERE id=session_value;
 SELECT * INTO p FROM farm.gateway_pond_targets WHERE onboarding_id=session_value;
 IF s.id IS NULL OR p.target_id IS NULL OR p.basis<>'REGISTERED_PLAN' OR p.recorded_by<>actor OR s.actor_id<>actor
  OR p.unit_id<>selected_unit OR p.gateway_id<>s.gateway_id OR p.station_id<>s.station_id OR p.recorded_at<s.created_at
  OR EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM admin_rpc.pond_assert_gateway(s.gateway_id,selected_unit,'gateway.create');
 IF writing THEN
  PERFORM pg_advisory_xact_lock(hashtextextended(s.gateway_id::text,73211));
  SELECT * INTO s FROM iot.gateway_onboardings WHERE id=session_value FOR UPDATE;
  IF s.ready_at IS NOT NULL OR s.expires_at<=clock_timestamp() OR s.phase IN('READY','CANCEL_PENDING','CANCELLED','EXPIRED') THEN
   RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_SESSION_CLOSED'; END IF;
 END IF;
 RETURN actor;
END $$;
CREATE FUNCTION admin_rpc.gateway_initial_mqtt_guard(body jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot AS $$
DECLARE actor uuid;s iot.gateway_onboardings%ROWTYPE;selected_session uuid;
BEGIN
 selected_session:=nullif(current_setting('farm.initial_onboarding_id',true),'')::uuid;
 actor:=admin_rpc.gateway_initial_onboarding_actor(selected_session,true);
 SELECT * INTO s FROM iot.gateway_onboardings WHERE id=selected_session;
 IF s.phase<>'DETECTED' OR body IS DISTINCT FROM jsonb_build_object('gateway_id',s.gateway_id,'station_id',s.station_id,
   'action','ENROLL','expected_version',0,'reason','后台新网关接入')
  OR EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
 RETURN actor;
END $$;
CREATE FUNCTION admin_rpc.gateway_onboarding_review_actor(gateway uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor uuid;s iot.gateway_onboardings%ROWTYPE;
BEGIN
 BEGIN RETURN iam.require_capability('gateway.update');
 EXCEPTION WHEN raise_exception THEN NULL; END;
 SELECT * INTO s FROM iot.gateway_onboardings WHERE id=nullif(current_setting('farm.initial_onboarding_id',true),'')::uuid;
 actor:=admin_rpc.gateway_initial_mqtt_guard(jsonb_build_object('gateway_id',gateway,'station_id',s.station_id,
  'action','ENROLL','expected_version',0,'reason','后台新网关接入'));
 IF s.gateway_id IS DISTINCT FROM gateway THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN actor;
END $$;

-- 复制已安装的原状态机，仅替换本窄入口的授权与内部调用；原函数/设备验证保持原样。
DO $migration$
DECLARE definition text;original text;start_at integer;end_at integer;
BEGIN
 definition:=pg_get_functiondef('admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)'::regprocedure);
 original:=$old$actor:=iam.require_capability('gateway.update');$old$;
 IF position(original IN definition)=0 OR position('request_value:=admin_rpc.mqtt_submit' IN definition)=0 THEN
  RAISE EXCEPTION '096 onboarding core baseline mismatch'; END IF;
 definition:=replace(definition,'admin_rpc.gateway_onboarding_mutate_pre_pond_084(', 'admin_rpc.gateway_initial_onboarding_mutate_core(');
 definition:=replace(definition,original,'actor:=admin_rpc.gateway_initial_onboarding_actor(target,true);');
 definition:=replace(definition,'request_value:=admin_rpc.mqtt_submit','request_value:=admin_rpc.gateway_initial_mqtt_submit');
 EXECUTE definition;

 definition:=pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure);
 original:=$old$actor:=iam.require_capability('gateway.update');$old$;
 IF position(original IN definition)=0 THEN RAISE EXCEPTION '096 mqtt request actor baseline mismatch'; END IF;
 definition:=replace(definition,'admin_rpc.mqtt_request(', 'admin_rpc.gateway_initial_mqtt_request(');
 definition:=replace(definition,original,'actor:=admin_rpc.gateway_initial_mqtt_guard(body);');
 start_at:=position('IF NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)' IN definition);
 end_at:=position($old$RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';$old$ IN definition);
 IF start_at=0 OR end_at<start_at OR end_at-start_at>1200 THEN RAISE EXCEPTION '096 mqtt role baseline mismatch'; END IF;
 end_at:=end_at+position('END IF;' IN substring(definition FROM end_at))+length('END IF;')-1;
 definition:=substring(definition FROM 1 FOR start_at-1)||substring(definition FROM end_at);
 EXECUTE definition;

 IF to_regprocedure('admin_rpc.mqtt_submit(jsonb,text,uuid)') IS NULL THEN
  IF iot.simple_device_management_enabled() THEN RAISE EXCEPTION '096 incomplete open mqtt baseline'; END IF;
  EXECUTE $closed$
   CREATE FUNCTION admin_rpc.gateway_initial_mqtt_submit(body jsonb,idempotency_hash text,trace uuid) RETURNS jsonb
   LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot AS $body$
   BEGIN
    IF iot.simple_device_management_enabled() THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_NOT_CONFIGURED'; END IF;
    PERFORM admin_rpc.gateway_initial_mqtt_guard(body);
    RETURN admin_rpc.gateway_initial_mqtt_request(body,idempotency_hash,trace);
   END $body$
  $closed$;
 ELSE
  definition:=pg_get_functiondef('admin_rpc.mqtt_submit(jsonb,text,uuid)'::regprocedure);
  IF position(original IN definition)=0 OR position('answer:=admin_rpc.mqtt_request' IN definition)=0 THEN
   RAISE EXCEPTION '096 mqtt submit baseline mismatch'; END IF;
  definition:=replace(definition,'admin_rpc.mqtt_submit(', 'admin_rpc.gateway_initial_mqtt_submit(');
  definition:=replace(definition,original,'actor:=admin_rpc.gateway_initial_mqtt_guard(body);');
  definition:=replace(definition,'answer:=admin_rpc.mqtt_request','answer:=admin_rpc.gateway_initial_mqtt_request');
  EXECUTE definition;
 END IF;

 IF to_regprocedure('iot.mqtt_review_policy_guard()') IS NOT NULL THEN
 definition:=pg_get_functiondef('iot.mqtt_review_policy_guard()'::regprocedure);
 original:=$old$NEW.actor_id<>iam.require_capability('gateway.update')$old$;
 IF position(original IN definition)>0 THEN
  EXECUTE replace(definition,original,'NEW.actor_id IS DISTINCT FROM admin_rpc.gateway_onboarding_review_actor(NEW.gateway_id)');
 ELSIF position('DIRECT_LOGIN' IN definition)>0 THEN RAISE EXCEPTION '096 mqtt direct policy baseline mismatch'; END IF;
 END IF;
END
$migration$;

CREATE FUNCTION admin_rpc.gateway_initial_onboarding_get(session_value uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot AS $$
BEGIN
 PERFORM admin_rpc.gateway_initial_onboarding_actor(session_value,false);
 RETURN(SELECT iot.gateway_onboarding_json(s)||jsonb_build_object('initial_access',true) FROM iot.gateway_onboardings s WHERE id=session_value);
END $$;
CREATE FUNCTION admin_rpc.gateway_initial_onboarding_list(station uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE item jsonb;actor uuid;rows jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.create');actor:=iam.require_capability('gateway.create');
 IF item->>'station_id' IS DISTINCT FROM station::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(iot.gateway_onboarding_json(s)||jsonb_build_object('initial_access',true) ORDER BY s.created_at DESC),'[]') INTO rows
 FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.id=p.onboarding_id
 WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN' AND p.recorded_by=actor
  AND s.actor_id=actor AND p.gateway_id=s.gateway_id AND p.recorded_at>=s.created_at
  AND NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id)
  AND farm.collection_pond_assignment(s.gateway_id,clock_timestamp())->>'unit_id'=selected_unit::text;
 RETURN rows;
END $$;
CREATE FUNCTION admin_rpc.gateway_initial_install_bundles(session_value uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot AS $$
BEGIN
 PERFORM admin_rpc.gateway_initial_onboarding_actor(session_value,false);
 RETURN(SELECT coalesce(jsonb_agg(jsonb_build_object('bundle_id',b.bundle_id,'hardware',b.hardware,
  'vendor_firmware',b.vendor_firmware,'version',r.version,'package_sha256',r.package_sha256)),'[]')
  FROM iot.gateway_install_bundles b JOIN iot.sensor_app_releases r USING(release_id));
END $$;
CREATE FUNCTION admin_rpc.gateway_initial_onboarding_mutate(target uuid,expected bigint,operation text,body jsonb,key_hash_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.gateway_initial_onboarding_actor(target,true);
 PERFORM set_config('farm.initial_onboarding_id',target::text,true);
 RETURN admin_rpc.gateway_initial_onboarding_mutate_core(target,expected,operation,body,key_hash_value,trace);
END $$;
DO $$ DECLARE signature text; BEGIN
 FOREACH signature IN ARRAY ARRAY[
 'gateway_initial_onboarding_actor(uuid,boolean)','gateway_initial_mqtt_guard(jsonb)','gateway_onboarding_review_actor(uuid)',
 'gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)',
 'gateway_initial_mqtt_request(jsonb,text,uuid)','gateway_initial_mqtt_submit(jsonb,text,uuid)',
 'gateway_initial_onboarding_get(uuid)','gateway_initial_onboarding_list(uuid,uuid)','gateway_initial_install_bundles(uuid)',
 'gateway_initial_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.'||signature||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.'||signature||' FROM PUBLIC,huahai_admin_login';
 END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_initial_onboarding_get(uuid),admin_rpc.gateway_initial_onboarding_list(uuid,uuid),admin_rpc.gateway_initial_install_bundles(uuid),
 admin_rpc.gateway_initial_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid) TO huahai_admin_login;
COMMIT;
