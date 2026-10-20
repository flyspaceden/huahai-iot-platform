\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='023_admin_self_approval' AND status='APPLIED')
    OR NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='phone_auth_001' AND status='APPLIED')
    THEN RAISE EXCEPTION '027 requires deployed named-admin and proof-bound phone contracts'; END IF;
  IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='admin_rpc' AND p.proname='create_user_role_change_request' AND encode(public.digest(p.prosrc,'sha256'),'hex') IN ('508702fe5689ecf06644e8d45332d1117a2536b68ac1d5164a8a7cc94b357cca','325527666224625ea32ec576d16abc62f345062db085087b83693e25d40825a2')) THEN RAISE EXCEPTION '027 prerequisite function drift: create_user_role_change_request'; END IF;
  IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='admin_rpc' AND p.proname='phone_identity' AND encode(public.digest(p.prosrc,'sha256'),'hex') IN ('6f6f18cb0a3e812c99e8945a707554a787a197edb4cd2868323868b1ef741106','978a91e64bc880222efe67d4e3163be35aa9143cb2c63de45457f6063879790c')) THEN RAISE EXCEPTION '027 prerequisite function drift: phone_identity'; END IF;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.named_admin_role_target(identifier UUID,touch_target BOOLEAN,activate_target BOOLEAN)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE change_value iam.change_requests%ROWTYPE; target UUID; snapshot JSONB;
BEGIN
 SELECT * INTO change_value FROM iam.change_requests WHERE request_id=identifier;
 IF change_value.request_id IS NULL OR change_value.action<>'iam.role.assign'
   OR change_value.object_type<>'admin_user' OR NOT iam.admin_can_self_approve(change_value.created_by)
   OR change_value.intended_applier_id IS DISTINCT FROM change_value.created_by
   OR change_value.object_id=change_value.created_by::text THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 target:=change_value.object_id::uuid;
 PERFORM 1 FROM iam.admin_users WHERE user_id=target FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF activate_target THEN
   IF change_value.status<>'APPLIED' OR NOT EXISTS(SELECT 1 FROM iam.phone_invitations
     WHERE change_request_id=identifier AND user_id=target AND accepted_at IS NOT NULL
       AND expires_at>clock_timestamp()) THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_INVITATION_REQUIRED'; END IF;
   UPDATE iam.admin_users SET status='ACTIVE' WHERE user_id=target AND status='PENDING';
 ELSIF touch_target THEN
   IF change_value.status NOT IN ('APPROVED','APPLIED') THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
   UPDATE iam.admin_users SET updated_at=updated_at WHERE user_id=target;
 END IF;
SELECT jsonb_build_object('user_id',users.user_id,'login_name',users.login_name,
    'display_name',users.display_name,'status',users.status,'mfa_status',users.mfa_status,
    'version',users.version,'roles',coalesce((SELECT jsonb_agg(role.role_code ORDER BY role.role_code)
      FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
      WHERE binding.user_id=users.user_id AND binding.valid_from<=now()
        AND (binding.valid_until IS NULL OR binding.valid_until>now())),'[]'::jsonb),
    'organization_scopes',coalesce((SELECT jsonb_agg(scope.organization_id::text
      ORDER BY scope.organization_id::text) FROM iam.user_organization_scopes scope
      WHERE scope.user_id=users.user_id AND scope.valid_from<=now()
        AND (scope.valid_until IS NULL OR scope.valid_until>now())),'[]'::jsonb),
    'station_scopes',coalesce((SELECT jsonb_agg(scope.station_id::text
      ORDER BY scope.station_id::text) FROM iam.user_station_scopes scope
      WHERE scope.user_id=users.user_id AND scope.valid_from<=now()
        AND (scope.valid_until IS NULL OR scope.valid_until>now())),'[]'::jsonb))
  INTO snapshot
  FROM iam.admin_users users WHERE users.user_id=target;
 RETURN snapshot;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.rebind_named_admin_phone_mfa(identifier UUID,before_value JSONB)
RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE after_value JSONB;
BEGIN
 after_value:=admin_rpc.named_admin_role_target(identifier,false,false);
 IF before_value IS NULL OR after_value IS NULL OR after_value->>'mfa_status'<>'ENROLLED'
   OR (after_value->>'version')::bigint<>(before_value->>'version')::bigint+1
   OR (after_value-ARRAY['version','mfa_status']) IS DISTINCT FROM (before_value-ARRAY['version','mfa_status'])
   THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED'; END IF;
 UPDATE iam.change_requests SET base_version=(after_value->>'version')::bigint,
   evidence_hash=encode(public.digest(after_value::text,'sha256'),'hex')
 WHERE request_id=identifier AND status='DRAFT' AND base_version=(before_value->>'version')::bigint
   AND evidence_hash=encode(public.digest(before_value::text,'sha256'),'hex');
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED'; END IF;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.complete_named_admin_role_request(
  identifier UUID,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE role_id_value UUID;
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
DECLARE target_snapshot JSONB; DECLARE result JSONB; DECLARE result_hash CHAR(64); DECLARE cached JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor:=request_value.created_by;
  IF NOT iam.admin_can_self_approve(actor) OR request_value.intended_applier_id IS DISTINCT FROM actor
    OR request_value.action<>'iam.role.assign' OR request_value.object_type<>'admin_user'
    OR request_value.object_id=actor::text
    OR (command_value->>'actor_id')::uuid IS DISTINCT FROM actor
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF request_value.status<>'DRAFT' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  target_snapshot:=admin_rpc.named_admin_role_target(identifier,false,false);
  IF target_snapshot IS NULL OR (target_snapshot->>'version')::bigint IS DISTINCT FROM request_value.base_version
    OR encode(public.digest(target_snapshot::text,'sha256'),'hex') IS DISTINCT FROM request_value.evidence_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=actor,submitted_at=occurred_at
    WHERE request_id=identifier;
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(identifier,actor,1,'APPROVE',request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,request_value.plan_hash,actor,occurred_at);
  UPDATE iam.change_requests SET status='APPROVED' WHERE request_id=identifier;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier;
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
  PERFORM admin_rpc.named_admin_role_target(identifier,true,false);
  PERFORM admin_rpc.revoke_user_sessions(request_value.object_id::uuid,occurred_at);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.named_admin_role_target(identifier,false,false));
  result_hash:=encode(public.digest(result::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash,apply_result_ref=request_value.object_id WHERE request_id=identifier;
  PERFORM iam.consume_applied_change_request(identifier,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,actor,result_hash);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.named_admin_role_target(identifier,false,false));
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',request_value.object_id,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.activate_named_admin_phone_user(target UUID,request_id_value UUID,command_value JSONB)
RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE before_value JSONB; after_value JSONB; maker UUID;
BEGIN
 SELECT created_by INTO maker FROM iam.change_requests WHERE request_id=request_id_value
   AND object_type='admin_user' AND object_id=target::text AND action='iam.role.assign' AND status='APPLIED';
 IF maker IS NULL OR NOT iam.admin_can_self_approve(maker)
   OR maker IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 before_value:=admin_rpc.named_admin_role_target(request_id_value,false,false);
 after_value:=admin_rpc.named_admin_role_target(request_id_value,false,true);
 IF before_value->>'status'='PENDING' THEN PERFORM admin_rpc.write_success_audit(maker,
   command_value||jsonb_build_object('route_key','iam.phone.activate.direct'),'admin_user',target::text,
   before_value,after_value); END IF;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.create_user_role_change_request(
  identifier UUID,role_code_value TEXT,organization_ids UUID[],station_ids UUID[],
  valid_until_value TIMESTAMPTZ,reason_value TEXT,base_version_value BIGINT,
  expires_at_value TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE checker UUID; DECLARE target iam.admin_users%ROWTYPE;
DECLARE payload_value JSONB; DECLARE scope_value JSONB; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE normalized_orgs UUID[]; DECLARE normalized_stations UUID[];
BEGIN
  actor:=iam.require_capability('iam.role.assign');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') INTO normalized_orgs FROM unnest(organization_ids) value;
  SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') INTO normalized_stations FROM unnest(station_ids) value;
  IF normalized_orgs<>organization_ids OR normalized_stations<>station_ids OR btrim(reason_value)=''
    OR length(reason_value)>1024 OR expires_at_value<=now() THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  SELECT * INTO target FROM iam.admin_users WHERE user_id=identifier FOR UPDATE;
  IF target.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor=identifier THEN RAISE EXCEPTION 'HUAI_REASON:USER_SELF_ELEVATION_FORBIDDEN'; END IF;
  IF target.version<>base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF NOT iam.iam_actor_can_manage(actor,identifier,now())
    OR NOT iam.iam_actor_can_delegate(actor,role_code_value,organization_ids,station_ids,
      valid_until_value,now()) THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.roles WHERE role_code=role_code_value AND status='ACTIVE' AND is_system)
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  IF EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=identifier AND role.role_code=role_code_value
      AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_BINDING_EXISTS'; END IF;
  SELECT users.user_id INTO checker FROM iam.admin_users users WHERE users.user_id<>actor
    AND iam.iam_actor_can_manage(users.user_id,identifier,now())
    AND iam.iam_actor_can_delegate(users.user_id,role_code_value,organization_ids,station_ids,
      valid_until_value,now()) ORDER BY users.user_id LIMIT 1;
  IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  payload_value:=jsonb_build_object('role_code',role_code_value,'organization_ids',organization_ids,
    'station_ids',station_ids,'valid_until',valid_until_value,'reason',btrim(reason_value));
  scope_value:=jsonb_build_object('organization_ids',organization_ids,'station_ids',station_ids);
  INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,payload,payload_hash,
    base_version,scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
  VALUES('iam.role.assign','admin_user',identifier::text,organization_ids[1],payload_value,
    encode(public.digest(payload_value::text,'sha256'),'hex'),base_version_value,
    encode(public.digest(scope_value::text,'sha256'),'hex'),
    encode(public.digest(admin_rpc.iam_user_snapshot(identifier)::text,'sha256'),'hex'),
    '{"required_approvals":1}'::jsonb,expires_at_value,actor,checker) RETURNING * INTO request_value;
  IF iam.admin_can_self_approve(actor)
    AND split_part(command_value->>'route_key','|',1)='iam.role.assign'
    AND target.login_name NOT LIKE 'sms\_%' ESCAPE '\' THEN
    PERFORM admin_rpc.complete_named_admin_role_request(request_value.request_id,now(),
      jsonb_set(command_value||jsonb_build_object('route_key',
        (command_value->>'route_key')||'.direct'),'{audit_event,reason_code}',
        '"NAMED_ADMIN_ROLE_DIRECT"'::jsonb));
  END IF;
  result:=admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',request_value.request_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.phone_identity(op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
DECLARE uid uuid; inv uuid; cr iam.change_requests%ROWTYPE; tok iam.phone_onboarding%ROWTYPE;
 direct_pending boolean:=false; before_mfa jsonb; activation_before jsonb; direct_command jsonb; ok boolean; proof uuid; rows jsonb; resolved jsonb; old_phone text; used_stepup text; actor uuid; cred iam.admin_mfa_credentials%ROWTYPE;
BEGIN
 PERFORM pg_advisory_xact_lock(776428195);
 IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RETURN jsonb_build_object('error','REQUEST_INVALID'); END IF;
 IF op IN ('begin','change_phone') THEN
 IF coalesce(p->>'proof_id','')!~'^[0-9a-f-]{36}$' THEN
 RETURN jsonb_build_object('error','PHONE_PROOF_REQUIRED'); END IF;
 UPDATE iam.phone_proofs SET consumed=true WHERE proof_id=(p->>'proof_id')::uuid
 AND NOT consumed AND expires_at>clock_timestamp() AND phone_hash=p->>'phone_hash'
 AND purpose=CASE WHEN op='begin' THEN 'LOGIN' ELSE 'CHANGE_PHONE' END
 AND (op='change_phone' OR browser_hash=p->>'browser_hash') RETURNING proof_id INTO proof;
 IF proof IS NULL THEN RETURN jsonb_build_object('error','PHONE_PROOF_REQUIRED'); END IF;
 END IF;
 IF op='lookup' THEN
 actor:=iam.require_capability('iam.user.create');
 IF actor<>(p->>'actor_id')::uuid THEN RETURN jsonb_build_object('error','ROLE_FORBIDDEN'); END IF;
 SELECT user_id INTO uid FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash';
 RETURN jsonb_build_object('user_id',uid,'organization_id',(SELECT c.organization_id FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid ORDER BY i.expires_at DESC LIMIT 1));
 END IF;
 IF op='change_phone' THEN
 resolved:=admin_rpc.resolve_session(p->>'session_hash',clock_timestamp());
 uid:=(resolved->'user'->>'user_id')::uuid;
 IF resolved->>'state' IS DISTINCT FROM 'ACTIVE' OR uid IS NULL OR uid IS DISTINCT FROM (p->>'user_id')::uuid THEN
 RETURN jsonb_build_object('error','AUTH_SESSION_REQUIRED'); END IF;
 IF (coalesce(resolved->'user'->>'mfa_status'='ENROLLED',false) OR EXISTS(SELECT 1 FROM iam.user_roles ur
 JOIN iam.roles rr USING(role_id) WHERE ur.user_id=uid AND ur.valid_from<=clock_timestamp()
 AND (ur.valid_until IS NULL OR ur.valid_until>clock_timestamp())
 AND rr.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR')))
 THEN
 IF NOT EXISTS(SELECT 1 FROM iam.mfa_challenges WHERE challenge_hash=p->>'mfa_challenge_hash'
 AND user_id=uid AND consumed_at IS NOT NULL AND consumed_at>=clock_timestamp()-interval '60 seconds'
 AND expires_at>clock_timestamp()) THEN RETURN jsonb_build_object('error','AUTH_MFA_REQUIRED'); END IF;
 INSERT INTO iam.phone_used_stepups VALUES(p->>'mfa_challenge_hash') ON CONFLICT DO NOTHING
 RETURNING challenge_hash INTO used_stepup;
 IF used_stepup IS NULL THEN RETURN jsonb_build_object('error','AUTH_MFA_REQUIRED'); END IF;
 END IF;
 IF EXISTS(SELECT 1 FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash' AND user_id<>uid) THEN
 RETURN jsonb_build_object('error','PHONE_IDENTITY_CONFLICT'); END IF;
 SELECT phone_hash INTO old_phone FROM iam.phone_identities WHERE user_id=uid;
 IF old_phone IS NULL THEN
 INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(p->>'phone_hash',uid,false);
 ELSE UPDATE iam.phone_identities SET phone_hash=p->>'phone_hash' WHERE user_id=uid; END IF;
 UPDATE iam.phone_onboarding SET consumed=true WHERE user_id=uid;
 UPDATE iam.phone_challenges SET consumed=true WHERE phone_hash IN (old_phone,p->>'phone_hash');
 PERFORM admin_rpc.revoke_user_sessions(uid,clock_timestamp());
 INSERT INTO iam.phone_auth_audit(user_id,action) VALUES(uid,'PHONE_CHANGED');
 RETURN '{}'::jsonb;
 END IF;
 IF op='invite' THEN
 actor:=iam.require_capability('iam.user.create');
 IF actor<>(p->>'actor_id')::uuid THEN RETURN jsonb_build_object('error','ROLE_FORBIDDEN'); END IF;
 uid:=(p->>'user_id')::uuid;
 SELECT * INTO cr FROM iam.change_requests WHERE request_id=(p->>'change_request_id')::uuid;
 IF cr.request_id IS NULL OR cr.created_by<>actor OR cr.object_id<>uid::text
 OR cr.organization_id IS DISTINCT FROM (p->>'organization_id')::uuid THEN
 RETURN jsonb_build_object('error','INVITATION_CHANGE_INVALID'); END IF;
 IF EXISTS(SELECT 1 FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid AND c.organization_id IS DISTINCT FROM cr.organization_id) THEN RETURN jsonb_build_object('error','PHONE_PLATFORM_REVIEW_REQUIRED'); END IF;
 INSERT INTO iam.phone_identities(phone_hash,user_id) VALUES(p->>'phone_hash',uid) ON CONFLICT DO NOTHING;
 IF NOT EXISTS(SELECT 1 FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash' AND user_id=uid) THEN
 RETURN jsonb_build_object('error','PHONE_IDENTITY_CONFLICT'); END IF;
 INSERT INTO iam.phone_invitations(phone_hash,user_id,change_request_id,expires_at)
 VALUES(p->>'phone_hash',uid,cr.request_id,to_timestamp((p->>'expires_at')::double precision))
 ON CONFLICT(change_request_id) DO UPDATE SET change_request_id=EXCLUDED.change_request_id
 RETURNING invitation_id INTO inv;
 RETURN jsonb_build_object('invitation_id',inv,'user_id',uid,'change_request_id',cr.request_id,
  'authorization_mode',CASE WHEN iam.admin_can_self_approve(actor) THEN 'AFTER_PHONE_VERIFICATION' ELSE 'APPROVAL_REQUIRED' END);
 ELSIF op='begin' THEN
 SELECT user_id INTO uid FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash';
 IF uid IS NULL THEN RETURN jsonb_build_object('error','PHONE_NOT_AUTHORIZED'); END IF;
 INSERT INTO iam.phone_onboarding(token_hash,browser_hash,user_id)
 VALUES(p->>'token_hash',p->>'browser_hash',uid);
 RETURN jsonb_build_object('user_id',uid,'status','ONBOARDING_REQUIRED');
 END IF;
 SELECT * INTO tok FROM iam.phone_onboarding WHERE token_hash=p->>'token_hash'
 AND browser_hash=p->>'browser_hash' AND NOT consumed AND expires_at>clock_timestamp() FOR UPDATE;
 IF tok.token_hash IS NULL THEN RETURN jsonb_build_object('error','ONBOARDING_EXPIRED'); END IF;
 uid:=tok.user_id;
 IF NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=uid AND status IN ('PENDING','ACTIVE')) THEN
 RETURN jsonb_build_object('error','PHONE_ACCOUNT_UNAVAILABLE'); END IF;
 IF op='accept' THEN
 UPDATE iam.phone_invitations SET accepted_at=coalesce(accepted_at,clock_timestamp())
 WHERE invitation_id=(p->>'invitation_id')::uuid AND user_id=uid AND expires_at>clock_timestamp()
 AND EXISTS(SELECT 1 FROM iam.change_requests c WHERE c.request_id=change_request_id
 AND c.status NOT IN ('CANCELLED','EXPIRED','REJECTED','FAILED')) RETURNING invitation_id INTO inv;
 IF inv IS NULL THEN RETURN jsonb_build_object('error','INVITATION_UNAVAILABLE'); END IF;
 END IF;
 SELECT EXISTS(SELECT 1 FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id
 WHERE i.user_id=uid AND i.accepted_at IS NOT NULL AND c.status='APPLIED')
 OR EXISTS(SELECT 1 FROM iam.phone_identities WHERE user_id=uid AND NOT password_disabled) INTO ok;
 -- Only a proved phone holder may complete the named admin's frozen role intent.
 SELECT c.* INTO cr FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id
 WHERE i.user_id=uid AND i.accepted_at IS NOT NULL AND i.expires_at>clock_timestamp()
   AND c.status='DRAFT' AND c.expires_at>clock_timestamp()
   AND c.created_by=c.intended_applier_id AND iam.admin_can_self_approve(c.created_by)
 ORDER BY i.accepted_at DESC,i.invitation_id LIMIT 1;
 IF cr.request_id IS NOT NULL THEN
   direct_pending:=cr.payload->>'role_code' IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR')
     AND NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=uid AND mfa_status='ENROLLED');
   direct_command:=jsonb_build_object('actor_id',cr.created_by,'route_key','iam.phone.accept.direct',
     'request_hash',cr.payload_hash,'audit_event',jsonb_build_object('trace_id',gen_random_uuid(),
       'occurred_at',clock_timestamp(),'reason_code','NAMED_ADMIN_PHONE_ROLE_DIRECT',
       'organization_id',cr.organization_id));
   IF op='accept' AND NOT direct_pending THEN
     PERFORM admin_rpc.complete_named_admin_role_request(cr.request_id,transaction_timestamp(),direct_command);
     PERFORM admin_rpc.activate_named_admin_phone_user(uid,cr.request_id,direct_command);
     ok:=true;
   END IF;
 END IF;
 -- Existing IAM role application/activation remains the sole authority for account state.
 IF op IN ('mfa_start','mfa_pending','mfa_confirm','consume') AND NOT ok
   AND NOT (direct_pending AND op<>'consume') THEN
 RETURN jsonb_build_object('error','ONBOARDING_REQUIRED'); END IF;
 IF op IN ('accept','mfa_start','mfa_confirm') THEN
 INSERT INTO iam.phone_auth_audit(user_id,action) VALUES(uid,upper(op)); END IF;
 IF op='consume' THEN UPDATE iam.phone_onboarding SET consumed=true WHERE token_hash=tok.token_hash;
 ELSIF op IN ('mfa_start','mfa_pending','mfa_confirm') THEN
 SELECT * INTO cred FROM iam.admin_mfa_credentials WHERE user_id=uid AND revoked_at IS NULL FOR UPDATE;
 IF cred.confirmed_at IS NOT NULL THEN RETURN jsonb_build_object('error','MFA_ENROLLMENT_EXISTS'); END IF;
 IF op='mfa_start' THEN
 UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() WHERE credential_id=cred.credential_id;
 INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version)
 VALUES(uid,decode(p->>'ciphertext','hex'),p->>'key_version');
 RETURN '{}'::jsonb;
 ELSIF op='mfa_pending' THEN
 RETURN jsonb_build_object('ciphertext',encode(cred.secret_ciphertext,'hex'),'key_version',cred.key_version,
 'enrollment_id',cred.credential_id);
 ELSE
 UPDATE iam.phone_onboarding SET mfa_attempts=mfa_attempts+1 WHERE token_hash=tok.token_hash;
 IF tok.mfa_attempts>=5 OR p->>'counter' IS NULL OR cred.credential_id IS NULL
 OR cred.credential_id::text IS DISTINCT FROM p->>'enrollment_id' THEN
 RETURN jsonb_build_object('error','AUTH_MFA_CODE_INVALID'); END IF;
 UPDATE iam.admin_mfa_credentials SET confirmed_at=clock_timestamp(),last_accepted_counter=(p->>'counter')::bigint
 WHERE credential_id=cred.credential_id;
 IF direct_pending THEN before_mfa:=admin_rpc.named_admin_role_target(cr.request_id,false,false); END IF;
 UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=uid;
 PERFORM admin_rpc.revoke_user_sessions(uid,clock_timestamp());
 IF direct_pending THEN
   -- Rebind only the MFA change just proved in this transaction, never unrelated edits.
   PERFORM admin_rpc.rebind_named_admin_phone_mfa(cr.request_id,before_mfa);
   PERFORM admin_rpc.complete_named_admin_role_request(cr.request_id,transaction_timestamp(),direct_command);
   PERFORM admin_rpc.activate_named_admin_phone_user(uid,cr.request_id,direct_command);
   ok:=true; direct_pending:=false;
 END IF;
 END IF;
 ELSIF op NOT IN ('status','accept') THEN RAISE EXCEPTION 'unsupported identity operation';
 END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('invitation_id',i.invitation_id,
 'change_request_id',i.change_request_id,'accepted',i.accepted_at IS NOT NULL,'status',c.status)),'[]')
 INTO rows FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid;
 RETURN jsonb_build_object('user_id',uid,'authorized',ok,'invitations',rows,
   'pending_mfa_required',direct_pending,'mfa_enrollment_authorized',ok OR direct_pending);
