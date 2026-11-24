-- 回退 015_role_backend：原样恢复 015 改写的 9 个函数（函数体从改动前的库 pg_get_functiondef 原文复制；属主与授权未改动）、
-- 删成员表触发器 sync_member_shadow_scope 与本迁移新增的函数、收回补充授权与行级策略。
-- 不删已建的成员影子账号、手机号身份与公司范围（回退后它们按 VIEWER 旧口径计算；需要时由平台另行停用）。可重复执行。
BEGIN;

CREATE OR REPLACE FUNCTION iam.function_override(target uuid, org uuid, code text)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $function$
 SELECT coalesce(iam.function_override_pre_device_create_092(target,org,code),
  CASE WHEN NOT EXISTS (SELECT 1 FROM iam.function_permission_sets s
   WHERE s.user_id=target AND s.organization_id=org AND NOT s.inherit_role_permissions) THEN
   CASE code WHEN 'gateway:create' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update')
    WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END
  END,
  (SELECT false FROM iam.function_permission_sets s WHERE s.user_id=target AND s.organization_id=org
   AND NOT s.inherit_role_permissions))
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.get_function_permissions(target uuid, org uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'admin_rpc'
AS $function$
DECLARE actor uuid; capability_action text; data iam.function_permission_sets%ROWTYPE;
BEGIN
 SELECT actor_id,action INTO actor,capability_action FROM iam.request_capabilities
 WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current() AND action IN ('function.permissions.self','function.permissions.manage') LIMIT 1;
 IF actor IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED'; END IF;
 IF capability_action='function.permissions.self' AND actor<>target THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF actor<>target AND NOT iam.function_actor_can_manage(actor,target,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO data FROM iam.function_permission_sets WHERE user_id=target AND organization_id=org;
 RETURN jsonb_build_object('user_id',target,'organization_id',org,'version',coalesce(data.version,0),'grants',coalesce(data.grants,'[]'::jsonb),'surface_mode',coalesce(data.surface_mode,'BACKEND_AND_SCREEN'),'is_company_permission_owner',iam.company_permission_owner_active(target,org),'inherit_role_permissions',coalesce(data.inherit_role_permissions,true),
  'linked_company_member',iam.linked_company_member_exists(target,org),'pond_station_ids',iam.linked_member_station_ids(target,org),'has_active_owner_appointment',EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.user_id=target AND o.organization_id=org AND o.state='ACTIVE'));
END $function$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_actor_is_current(actor_value uuid, organization_value uuid, station_value uuid, role_values text[])
 RETURNS boolean
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
  SELECT (nullif(current_setting('farm.bound_calibration_unit',true),'') IS NULL OR (
    farm.pond_admin_unit(nullif(current_setting('farm.bound_calibration_unit',true),'')::uuid,actor_value) IS NOT NULL
    AND iam.function_row_allows(actor_value,organization_value,'sensor.calibrate')
    AND iam.function_row_allows(actor_value,organization_value,'change_request.read')
  )) AND EXISTS(SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor_value AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code=ANY(role_values) AND role.status='ACTIVE'
      AND permission.permission_code='sensor:calibrate'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
        EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
          WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
            AND scope.valid_from<=transaction_timestamp()
            AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))
        AND (NOT EXISTS(SELECT 1 FROM iam.user_station_scopes any_scope
          WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=transaction_timestamp()
            AND (any_scope.valid_until IS NULL OR any_scope.valid_until>transaction_timestamp()))
          OR EXISTS(SELECT 1 FROM iam.user_station_scopes scope
            WHERE scope.user_id=users.user_id AND scope.station_id=station_value
              AND scope.valid_from<=transaction_timestamp()
              AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))))))
$function$;

