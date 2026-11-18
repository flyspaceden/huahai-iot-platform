BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
DO $$ BEGIN IF encode(public.digest(pg_get_functiondef('admin_rpc.assert_iam_role_request(iam.change_requests,timestamptz)'::regprocedure),'sha256'),'hex') <> '4ba177510659ce75a95b80425480e7e11d33814847cad332ece294cf26b19357' THEN RAISE EXCEPTION 'IAM prerequisite drift: assert_iam_role_request'; END IF; END $$;
DO $$ BEGIN IF encode(public.digest(pg_get_functiondef('admin_rpc.apply_user_role_change_request(uuid,uuid,character,timestamptz,jsonb)'::regprocedure),'sha256'),'hex') <> 'a98f9d81330edbc86bf94414173d8c386a6e4ad95a9c0f6d5b4b364a36a61039' THEN RAISE EXCEPTION 'IAM prerequisite drift: apply_user_role_change_request'; END IF; END $$;
DO $$ BEGIN IF encode(public.digest(pg_get_functiondef('iam.enforce_assignment_history()'::regprocedure),'sha256'),'hex') <> 'f67c4f78f819e9adb1349d045ac932d8a034c3e9657133d610a3348636e55a79' THEN RAISE EXCEPTION 'IAM prerequisite drift: enforce_assignment_history'; END IF; END $$;
DO $$ BEGIN IF encode(public.digest(pg_get_functiondef('iam.change_request_visible(uuid)'::regprocedure),'sha256'),'hex') <> '3db2261eae2c9d322ec715b0a463d523b0315c7a42bfd38445f5775650435e59' THEN RAISE EXCEPTION 'IAM prerequisite drift: change_request_visible'; END IF; END $$;
DO $$ BEGIN
 IF has_column_privilege('huahai_admin_data_rpc_owner','iam.user_roles','valid_until','UPDATE')
  OR has_column_privilege('huahai_admin_data_rpc_owner','iam.user_organization_scopes','valid_until','UPDATE')
  OR has_column_privilege('huahai_admin_data_rpc_owner','iam.user_station_scopes','valid_until','UPDATE')
 THEN RAISE EXCEPTION 'IAM maintenance column privilege drift'; END IF;
 IF to_regprocedure('iam.access_maintenance_authorized(uuid,uuid,jsonb,timestamptz)') IS NOT NULL
  OR to_regprocedure('iam.access_maintenance_phone_verified(uuid)') IS NOT NULL
  OR to_regprocedure('iam.access_maintenance_owner_scope_allowed(uuid,uuid[])') IS NOT NULL
  OR to_regprocedure('admin_rpc.create_user_access_change_request(uuid,text,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb)') IS NOT NULL
 THEN RAISE EXCEPTION 'IAM maintenance function name already occupied'; END IF;
END $$;
GRANT UPDATE(valid_until) ON iam.user_roles,iam.user_organization_scopes,iam.user_station_scopes TO huahai_admin_data_rpc_owner;
-- 原手机号认证服务拥有者只返回既有证明是否有效，不向管理域暴露手机号或hash。
-- PHONE_CHANGED本身不含hash，须与原受保护改号形成的当前password-enabled映射合取。
CREATE OR REPLACE FUNCTION iam.access_maintenance_phone_verified(target uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND
  (u.login_name NOT LIKE 'sms\_%' ESCAPE '\' OR EXISTS(
   SELECT 1 FROM iam.phone_identities identity WHERE identity.user_id=target AND
    (EXISTS(SELECT 1 FROM iam.phone_invitations invite
      JOIN iam.change_requests original ON original.request_id=invite.change_request_id
      WHERE invite.user_id=target AND invite.phone_hash=identity.phone_hash AND invite.accepted_at IS NOT NULL
      AND original.action='iam.role.assign' AND original.object_type='admin_user'
      AND original.object_id=target::text AND original.status='APPLIED')
     OR (NOT identity.password_disabled AND EXISTS(SELECT 1 FROM iam.phone_auth_audit proof WHERE proof.user_id=target AND proof.action='PHONE_CHANGED'))))))
