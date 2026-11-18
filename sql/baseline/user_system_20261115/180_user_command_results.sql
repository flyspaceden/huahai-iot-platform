BEGIN;
CREATE FUNCTION admin_rpc.read_user_command_result(target_text text,kind_value text,key_hash character)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; target uuid; route_value text; expected_action text; expected_type text;
 stored iam.idempotency_requests%ROWTYPE; original jsonb; current_value jsonb;
BEGIN
 actor:=iam.require_capability('iam.role.assign');
 BEGIN target:=target_text::uuid; EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END;
 IF NOT iam.iam_actor_can_manage(actor,target,now()) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF key_hash IS NULL OR key_hash::text !~ '^[a-f0-9]{64}$' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF kind_value='role-grant' THEN
  expected_action:='iam.role.assign';expected_type:='admin_user';
  route_value:='iam.role.assign|/api/iot/admin/v1/users/'||target_text||'/roles';
 ELSIF kind_value='access-maintenance' THEN
  expected_action:='iam.access.maintain';expected_type:='admin_user_access';
  route_value:='iam.access.maintain|/api/iot/admin/v1/users/'||target_text||'/access-changes';
 ELSE RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 SELECT * INTO stored FROM iam.idempotency_requests i WHERE i.actor_id=actor AND i.route_key=route_value AND i.idempotency_key_hash=key_hash;
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF stored.status<>'SUCCEEDED' THEN RETURN jsonb_build_object('is_lookup',true,'result_state','PENDING','kind',kind_value,'target_user_id',target); END IF;
 original:=stored.response_ref::jsonb;
 IF original->>'action' IS DISTINCT FROM expected_action OR original->>'object_type' IS DISTINCT FROM expected_type
 OR original->>'object_id' IS DISTINCT FROM target::text OR original->>'created_by' IS DISTINCT FROM actor::text THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
 current_value:=admin_rpc.change_request_json((original->>'request_id')::uuid);
 IF current_value IS NOT NULL AND (current_value->>'object_id' IS DISTINCT FROM target::text OR current_value->>'action' IS DISTINCT FROM expected_action
  OR current_value->>'object_type' IS DISTINCT FROM expected_type OR current_value->>'created_by' IS DISTINCT FROM actor::text) THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
 RETURN jsonb_build_object('is_lookup',true,'result_state','SUCCEEDED','kind',kind_value,'target_user_id',target,
  'original_request',original,'current_request',current_value,'request_id',original->>'request_id',
  'request_ref','/api/iot/admin/v1/change-requests/'||(original->>'request_id'));
END $$;
ALTER FUNCTION admin_rpc.read_user_command_result(text,text,character) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.read_user_command_result(text,text,character) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.read_user_command_result(text,text,character) TO huahai_admin_login;
COMMIT;
