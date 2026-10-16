-- 仅扩展当前MQTT原函数的授权谓词，保留008/012/014的源策略、审批与设备证明。
BEGIN;
DO $migration$
DECLARE definition text; original text; insertion text; replacement text;
BEGIN
 IF to_regprocedure('admin_rpc.mqtt_request(jsonb,text,uuid)') IS NULL
 OR to_regprocedure('admin_rpc.mqtt_submit(jsonb,text,uuid)') IS NULL
 OR to_regprocedure('admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid)') IS NULL
 OR to_regprocedure('admin_rpc.mqtt_station(uuid)') IS NULL
 OR to_regprocedure('iot.mqtt_require_device_rotation_proof()') IS NULL THEN
  RAISE NOTICE 'MQTT_FUNCTION_GRANTS_SKIPPED_SOURCE_NOT_INSTALLED'; RETURN;
 END IF;
 EXECUTE $function$
 CREATE OR REPLACE FUNCTION iam.mqtt_function_grant(actor uuid,target_station uuid,permission text)
 RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $body$
  SELECT EXISTS(SELECT 1 FROM iot.stations s
   JOIN iam.request_capabilities c ON c.station_id=s.station_id
   JOIN iam.admin_sessions session USING(session_id)
   WHERE s.station_id=target_station AND c.backend_pid=pg_backend_pid() AND c.transaction_id=txid_current()
    AND c.actor_id=actor AND permission IN ('gateway:update','gateway:activate')
    AND c.action IN ('gateway.read',CASE WHEN permission='gateway:update' THEN 'gateway.update' ELSE 'gateway.activate' END)
    AND iam.capability_allows_station(target_station)
    AND iam.function_override(actor,s.organization_id,permission) IS TRUE
    AND (permission='gateway:update' OR
      iam.function_action_eligible(actor,s.organization_id,target_station,permission,ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN'])
      AND session.mfa_assurance IN ('TOTP','RECOVERY_CODE')))
 $body$
 $function$;
 ALTER FUNCTION iam.mqtt_function_grant(uuid,uuid,text) OWNER TO huahai_admin_rpc_owner;
 REVOKE ALL ON FUNCTION iam.mqtt_function_grant(uuid,uuid,text) FROM PUBLIC,huahai_admin_login;
 GRANT EXECUTE ON FUNCTION iam.mqtt_function_grant(uuid,uuid,text) TO huahai_admin_data_rpc_owner;

 EXECUTE $function$
 CREATE OR REPLACE FUNCTION admin_rpc.mqtt_action_scope(selected_action text,selected_station uuid,selected_request uuid)
 RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $body$
 DECLARE actor uuid; target uuid; result jsonb;
 BEGIN
  IF selected_action IS NULL OR selected_action NOT IN ('gateway.update','gateway.activate')
   OR (selected_station IS NULL)=(selected_request IS NULL) THEN RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_INVALID'; END IF;
  actor:=iam.require_capability(selected_action);
  IF NOT EXISTS(SELECT 1 FROM iam.request_capabilities c WHERE c.backend_pid=pg_backend_pid()
   AND c.transaction_id=txid_current() AND c.actor_id=actor AND c.action=selected_action)
   THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  target:=selected_station;
  IF selected_request IS NOT NULL THEN
   SELECT station_id INTO target FROM iot.mqtt_admin_requests WHERE id=selected_request;
  END IF;
  SELECT jsonb_build_object('station_id',s.station_id,'organization_id',s.organization_id)
   INTO result FROM iot.stations s WHERE s.station_id=target AND iam.capability_allows_station(s.station_id);
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
 END
 $body$
 $function$;
 ALTER FUNCTION admin_rpc.mqtt_action_scope(text,uuid,uuid) OWNER TO huahai_admin_data_rpc_owner;
 REVOKE ALL ON FUNCTION admin_rpc.mqtt_action_scope(text,uuid,uuid) FROM PUBLIC;
 GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_action_scope(text,uuid,uuid) TO huahai_admin_login;

 definition:=pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure);
 IF position('iam.mqtt_function_grant(actor,station' IN definition)=0 THEN
  original:=$old$IF NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
  AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR')) THEN
  RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
 END IF;$old$;
  insertion:=$old$act:=body->>'action'; expected:=(body->>'expected_version')::integer;$old$;
  IF position(original IN definition)=0 OR position(insertion IN definition)=0 THEN
   RAISE EXCEPTION 'MQTT function grant request baseline mismatch'; END IF;
  replacement:=replace(original,') THEN',') AND NOT iam.mqtt_function_grant(actor,station,''gateway:update'') THEN');
  definition:=replace(definition,original,'');
  EXECUTE replace(definition,insertion,insertion||E'\n '||replacement);
 END IF;

 definition:=pg_get_functiondef('admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid)'::regprocedure);
 IF position('iam.mqtt_function_grant(actor,item.station_id' IN definition)=0 THEN
  original:=$old$IF decision<>'CANCEL' AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
  AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')) THEN
  RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;$old$;
  insertion:=$old$IF NOT FOUND OR NOT iam.capability_allows_station(item.station_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;$old$;
  IF position(original IN definition)=0 OR position(insertion IN definition)=0 THEN
   RAISE EXCEPTION 'MQTT function grant decision baseline mismatch'; END IF;
  replacement:=replace(original,') THEN',') AND NOT iam.mqtt_function_grant(actor,item.station_id,''gateway:activate'') THEN');
  definition:=replace(definition,original,'');
  EXECUTE replace(definition,insertion,insertion||E'\n '||replacement);
 END IF;

 -- 外层保留当前完整站点投影（含自然过期续期/凭据迁移），只补动作可用性。
 IF to_regprocedure('admin_rpc.mqtt_station_before_function_grants(uuid)') IS NULL THEN
  ALTER FUNCTION admin_rpc.mqtt_station(uuid) RENAME TO mqtt_station_before_function_grants;
  REVOKE ALL ON FUNCTION admin_rpc.mqtt_station_before_function_grants(uuid) FROM PUBLIC,huahai_admin_login;
 ELSIF position('admin_rpc.mqtt_station_before_function_grants(target)' IN
   pg_get_functiondef('admin_rpc.mqtt_station(uuid)'::regprocedure))=0 THEN
  RAISE EXCEPTION 'MQTT source wrapper changed after function grants; explicit compatibility migration required';
 END IF;
 EXECUTE $function$
 CREATE OR REPLACE FUNCTION admin_rpc.mqtt_station(target uuid) RETURNS jsonb
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $body$
 DECLARE result jsonb; actor uuid; organization uuid; requester boolean; reviewer boolean; requests jsonb;
 BEGIN
  actor:=iam.require_capability('gateway.read');
  result:=admin_rpc.mqtt_station_before_function_grants(target);
  SELECT organization_id INTO organization FROM iot.stations WHERE station_id=target;
  requester:=iam.function_row_allows(actor,organization,'gateway.update') AND
   (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
    WHERE ur.user_id=actor AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
     AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'))
    OR iam.mqtt_function_grant(actor,target,'gateway:update'));
  reviewer:=iam.function_row_allows(actor,organization,'gateway.activate') AND
   (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
    WHERE ur.user_id=actor AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
     AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN'))
    OR iam.mqtt_function_grant(actor,target,'gateway:activate'));
  SELECT coalesce(jsonb_agg(item||jsonb_build_object('actions',coalesce(item->'actions','{}'::jsonb)||
   jsonb_build_object('review',reviewer AND (item->>'actor_id'<>actor::text
     OR item#>>'{actions,review}'='true') AND item->>'status'='PENDING_REVIEW'))),'[]'::jsonb)
   INTO requests FROM jsonb_array_elements(coalesce(result->'requests','[]'::jsonb)) item;
  RETURN result||jsonb_build_object('requests',requests,'permission_actions_verified',true,
   'actions',coalesce(result->'actions','{}'::jsonb)||jsonb_build_object('request',requester AND result#>>'{actions,request}'='true'));
 END
 $body$
 $function$;
 ALTER FUNCTION admin_rpc.mqtt_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
 REVOKE ALL ON FUNCTION admin_rpc.mqtt_station(uuid) FROM PUBLIC;
 GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_station(uuid) TO huahai_admin_login;
END
$migration$;
COMMIT;
