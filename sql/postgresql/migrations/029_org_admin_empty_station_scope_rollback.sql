BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
DO $guard$ BEGIN IF encode(public.digest(pg_get_functiondef('admin_rpc.apply_user_role_change_request(uuid,uuid,character,timestamptz,jsonb)'::regprocedure),'sha256'),'hex') <> 'a98f9d81330edbc86bf94414173d8c386a6e4ad95a9c0f6d5b4b364a36a61039' THEN RAISE EXCEPTION 'IAM scope function changed; recheck before applying'; END IF; END $guard$;
CREATE OR REPLACE FUNCTION admin_rpc.apply_user_role_change_request(identifier uuid, actor_value uuid, supplied_payload_hash character, occurred_at timestamp with time zone, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam'
AS $function$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE role_id_value UUID;
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
DECLARE result JSONB; DECLARE result_hash CHAR(64); DECLARE cached JSONB;
BEGIN actor:=iam.require_capability('iam.role.assign');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.status='APPLIED' OR EXISTS(SELECT 1 FROM iam.change_request_applications
    WHERE request_id=identifier) THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF actor<>actor_value OR (actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) OR actor<>request_value.intended_applier_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash<>supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.change_request_reviews review WHERE review.request_id=identifier
    AND review.reviewer_id=actor AND review.decision='APPROVE' AND review.payload_hash=request_value.payload_hash
    AND review.scope_hash=request_value.scope_hash AND review.evidence_hash=request_value.evidence_hash
    AND review.base_version=request_value.base_version AND review.intended_applier_id=actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  SELECT role_id INTO role_id_value FROM iam.roles WHERE role_code=request_value.payload->>'role_code'
    AND status='ACTIVE' AND is_system;
  IF role_id_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  INSERT INTO iam.user_roles(user_id,role_id,valid_from,valid_until,granted_by,change_request_id)
    VALUES(request_value.object_id::uuid,role_id_value,occurred_at,valid_until_value,
      request_value.created_by,identifier);
  INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,valid_until,granted_by,change_request_id)
    SELECT request_value.object_id::uuid,value,occurred_at,valid_until_value,request_value.created_by,identifier
    FROM unnest(orgs) value;
  INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until,granted_by,change_request_id)
    SELECT request_value.object_id::uuid,value,occurred_at,valid_until_value,request_value.created_by,identifier
    FROM unnest(stations) value;
  UPDATE iam.admin_users SET updated_at=updated_at WHERE user_id=request_value.object_id::uuid;
  PERFORM admin_rpc.revoke_user_sessions(request_value.object_id::uuid,occurred_at);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.managed_user_json(request_value.object_id::uuid));
  result_hash:=encode(public.digest(result::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash,apply_result_ref=request_value.object_id WHERE request_id=identifier;
  PERFORM iam.consume_applied_change_request(identifier,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,actor,result_hash);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.managed_user_json(request_value.object_id::uuid));
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',request_value.object_id,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $function$
;
COMMIT;
