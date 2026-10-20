\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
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
  result:=admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',request_value.request_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.phone_identity(op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
DECLARE uid uuid; inv uuid; cr iam.change_requests%ROWTYPE; tok iam.phone_onboarding%ROWTYPE;
 ok boolean; proof uuid; rows jsonb; resolved jsonb; old_phone text; used_stepup text; actor uuid; cred iam.admin_mfa_credentials%ROWTYPE;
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
 RETURN jsonb_build_object('user_id',uid);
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
 INSERT INTO iam.phone_identities(phone_hash,user_id) VALUES(p->>'phone_hash',uid) ON CONFLICT DO NOTHING;
 IF NOT EXISTS(SELECT 1 FROM iam.phone_identities WHERE phone_hash=p->>'phone_hash' AND user_id=uid) THEN
 RETURN jsonb_build_object('error','PHONE_IDENTITY_CONFLICT'); END IF;
 INSERT INTO iam.phone_invitations(phone_hash,user_id,change_request_id,expires_at)
 VALUES(p->>'phone_hash',uid,cr.request_id,to_timestamp((p->>'expires_at')::double precision))
 ON CONFLICT(change_request_id) DO UPDATE SET change_request_id=EXCLUDED.change_request_id
 RETURNING invitation_id INTO inv;
 RETURN jsonb_build_object('invitation_id',inv,'user_id',uid,'change_request_id',cr.request_id);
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
 -- Existing IAM role application/activation remains the sole authority for account state.
 IF op IN ('mfa_start','mfa_pending','mfa_confirm','consume') AND NOT ok THEN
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
 UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=uid;
 PERFORM admin_rpc.revoke_user_sessions(uid,clock_timestamp());
 END IF;
 ELSIF op NOT IN ('status','accept') THEN RAISE EXCEPTION 'unsupported identity operation';
 END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('invitation_id',i.invitation_id,
 'change_request_id',i.change_request_id,'accepted',i.accepted_at IS NOT NULL,'status',c.status)),'[]')
 INTO rows FROM iam.phone_invitations i JOIN iam.change_requests c ON c.request_id=i.change_request_id WHERE i.user_id=uid;
 RETURN jsonb_build_object('user_id',uid,'authorized',ok,'invitations',rows);
END $$;
ALTER FUNCTION admin_rpc.create_user_role_change_request(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TEXT,BIGINT,TIMESTAMPTZ,JSONB) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.phone_identity(TEXT,JSONB) OWNER TO huahai_admin_rpc_owner;
DROP FUNCTION IF EXISTS admin_rpc.activate_named_admin_phone_user(UUID,UUID,JSONB);
DROP FUNCTION IF EXISTS admin_rpc.complete_named_admin_role_request(UUID,TIMESTAMPTZ,JSONB);
DROP FUNCTION IF EXISTS admin_rpc.rebind_named_admin_phone_mfa(UUID,JSONB);
DROP FUNCTION IF EXISTS admin_rpc.named_admin_role_target(UUID,BOOLEAN,BOOLEAN);
REVOKE UPDATE(status) ON iam.admin_users FROM huahai_admin_rpc_owner;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now() WHERE migration_key='027_admin_direct_role_assignment';
COMMIT;
