-- 本人首次接入完成后只读原会话历史；设备换塘不改变原塘记录，写仍按当前塘核验。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE OR REPLACE FUNCTION admin_rpc.gateway_initial_onboarding_actor(session_value uuid,writing boolean) RETURNS uuid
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
  OR writing AND EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM admin_rpc.require_pond(selected_unit,'gateway.create');
 IF writing THEN
  PERFORM admin_rpc.pond_assert_gateway(s.gateway_id,selected_unit,'gateway.create');
  PERFORM pg_advisory_xact_lock(hashtextextended(s.gateway_id::text,73211));
  SELECT * INTO s FROM iot.gateway_onboardings WHERE id=session_value FOR UPDATE;
  IF s.ready_at IS NOT NULL OR s.expires_at<=clock_timestamp() OR s.phase IN('READY','CANCEL_PENDING','CANCELLED','EXPIRED') THEN
   RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_SESSION_CLOSED'; END IF;
 END IF;
 RETURN actor;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.gateway_initial_onboarding_list(station uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE item jsonb;actor uuid;rows jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.create');actor:=iam.require_capability('gateway.create');
 IF item->>'station_id' IS DISTINCT FROM station::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(iot.gateway_onboarding_json(s)||jsonb_build_object('initial_access',true) ORDER BY s.created_at DESC),'[]') INTO rows
 FROM farm.gateway_pond_targets p JOIN iot.gateway_onboardings s ON s.id=p.onboarding_id
 WHERE p.unit_id=selected_unit AND p.station_id=station AND p.basis='REGISTERED_PLAN' AND p.recorded_by=actor
  AND s.actor_id=actor AND p.gateway_id=s.gateway_id AND p.recorded_at>=s.created_at
  AND (s.ready_at IS NOT NULL OR s.phase='READY' OR
   NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings other WHERE other.gateway_id=s.gateway_id AND other.id<>s.id)
   AND farm.collection_pond_assignment(s.gateway_id,clock_timestamp())->>'unit_id'=selected_unit::text);
 RETURN rows;
END $$;
ALTER FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) RENAME TO pond_request_guard_pre_initial_history_098;
REVOKE ALL ON FUNCTION admin_rpc.pond_request_guard_pre_initial_history_098(uuid,text,text,text,boolean,uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.pond_request_guard(selected_unit uuid,resource_kind text,identifier text,action_value text,writing boolean,expected_actor uuid DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor uuid;item jsonb;gateway uuid;
BEGIN
 IF resource_kind<>'INITIAL_ONBOARDING' THEN
  RETURN admin_rpc.pond_request_guard_pre_initial_history_098(selected_unit,resource_kind,identifier,action_value,writing,expected_actor); END IF;
 IF writing OR action_value IS DISTINCT FROM 'gateway.create' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action_value);
 IF expected_actor IS NOT NULL AND actor<>expected_actor THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REQUIRED'; END IF;
 item:=admin_rpc.require_pond(selected_unit,action_value);
 PERFORM set_config('farm.request_unit_id',selected_unit::text,true),set_config('farm.request_admin_id',actor::text,true);
 PERFORM admin_rpc.gateway_initial_onboarding_actor(identifier::uuid,false);
 SELECT s.gateway_id INTO gateway FROM iot.gateway_onboardings s WHERE s.id=identifier::uuid;
 PERFORM set_config('farm.request_gateway_id',gateway::text,true),set_config('farm.request_read_operation_kind','',true),set_config('farm.request_read_operation_id','',true);
 RETURN item||jsonb_build_object('gateway_id',gateway,'historical_operation_read',true);
END $$;
ALTER FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) TO huahai_admin_login;
COMMIT;