$$;
ALTER FUNCTION iam.access_maintenance_phone_verified(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.access_maintenance_phone_verified(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.access_maintenance_phone_verified(uuid) TO huahai_admin_data_rpc_owner;
-- 最高任命表保留原RLS/表权限；管理域只取得是否可移除组织范围的布尔判断。
CREATE OR REPLACE FUNCTION iam.access_maintenance_owner_scope_allowed(target uuid,orgs uuid[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT orgs IS NOT NULL AND NOT EXISTS(SELECT 1 FROM iam.company_permission_owners owner
  WHERE owner.user_id=target AND owner.state='ACTIVE' AND (NOT owner.organization_id=ANY(orgs)
   OR NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes scope WHERE scope.user_id=target
    AND scope.organization_id=owner.organization_id AND scope.valid_from<=now()
    AND (scope.valid_until IS NULL OR scope.valid_until>now()))))
$$;
ALTER FUNCTION iam.access_maintenance_owner_scope_allowed(uuid,uuid[]) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.access_maintenance_owner_scope_allowed(uuid,uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.access_maintenance_owner_scope_allowed(uuid,uuid[]) TO huahai_admin_data_rpc_owner;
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
  IF current_user='huahai_admin_data_rpc_owner' AND TG_TABLE_SCHEMA='iam'
    AND TG_TABLE_NAME IN ('user_roles','user_organization_scopes','user_station_scopes')
    AND NEW.valid_until=now() AND OLD.valid_from<now()
    AND (OLD.valid_until IS NULL OR NEW.valid_until<OLD.valid_until)
    AND EXISTS(SELECT 1 FROM iam.change_requests request
      WHERE request.action='iam.access.maintain' AND request.object_type='admin_user_access'
      AND request.object_id=OLD.user_id::text AND request.status='APPROVED' AND request.expires_at>now()
      AND request.intended_applier_id=iam.require_capability('iam.role.assign')
      AND ((TG_TABLE_NAME='user_roles' AND request.payload->>'operation'='REVOKE_ROLE'
        AND request.payload->>'role_code'=(SELECT role_code FROM iam.roles WHERE role_id=(to_jsonb(OLD)->>'role_id')::uuid))
       OR (TG_TABLE_NAME='user_organization_scopes' AND request.payload->>'operation'='REPLACE_SCOPES'
        AND NOT request.payload->'organization_ids' @> jsonb_build_array(to_jsonb(OLD)->>'organization_id'))
       OR (TG_TABLE_NAME='user_station_scopes' AND request.payload->>'operation'='REPLACE_SCOPES'
        AND NOT request.payload->'station_ids' @> jsonb_build_array(to_jsonb(OLD)->>'station_id')))) THEN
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
-- 沿用账号共用scope；不按角色推断scope归属。
CREATE OR REPLACE FUNCTION iam.access_maintenance_authorized(actor uuid,target uuid,payload jsonb,checked_at timestamptz)
RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE orgs uuid[]; stations uuid[]; until_value timestamptz; code text;
BEGIN
 IF NOT iam.access_maintenance_phone_verified(target) THEN RETURN false; END IF;
 IF actor=target OR NOT iam.iam_actor_can_manage(actor,target,checked_at) THEN RETURN false; END IF;
 orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(payload->'organization_ids') value ORDER BY value::uuid);
 stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(payload->'station_ids') value ORDER BY value::uuid);
 until_value:=nullif(payload->>'valid_until','')::timestamptz;
 IF payload->>'operation'='REVOKE_ROLE' THEN
  RETURN EXISTS(SELECT 1 FROM iam.user_roles b JOIN iam.roles r USING(role_id)
   WHERE b.user_id=target AND r.role_code=payload->>'role_code' AND b.valid_from<=checked_at
   AND (b.valid_until IS NULL OR b.valid_until>checked_at))
   AND iam.iam_actor_can_delegate(actor,payload->>'role_code',orgs,stations,until_value,checked_at);
 ELSIF payload->>'operation'='REPLACE_SCOPES' THEN
  IF NOT iam.access_maintenance_owner_scope_allowed(target,orgs)
    THEN RAISE EXCEPTION 'HUAI_REASON:COMPANY_OWNER_REQUIRES_HANDOFF'; END IF;
  FOR code IN SELECT DISTINCT r.role_code FROM iam.user_roles b JOIN iam.roles r USING(role_id)
   WHERE b.user_id=target AND b.valid_from<=checked_at AND (b.valid_until IS NULL OR b.valid_until>checked_at)
  LOOP
   IF NOT iam.iam_actor_can_delegate(actor,code,orgs,stations,until_value,checked_at) THEN RETURN false; END IF;
  END LOOP;
  RETURN iam.iam_actor_can_delegate(actor,'VIEWER',orgs,stations,until_value,checked_at);
 END IF;
 RETURN false;
END $$;
REVOKE ALL ON FUNCTION iam.access_maintenance_authorized(uuid,uuid,jsonb,timestamptz) FROM PUBLIC;

ALTER FUNCTION iam.access_maintenance_authorized(uuid,uuid,jsonb,timestamptz) OWNER TO huahai_admin_data_rpc_owner;

GRANT EXECUTE ON FUNCTION iam.access_maintenance_authorized(uuid,uuid,jsonb,timestamptz) TO huahai_admin_rpc_owner;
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
  IF request_value.action='iam.access.maintain' AND request_value.object_type='admin_user_access' THEN
    RETURN iam.access_maintenance_authorized(actor,request_value.object_id::uuid,request_value.payload,now());
  END IF;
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
CREATE OR REPLACE FUNCTION admin_rpc.assert_iam_role_request(request_value iam.change_requests, checked_at timestamp with time zone)
 RETURNS void
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam'
AS $function$
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
BEGIN
  IF NOT ((request_value.action='iam.role.assign' AND request_value.object_type='admin_user' AND NOT request_value.payload ? 'operation') OR (request_value.action='iam.access.maintain' AND request_value.object_type='admin_user_access' AND request_value.payload->>'operation' IN ('REVOKE_ROLE','REPLACE_SCOPES')))
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  IF encode(public.digest(request_value.payload::text,'sha256'),'hex')<>request_value.payload_hash
    OR encode(public.digest(jsonb_build_object('organization_ids',orgs,'station_ids',stations)::text,'sha256'),'hex')<>request_value.scope_hash
    OR encode(public.digest(admin_rpc.iam_user_snapshot(request_value.object_id::uuid)::text,'sha256'),'hex')<>request_value.evidence_hash
    OR (SELECT version FROM iam.admin_users WHERE user_id=request_value.object_id::uuid)<>request_value.base_version
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF request_value.payload ? 'operation' THEN
    IF NOT iam.access_maintenance_authorized(request_value.created_by,request_value.object_id::uuid,request_value.payload,checked_at)
      OR NOT iam.access_maintenance_authorized(request_value.intended_applier_id,request_value.object_id::uuid,request_value.payload,checked_at)
      THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
  ELSE
  IF NOT iam.iam_actor_can_manage(request_value.created_by,request_value.object_id::uuid,checked_at)
    OR NOT iam.iam_actor_can_delegate(request_value.created_by,request_value.payload->>'role_code',
      orgs,stations,valid_until_value,checked_at)
    OR NOT iam.iam_actor_can_manage(request_value.intended_applier_id,request_value.object_id::uuid,checked_at)
    OR NOT iam.iam_actor_can_delegate(request_value.intended_applier_id,request_value.payload->>'role_code',
      orgs,stations,valid_until_value,checked_at)
    THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
  END IF;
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
DECLARE before_value JSONB; DECLARE result JSONB; DECLARE result_hash CHAR(64); DECLARE cached JSONB;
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
  before_value:=admin_rpc.managed_user_json(request_value.object_id::uuid);
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  SELECT role_id INTO role_id_value FROM iam.roles WHERE role_code=request_value.payload->>'role_code'
    AND status='ACTIVE' AND is_system;
  IF role_id_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  IF request_value.payload->>'operation'='REVOKE_ROLE' THEN
    -- 保留其他角色及账号共用范围；仅终止当前选中角色的有效绑定。
    PERFORM pg_advisory_xact_lock(481731,1);
    IF request_value.payload->>'role_code'='PLATFORM_SUPER_ADMIN' AND NOT EXISTS(
      SELECT 1 FROM iam.admin_users u JOIN iam.user_roles b USING(user_id) JOIN iam.roles r USING(role_id)
      WHERE u.user_id<>request_value.object_id::uuid AND u.status='ACTIVE' AND u.mfa_status='ENROLLED'
      AND r.role_code='PLATFORM_SUPER_ADMIN' AND b.valid_from<=occurred_at
      AND (b.valid_until IS NULL OR b.valid_until>occurred_at)
    ) THEN RAISE EXCEPTION 'HUAI_REASON:LAST_PLATFORM_ADMIN_REQUIRED'; END IF;
    IF EXISTS(SELECT 1 FROM iam.user_roles WHERE user_id=request_value.object_id::uuid AND role_id=role_id_value
      AND (valid_until IS NULL OR valid_until>occurred_at) AND valid_from>=now())
      THEN RAISE EXCEPTION 'HUAI_REASON:FUTURE_AUTHORIZATION_REQUIRES_REVIEW'; END IF;
    UPDATE iam.user_roles SET valid_until=now() WHERE user_id=request_value.object_id::uuid
      AND role_id=role_id_value AND valid_from<now() AND (valid_until IS NULL OR valid_until>occurred_at);
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_BINDING_MISSING'; END IF;
  ELSIF request_value.payload->>'operation'='REPLACE_SCOPES' THEN
    -- 删除项只结束当前有效期；保留项不重写原有效期，新项才使用本次期限。
    IF EXISTS(SELECT 1 FROM iam.user_organization_scopes WHERE user_id=request_value.object_id::uuid
       AND (valid_until IS NULL OR valid_until>occurred_at) AND valid_from>=now())
      OR EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=request_value.object_id::uuid
       AND (valid_until IS NULL OR valid_until>occurred_at) AND valid_from>=now())
      THEN RAISE EXCEPTION 'HUAI_REASON:FUTURE_AUTHORIZATION_REQUIRES_REVIEW'; END IF;
    IF EXISTS(SELECT 1 FROM unnest(stations) id WHERE NOT EXISTS(SELECT 1 FROM iot.stations s
      WHERE s.station_id=id AND s.organization_id=ANY(orgs)))
      THEN RAISE EXCEPTION 'HUAI_REASON:USER_SCOPE_INVALID'; END IF;
    UPDATE iam.user_organization_scopes SET valid_until=now() WHERE user_id=request_value.object_id::uuid
      AND NOT organization_id=ANY(orgs) AND valid_from<now() AND (valid_until IS NULL OR valid_until>occurred_at);
    UPDATE iam.user_station_scopes SET valid_until=now() WHERE user_id=request_value.object_id::uuid
      AND NOT station_id=ANY(stations) AND valid_from<now() AND (valid_until IS NULL OR valid_until>occurred_at);
    INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,valid_until,granted_by,change_request_id)
      SELECT request_value.object_id::uuid,id,occurred_at,valid_until_value,request_value.created_by,identifier FROM unnest(orgs) id
      WHERE NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes b WHERE b.user_id=request_value.object_id::uuid
       AND b.organization_id=id AND b.valid_from<=occurred_at AND (b.valid_until IS NULL OR b.valid_until>occurred_at));
    INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until,granted_by,change_request_id)
      SELECT request_value.object_id::uuid,id,occurred_at,valid_until_value,request_value.created_by,identifier FROM unnest(stations) id
      WHERE NOT EXISTS(SELECT 1 FROM iam.user_station_scopes b WHERE b.user_id=request_value.object_id::uuid
       AND b.station_id=id AND b.valid_from<=occurred_at AND (b.valid_until IS NULL OR b.valid_until>occurred_at));
    UPDATE iam.admin_users SET station_scope_restricted=true WHERE user_id=request_value.object_id::uuid;
  ELSE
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
  END IF;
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
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',request_value.object_id,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $function$
;
CREATE OR REPLACE FUNCTION admin_rpc.create_user_access_change_request(
 identifier uuid,operation_value text,role_code_value text,organization_ids uuid[],station_ids uuid[],
 valid_until_value timestamptz,reason_value text,base_version_value bigint,expires_at_value timestamptz,command_value jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor uuid; checker uuid; target iam.admin_users%ROWTYPE; payload_value jsonb; scope_value jsonb;
 cached jsonb; result jsonb; change_value iam.change_requests%ROWTYPE; orgs uuid[]; stations uuid[]; direct boolean;
 step_command jsonb;
BEGIN
 actor:=iam.require_capability('iam.role.assign');
 cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
 SELECT * INTO target FROM iam.admin_users WHERE user_id=identifier FOR UPDATE;
 IF target.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF target.version<>base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF actor=identifier THEN RAISE EXCEPTION 'HUAI_REASON:USER_SELF_ELEVATION_FORBIDDEN'; END IF;
 IF operation_value IS NULL OR operation_value NOT IN ('REVOKE_ROLE','REPLACE_SCOPES') OR reason_value IS NULL OR btrim(reason_value,E' \t\r\n')='' OR length(reason_value)>1024
  OR expires_at_value IS NULL OR expires_at_value<=now() OR valid_until_value<=now() THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF operation_value='REVOKE_ROLE' THEN
  IF cardinality(organization_ids)>0 OR cardinality(station_ids)>0 OR valid_until_value IS NOT NULL
   THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  orgs:=ARRAY(SELECT DISTINCT organization_id FROM iam.user_organization_scopes WHERE user_id=identifier
   AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now()) ORDER BY organization_id);
  stations:=ARRAY(SELECT DISTINCT station_id FROM iam.user_station_scopes WHERE user_id=identifier
   AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now()) ORDER BY station_id);
 ELSE
  IF role_code_value IS NOT NULL OR organization_ids IS NULL OR station_ids IS NULL
   OR cardinality(organization_ids)>200 OR cardinality(station_ids)>200
   THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  orgs:=ARRAY(SELECT DISTINCT id FROM unnest(organization_ids) id ORDER BY id);
  stations:=ARRAY(SELECT DISTINCT id FROM unnest(station_ids) id ORDER BY id);
  IF orgs<>organization_ids OR stations<>station_ids OR EXISTS(SELECT 1 FROM unnest(stations) id
   WHERE NOT EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=id AND s.organization_id=ANY(orgs)))
   THEN RAISE EXCEPTION 'HUAI_REASON:USER_SCOPE_INVALID'; END IF;
  role_code_value:='VIEWER';
 END IF;
 payload_value:=jsonb_build_object('operation',operation_value,'role_code',role_code_value,'organization_ids',orgs,
  'station_ids',stations,'valid_until',valid_until_value,'reason',btrim(reason_value));
 IF NOT iam.access_maintenance_phone_verified(identifier) THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_IDENTITY_UNVERIFIED'; END IF;
 IF NOT iam.access_maintenance_authorized(actor,identifier,payload_value,now()) THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
 direct:=iam.admin_can_self_approve(actor) AND target.login_name NOT LIKE 'sms\_%' ESCAPE '\';
 IF direct THEN checker:=actor; ELSE
  SELECT u.user_id INTO checker FROM iam.admin_users u WHERE u.user_id<>actor
   AND iam.access_maintenance_authorized(u.user_id,identifier,payload_value,now()) ORDER BY u.user_id LIMIT 1;
 END IF;
 IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
 scope_value:=jsonb_build_object('organization_ids',orgs,'station_ids',stations);
 INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,payload,payload_hash,base_version,
  scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
 VALUES('iam.access.maintain','admin_user_access',identifier::text,orgs[1],payload_value,encode(public.digest(payload_value::text,'sha256'),'hex'),base_version_value,
  encode(public.digest(scope_value::text,'sha256'),'hex'),encode(public.digest(admin_rpc.iam_user_snapshot(identifier)::text,'sha256'),'hex'),
  '{"required_approvals":1}'::jsonb,expires_at_value,actor,checker) RETURNING * INTO change_value;
 IF direct THEN
  step_command:=command_value-'idempotency_key_hash'||jsonb_build_object('route_key',(command_value->>'route_key')||'.submit');
  PERFORM admin_rpc.submit_user_role_change_request(change_value.request_id,actor,now(),step_command);
  step_command:=step_command||jsonb_build_object('route_key',(command_value->>'route_key')||'.review');
  PERFORM admin_rpc.review_user_role_change_request(change_value.request_id,actor,'APPROVE',change_value.payload_hash,now(),step_command);
  step_command:=step_command||jsonb_build_object('route_key',(command_value->>'route_key')||'.apply');
  PERFORM admin_rpc.apply_user_role_change_request(change_value.request_id,actor,change_value.payload_hash,now(),step_command);
 END IF;
 result:=admin_rpc.change_request_json(change_value.request_id);
 PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',change_value.request_id::text,NULL,result);
 PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',nullif(command_value->>'idempotency_key_hash','')::char(64),result);
 RETURN jsonb_build_object('value',result,'replayed',false);
END $$;
REVOKE ALL ON FUNCTION admin_rpc.create_user_access_change_request(uuid,text,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_user_access_change_request(uuid,text,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.create_user_access_change_request(uuid,text,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb) OWNER TO huahai_admin_data_rpc_owner;

COMMIT;