END $$;
-- Auth-row access stays with the existing NOLOGIN auth owner; business writes stay with the data owner.
ALTER FUNCTION admin_rpc.named_admin_role_target(UUID,BOOLEAN,BOOLEAN) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.named_admin_role_target(UUID,BOOLEAN,BOOLEAN) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.named_admin_role_target(UUID,BOOLEAN,BOOLEAN) TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.rebind_named_admin_phone_mfa(UUID,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.rebind_named_admin_phone_mfa(UUID,JSONB) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.rebind_named_admin_phone_mfa(UUID,JSONB) TO huahai_admin_rpc_owner;
GRANT UPDATE(status) ON iam.admin_users TO huahai_admin_rpc_owner;

ALTER FUNCTION admin_rpc.activate_named_admin_phone_user(UUID,UUID,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.activate_named_admin_phone_user(UUID,UUID,JSONB) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.activate_named_admin_phone_user(UUID,UUID,JSONB),admin_rpc.complete_named_admin_role_request(UUID,TIMESTAMPTZ,JSONB) TO huahai_admin_rpc_owner;
ALTER FUNCTION admin_rpc.complete_named_admin_role_request(UUID,TIMESTAMPTZ,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.complete_named_admin_role_request(UUID,TIMESTAMPTZ,JSONB) FROM PUBLIC,huahai_admin_login;
ALTER FUNCTION admin_rpc.create_user_role_change_request(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TEXT,BIGINT,TIMESTAMPTZ,JSONB) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.phone_identity(TEXT,JSONB) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.create_user_role_change_request(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TEXT,BIGINT,TIMESTAMPTZ,JSONB),admin_rpc.phone_identity(TEXT,JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_user_role_change_request(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TEXT,BIGINT,TIMESTAMPTZ,JSONB),admin_rpc.phone_identity(TEXT,JSONB) TO huahai_admin_login;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details)
VALUES('027_admin_direct_role_assignment',encode(public.digest('027_admin_direct_role_assignment:v1:2026-10-20','sha256'),'hex'),
 'APPLIED','{"named_admin_only":true,"phone_proof_required":true,"no_manual_role_approval":true}')
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=now();
COMMIT;
