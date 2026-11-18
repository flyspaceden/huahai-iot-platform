BEGIN;
CREATE OR REPLACE FUNCTION admin_rpc.assert_iam_role_request(request_value iam.change_requests, checked_at timestamp with time zone)
 RETURNS void
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam'
AS $function$
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
BEGIN
  IF request_value.action<>'iam.role.assign' OR request_value.object_type<>'admin_user'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  IF encode(public.digest(request_value.payload::text,'sha256'),'hex')<>request_value.payload_hash
    OR encode(public.digest(jsonb_build_object('organization_ids',orgs,'station_ids',stations)::text,'sha256'),'hex')<>request_value.scope_hash
    OR encode(public.digest(admin_rpc.iam_user_snapshot(request_value.object_id::uuid)::text,'sha256'),'hex')<>request_value.evidence_hash
    OR (SELECT version FROM iam.admin_users WHERE user_id=request_value.object_id::uuid)<>request_value.base_version
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF NOT iam.iam_actor_can_manage(request_value.created_by,request_value.object_id::uuid,checked_at)
    OR NOT iam.iam_actor_can_delegate(request_value.created_by,request_value.payload->>'role_code',
      orgs,stations,valid_until_value,checked_at)
    OR NOT iam.iam_actor_can_manage(request_value.intended_applier_id,request_value.object_id::uuid,checked_at)
    OR NOT iam.iam_actor_can_delegate(request_value.intended_applier_id,request_value.payload->>'role_code',
      orgs,stations,valid_until_value,checked_at)
    THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
END $function$
;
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
  -- 机构管理员可先分配公司身份；空基地明确为不新增基地权限。
  IF request_value.payload->>'role_code'='ORG_ADMIN' AND cardinality(stations)=0 THEN
    -- 旧式不受限账号已有组织权限时，不因新增角色静默收窄其他组织。
    IF NOT iam.station_scope_is_restricted(request_value.object_id::uuid)
      AND EXISTS(SELECT 1 FROM iam.user_organization_scopes WHERE user_id=request_value.object_id::uuid
        AND (valid_until IS NULL OR valid_until>occurred_at))
      AND EXISTS(SELECT 1 FROM iam.user_roles WHERE user_id=request_value.object_id::uuid
        AND (valid_until IS NULL OR valid_until>occurred_at))
    THEN RAISE EXCEPTION 'HUAI_REASON:EXPLICIT_STATION_SCOPE_REQUIRED'; END IF;
    UPDATE iam.admin_users SET station_scope_restricted=true WHERE user_id=request_value.object_id::uuid;
  END IF;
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
CREATE OR REPLACE FUNCTION iam.enforce_assignment_history()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog'
AS $function$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'role and scope assignments are retained history';
  END IF;
  IF (to_jsonb(NEW) - 'valid_until') IS DISTINCT FROM
     (to_jsonb(OLD) - 'valid_until') THEN
    RAISE EXCEPTION 'only valid_until may close an assignment';
  END IF;
  IF current_user='huahai_admin_rpc_owner' AND TG_TABLE_SCHEMA='iam'
   AND TG_TABLE_NAME IN ('user_organization_scopes','user_station_scopes')
   AND NEW.valid_until=greatest(now(),OLD.valid_from)
   AND (OLD.valid_until IS NULL OR NEW.valid_until<OLD.valid_until) THEN
    RETURN NEW;
  END IF;
  IF OLD.valid_until IS NOT NULL AND NEW.valid_until IS DISTINCT FROM OLD.valid_until THEN
    RAISE EXCEPTION 'closed assignment cannot be reopened or rewritten';
  END IF;
  IF NEW.valid_until IS NULL OR NEW.valid_until <= now() THEN
    RAISE EXCEPTION 'assignment closure must use a future valid_until';
  END IF;
  RETURN NEW;
END
$function$
;
CREATE OR REPLACE FUNCTION iam.change_request_visible(request_id_value uuid)
 RETURNS boolean
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $function$
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE actor UUID;
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=request_id_value;
  SELECT capability.actor_id INTO actor FROM iam.request_capabilities capability
    WHERE capability.backend_pid=pg_backend_pid() AND capability.transaction_id=txid_current()
      AND capability.action='change_request.read';
  IF request_value.request_id IS NULL OR actor IS NULL THEN RETURN false; END IF;
  IF EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=actor AND role.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR')
      AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    THEN RETURN true; END IF;
  IF request_value.action='iam.role.assign' THEN
    orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(
      request_value.payload->'organization_ids') value ORDER BY value::uuid);
    stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(
      request_value.payload->'station_ids') value ORDER BY value::uuid);
    valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
    RETURN iam.iam_actor_can_manage(actor,request_value.object_id::uuid,now())
      AND iam.iam_actor_can_delegate(actor,request_value.payload->>'role_code',
        orgs,stations,valid_until_value,now());
  END IF;
  RETURN request_value.organization_id IS NOT NULL
    AND iam.capability_allows(request_value.organization_id,request_value.station_id);
END $function$
;
DROP FUNCTION admin_rpc.create_user_access_change_request(uuid,text,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb);
DROP FUNCTION iam.access_maintenance_authorized(uuid,uuid,jsonb,timestamptz);
DROP FUNCTION iam.access_maintenance_phone_verified(uuid);
DROP FUNCTION iam.access_maintenance_owner_scope_allowed(uuid,uuid[]);
REVOKE UPDATE(valid_until) ON iam.user_roles,iam.user_organization_scopes,iam.user_station_scopes FROM huahai_admin_data_rpc_owner;
COMMIT;