CREATE OR REPLACE FUNCTION farm.ensure_current_admin_actor()
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
DECLARE admin_id uuid:=nullif(current_setting('farm.admin_id',true),'')::uuid;
DECLARE org uuid:=farm.company(); person iam.admin_users%ROWTYPE; actor farm.business_users%ROWTYPE; platform boolean;
BEGIN
 SELECT * INTO person FROM iam.admin_users WHERE user_id=admin_id AND status='ACTIVE';
 IF NOT FOUND THEN RETURN jsonb_build_object('error','SCOPE_FORBIDDEN'); END IF;
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=admin_id AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
 AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) INTO platform;
 IF platform AND NOT (person.mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c
 WHERE c.user_id=admin_id AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 IF NOT platform AND NOT (CASE WHEN org IS NULL THEN cardinality(farm.current_admin_permission_company_ids())>0
 ELSE iam.company_permission_owner_active(admin_id,org) END) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-admin-actor:'||admin_id::text,0));
 SELECT * INTO actor FROM farm.business_users WHERE linked_admin_user_id=admin_id;
 IF FOUND THEN
  IF actor.status<>'ACTIVE' THEN RETURN jsonb_build_object('error','IDENTITY_DISABLED'); END IF;
 ELSE
  INSERT INTO farm.business_users(display_name,linked_admin_user_id) VALUES(person.display_name,admin_id) RETURNING * INTO actor;
  INSERT INTO farm.admin_identity_events(organization_id,user_id,admin_user_id,action)
   VALUES(org,actor.user_id,admin_id,'SELF_MANAGEMENT_ACTOR');
 END IF;
 RETURN jsonb_build_object('user_id',actor.user_id,'identity_kind','IAM_SEPARATE');
END $function$;

CREATE OR REPLACE FUNCTION farm.add_current_company_admin_member(target uuid, requested_role text, requested_scope text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
DECLARE org uuid:=farm.company(); actor_id uuid:=farm.actor(); actor_admin uuid; person iam.admin_users%ROWTYPE;
DECLARE target_actor farm.business_users%ROWTYPE; member farm.company_memberships%ROWTYPE; platform boolean;
BEGIN
 SELECT linked_admin_user_id INTO actor_admin FROM farm.business_users WHERE user_id=actor_id AND status='ACTIVE';
 SELECT EXISTS(SELECT 1 FROM iam.admin_users u JOIN iam.user_roles ur USING(user_id) JOIN iam.roles r USING(role_id)
 WHERE u.user_id=actor_admin AND u.status='ACTIVE' AND u.mfa_status='ENROLLED'
 AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=u.user_id AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)
 AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE' AND ur.valid_from<=now()
 AND (ur.valid_until IS NULL OR ur.valid_until>now())) INTO platform;
 IF org IS NULL OR (NOT platform AND NOT iam.company_permission_owner_active(actor_admin,org)) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 IF requested_role NOT IN ('FARMER','MANAGER','COMPANY_ADMIN','PHOTO_MANAGER') OR requested_scope NOT IN ('SCOPED','ALL_COMPANY') THEN
  RETURN jsonb_build_object('error','VALIDATION_FAILED');
 END IF;
 SELECT * INTO person FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE'
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=org
 AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()));
 IF NOT FOUND THEN RETURN jsonb_build_object('error','IAM_MEMBER_NOT_ELIGIBLE'); END IF;
 IF NOT platform AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=target AND r.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR') AND r.status='ACTIVE'
 AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) THEN
  RETURN jsonb_build_object('error','SCOPE_FORBIDDEN');
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-admin-actor:'||target::text,0));
 SELECT * INTO target_actor FROM farm.business_users WHERE linked_admin_user_id=target;
 IF FOUND THEN
  IF target_actor.status<>'ACTIVE' THEN RETURN jsonb_build_object('error','IDENTITY_DISABLED'); END IF;
  SELECT * INTO member FROM farm.company_memberships WHERE organization_id=org AND user_id=target_actor.user_id;
  IF FOUND THEN RETURN jsonb_build_object('error','MEMBER_ALREADY_EXISTS','membership_id',member.membership_id); END IF;
 ELSE
  INSERT INTO farm.business_users(display_name,linked_admin_user_id) VALUES(person.display_name,target) RETURNING * INTO target_actor;
 END IF;
 INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
  VALUES(org,target_actor.user_id,requested_role,requested_scope) RETURNING * INTO member;
 INSERT INTO farm.admin_identity_events(organization_id,user_id,admin_user_id,initiated_by,action,details)
  VALUES(org,target_actor.user_id,target,actor_id,'MEMBER_FROM_ADMIN',jsonb_build_object('membership_id',member.membership_id,'role_code',requested_role,'scope_mode',requested_scope));
 RETURN to_jsonb(member)||jsonb_build_object('identity_kind','IAM_SEPARATE','admin_user_id',target,'display_name',person.display_name);
END $function$;

CREATE OR REPLACE FUNCTION farm.pond_map_iam_context(actor_ref uuid, admin_ref uuid, org uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam', 'farm'
AS $function$
DECLARE roles text[]; station_ids uuid[]; restricted boolean; company_write boolean; highest boolean;
 settings iam.function_permission_sets%ROWTYPE;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM farm.business_users b JOIN iam.admin_users a ON a.user_id=b.linked_admin_user_id
  WHERE b.user_id=actor_ref AND b.status='ACTIVE' AND a.user_id=admin_ref AND a.status='ACTIVE') THEN RETURN NULL; END IF;
 SELECT coalesce(array_agg(r.role_code),'{}') INTO roles FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=admin_ref AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now());
 IF cardinality(roles)=0 THEN RETURN NULL; END IF;
 SELECT ('PLATFORM_SUPER_ADMIN'=ANY(roles)) OR EXISTS(
  SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=admin_ref AND s.organization_id=org
  AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) INTO company_write;
 IF NOT company_write AND NOT ('AUDITOR'=ANY(roles)) THEN RETURN NULL; END IF;
 IF ((roles && ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR']) OR EXISTS(
  SELECT 1 FROM iam.admin_users WHERE user_id=admin_ref AND mfa_status='ENROLLED')) AND NOT EXISTS(
  SELECT 1 FROM iam.admin_users a JOIN iam.admin_mfa_credentials c USING(user_id)
  WHERE a.user_id=admin_ref AND a.mfa_status='ENROLLED' AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL) THEN RETURN NULL; END IF;
 highest := iam.company_full_access_active(admin_ref,org);
 SELECT * INTO settings FROM iam.function_permission_sets WHERE user_id=admin_ref AND organization_id=org;
 IF NOT highest AND FOUND AND (settings.surface_mode='SCREEN_ONLY' OR EXISTS(SELECT 1 FROM jsonb_array_elements(settings.grants) g
   WHERE g->>'permission_code'='surface.backend.access' AND g->'allowed'='false'::jsonb)) THEN RETURN NULL; END IF;
 SELECT NOT highest AND EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=admin_ref) INTO restricted;
 SELECT coalesce(array_agg(station_id),'{}') INTO station_ids FROM iam.user_station_scopes
 WHERE user_id=admin_ref AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now());
 RETURN jsonb_build_object('admin_user_id',admin_ref,'iam_stations',CASE
   WHEN highest THEN 'null'::jsonb WHEN iam.linked_member_station_ids(admin_ref,org) IS NOT NULL
   THEN to_jsonb(iam.linked_member_station_ids(admin_ref,org))
   WHEN restricted THEN to_jsonb(station_ids) ELSE 'null'::jsonb END,
  'platform_super_admin','PLATFORM_SUPER_ADMIN'=ANY(roles),'company_write_allowed',company_write,
  'company_permission_owner',iam.company_permission_owner_active(admin_ref,org));
END $function$;

CREATE OR REPLACE FUNCTION iam.admin_can_self_approve(actor uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'iam'
AS $function$
  SELECT EXISTS (
    SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    WHERE users.user_id=actor AND lower(users.login_name)='admin'
      AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='PLATFORM_SUPER_ADMIN'
      AND role.status='ACTIVE' AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now())
  )
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.apply_phase5_metric_request(identifier text, expected_version bigint, actor_value uuid, supplied_payload_hash character, supplied_object_hash character, supplied_scope_hash character, occurred_at timestamp with time zone, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE current_definition iot.metric_definitions%ROWTYPE; DECLARE current_version iot.metric_definition_versions%ROWTYPE;
DECLARE version_id_value UUID:=gen_random_uuid(); DECLARE approving_reviewer UUID; DECLARE approving_at TIMESTAMPTZ;
DECLARE result_hash_value CHAR(64); DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB;
DECLARE applied_version iot.metric_definition_versions%ROWTYPE;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.applied_at IS NOT NULL
    OR EXISTS(SELECT 1 FROM iam.change_request_applications WHERE request_id=request_value.request_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_APPLY_FORBIDDEN'; END IF;
  IF actor<>request_value.intended_applier_id OR NOT EXISTS (
    SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='PLATFORM_SUPER_ADMIN' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_GLOBAL_APPLY_FORBIDDEN'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_APPLICATION_BINDING_MISMATCH'; END IF;
  SELECT review.reviewer_id,review.reviewed_at INTO approving_reviewer,approving_at
    FROM iam.change_request_reviews AS review WHERE review.request_id=request_value.request_id
      AND review.decision='APPROVE' ORDER BY review.sequence_no LIMIT 1;
  IF approving_reviewer IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=approving_reviewer AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=request_value.created_by AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(request_value.created_by) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=approving_reviewer AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(approving_reviewer) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
  SELECT definition.* INTO current_definition FROM iot.metric_definitions AS definition
    WHERE definition.code=candidate.code FOR UPDATE;
  IF current_definition.code IS NOT NULL THEN
    SELECT * INTO current_version FROM iot.metric_definition_versions
      WHERE version_id=current_definition.current_version_id FOR UPDATE;
  END IF;
  IF (candidate.action='ADD' AND current_definition.code IS NOT NULL)
    OR (candidate.action<>'ADD' AND (current_definition.code IS NULL
      OR current_version.version_no<>coalesce(request_value.base_version,0)
      OR encode(public.digest(admin_rpc.phase5_metric_version_json(current_version)::text,'sha256'),'hex')<>request_value.evidence_hash))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_BASE_VERSION_CHANGED'; END IF;
  IF admin_rpc.phase5_direction_for(candidate.code)<>candidate.direction_domain
    OR (mod(candidate.code,100) BETWEEN 90 AND 99 AND candidate.registry_status NOT IN ('TEST_ONLY','DEPRECATED'))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DIRECTION_DOMAIN_MISMATCH'; END IF;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  IF current_version.version_id IS NOT NULL THEN
    UPDATE iot.metric_definition_versions SET status='SUPERSEDED'
      WHERE version_id=current_version.version_id;
  END IF;
  INSERT INTO iot.metric_definition_versions(version_id,code,version_no,direction_domain,name,unit,
    value_type,recommended_interval_seconds,display_interval_seconds,valid_min,valid_max,
    allowed_station_types,registry_status,protocol_version,metadata,source_document_ref,
    compatibility_plan,snapshot_hash,status,change_request_id,created_by,approved_by,
    approved_at,effective_at,created_at)
  VALUES(version_id_value,candidate.code,candidate.proposed_version_no,candidate.direction_domain,
    candidate.name,candidate.unit,candidate.value_type,candidate.recommended_interval_seconds,
    candidate.display_interval_seconds,candidate.valid_min,candidate.valid_max,
    candidate.allowed_station_types,candidate.registry_status,candidate.protocol_version,
    candidate.metadata,candidate.source_document_ref,candidate.compatibility_plan,
    candidate.snapshot_hash,'EFFECTIVE',request_value.request_id,candidate.created_by,
    approving_reviewer,approving_at,occurred_at,candidate.created_at)
  RETURNING * INTO applied_version;
  IF current_definition.code IS NULL THEN
    INSERT INTO iot.metric_definitions(code,name,unit,value_type,recommended_interval_seconds,
      display_interval_seconds,valid_min,valid_max,allowed_station_types,registry_status,
      protocol_version,metadata,current_version_id,version)
    VALUES(candidate.code,candidate.name,candidate.unit,candidate.value_type,
      candidate.recommended_interval_seconds,candidate.display_interval_seconds,candidate.valid_min,
      candidate.valid_max,candidate.allowed_station_types,candidate.registry_status,
      candidate.protocol_version,candidate.metadata,version_id_value,1);
  ELSE
    UPDATE iot.metric_definitions SET name=candidate.name,unit=candidate.unit,
      value_type=candidate.value_type,recommended_interval_seconds=candidate.recommended_interval_seconds,
      display_interval_seconds=candidate.display_interval_seconds,valid_min=candidate.valid_min,
      valid_max=candidate.valid_max,allowed_station_types=candidate.allowed_station_types,
      registry_status=candidate.registry_status,protocol_version=candidate.protocol_version,
      metadata=candidate.metadata,current_version_id=version_id_value
      WHERE code=candidate.code;
  END IF;
  result_hash_value:=encode(public.digest(jsonb_build_object('request_id',request_value.request_id,
    'metric_snapshot_hash',candidate.snapshot_hash,'registry_only',true,
    'schema_statements_executed',0)::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash_value,apply_result_ref=candidate.code::text
    WHERE request_id=request_value.request_id;
  PERFORM iam.consume_applied_change_request(request_value.request_id,request_value.action,
    request_value.object_type,request_value.object_id,NULL,NULL,request_value.base_version,
    request_value.payload_hash,request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  result:=jsonb_build_object('request',admin_rpc.phase5_metric_request_json(request_value.request_id),
    'metric_version',admin_rpc.phase5_metric_version_json(applied_version),
    'registry_only',true,'schema_statements_executed',0);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$function$;

CREATE OR REPLACE FUNCTION admin_rpc.review_phase5_metric_request(identifier text, expected_version bigint, decision_value text, reviewer_value uuid, supplied_payload_hash character, supplied_object_hash character, supplied_scope_hash character, base_version_value integer, occurred_at timestamp with time zone, command_value jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB; DECLARE db_decision TEXT;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_ALREADY_CONSUMED'; END IF;
  IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_REVIEW_FORBIDDEN'; END IF;
  IF actor=request_value.intended_applier_id AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change') AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DECISION_INVALID'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash OR base_version_value<>coalesce(request_value.base_version,0)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_BINDING_MISMATCH'; END IF;
  db_decision:=CASE decision_value WHEN 'APPROVED' THEN 'APPROVE' ELSE 'REJECT' END;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(request_value.request_id,actor,1,db_decision,request_value.action,request_value.object_type,
    request_value.object_id,NULL,NULL,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,request_value.plan_hash,
    request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=decision_value WHERE request_id=request_value.request_id;
  result:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$function$;

DROP TRIGGER IF EXISTS sync_member_shadow_scope ON farm.company_memberships;
DROP FUNCTION IF EXISTS farm.sync_member_shadow_scope();
DROP FUNCTION IF EXISTS admin_rpc.ensure_member_shadow_account(text, text, text);
DROP FUNCTION IF EXISTS admin_rpc.sync_member_shadow_scope(uuid, uuid, boolean);
DROP FUNCTION IF EXISTS iam.farm_member_grants(uuid, uuid);
DROP FUNCTION IF EXISTS iam.farm_member_permission(uuid, uuid, text);
DROP FUNCTION IF EXISTS iam.is_member_shadow_account(uuid);

DROP POLICY IF EXISTS member_permission_iam_lookup ON farm.member_permission_overrides;
-- 收回 015 补的表级读权限。表级 REVOKE 会连带收走各列的列级权限，而 179 已授过该表 4 列的列级读
-- （不是 015 新增的）：先记下原有列级读、收回后原样补回。
DO $$
DECLARE cols text;
BEGIN
  SELECT string_agg(pg_catalog.quote_ident(a.attname), ',' ORDER BY a.attnum) INTO cols
  FROM pg_catalog.pg_attribute a, LATERAL pg_catalog.aclexplode(a.attacl) x
  WHERE a.attrelid = 'farm.member_permission_overrides'::regclass AND NOT a.attisdropped
    AND x.grantee = 'huahai_admin_rpc_owner'::regrole AND x.privilege_type = 'SELECT';
  REVOKE SELECT ON TABLE farm.member_permission_overrides FROM huahai_admin_rpc_owner;
  IF cols IS NOT NULL THEN
    EXECUTE pg_catalog.format('GRANT SELECT (%s) ON TABLE farm.member_permission_overrides TO huahai_admin_rpc_owner', cols);
  END IF;
END
$$;

-- farm.permission_items 的读权限 016 也授了（016 的职责设置 / 修改记录函数依赖它）：
-- 016 还在时不收，只在 016 已回退（或未执行）时收回。
DO $$
BEGIN
  IF pg_catalog.to_regclass('farm.permission_items') IS NOT NULL
     AND pg_catalog.to_regprocedure('admin_rpc.list_role_default_events(text,integer)') IS NULL
     AND pg_catalog.to_regprocedure('admin_rpc.role_defaults_change(text,text[],bigint,text,text,text,boolean)') IS NULL THEN
    REVOKE SELECT ON TABLE farm.permission_items FROM huahai_admin_rpc_owner;
  END IF;
END
$$;

COMMIT;
