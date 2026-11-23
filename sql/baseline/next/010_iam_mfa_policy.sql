-- 身份验证器开关（2026-11-23，用户系统简化第一期）：
-- 新建单行表 iam.security_policy 与只读函数 iam.mfa_required()（默认“不要求”），
-- 把“人员须已登记验证器”的 8 处检查统一改写为 (NOT iam.mfa_required() OR <原条件>)：
--   iam.enforce_high_role_mfa（触发器）、iam.company_member_access_allowed、iam.company_permission_owner_active、
--   iam.company_full_access_active、iam.function_action_eligible、iam.function_actor_can_manage、
--   admin_rpc.set_company_permission_owner（目标人检查）、admin_rpc.phone_identity（待登记验证器分支）。
-- 函数体从 sql/baseline/live_schema_before_20261114.sql 原样复制，只改上述条件；会话等级（mfa_assurance）检查不动。
-- CREATE OR REPLACE 保留原属主与原授权；开关打开（UPDATE iam.security_policy SET require_mfa=true）即恢复原行为。
-- 只加不删、可重复执行（已有开关行不被覆盖）。
-- 回退：sql/baseline/next/rollback/010_iam_mfa_policy_down.sql
BEGIN;

CREATE TABLE IF NOT EXISTS iam.security_policy (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    require_mfa boolean NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE iam.security_policy IS '全局安全开关（单行）；require_mfa=false 表示不要求人员登记身份验证器';
ALTER TABLE iam.security_policy OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON TABLE iam.security_policy FROM PUBLIC;
INSERT INTO iam.security_policy(singleton, require_mfa) VALUES (true, false) ON CONFLICT (singleton) DO NOTHING;

CREATE OR REPLACE FUNCTION iam.mfa_required() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT coalesce((SELECT p.require_mfa FROM iam.security_policy p WHERE p.singleton), true)
$$;
ALTER FUNCTION iam.mfa_required() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.mfa_required() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.mfa_required() TO huahai_admin_data_rpc_owner, huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION iam.enforce_high_role_mfa() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'iam'
    AS $$
DECLARE
  assigned_role TEXT;
  user_mfa TEXT;
BEGIN
  SELECT role_code INTO assigned_role FROM iam.roles WHERE role_id = NEW.role_id;
  SELECT mfa_status INTO user_mfa FROM iam.admin_users WHERE user_id = NEW.user_id;
  IF assigned_role IN (
    'PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER', 'CONTROL_OPERATOR'
  ) AND iam.mfa_required() AND user_mfa <> 'ENROLLED' THEN
    RAISE EXCEPTION 'high-privilege role requires enrolled TOTP MFA';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION iam.enforce_high_role_mfa() OWNER TO huahai_owner;

CREATE OR REPLACE FUNCTION iam.company_member_access_allowed(actor_iam uuid, org uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
 SELECT org IS NULL OR EXISTS(
  SELECT 1 FROM iam.admin_users a WHERE a.user_id=actor_iam AND a.status='ACTIVE'
  AND (NOT iam.mfa_required() OR (a.mfa_status='ENROLLED' AND EXISTS(
   SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=a.user_id
   AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)))
  AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=a.user_id AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 OR NOT EXISTS(SELECT 1 FROM farm.business_users b JOIN farm.company_memberships m USING(user_id)
  WHERE b.linked_admin_user_id=actor_iam AND m.organization_id=org AND m.status<>'ACTIVE')
$$;
ALTER FUNCTION iam.company_member_access_allowed(uuid,uuid) OWNER TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION iam.company_permission_owner_active(target uuid, org uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam'
    AS $$
 SELECT iam.company_member_access_allowed(target,org) AND (EXISTS(SELECT 1 FROM iam.company_permission_owners o JOIN iam.admin_users u USING(user_id)
 WHERE o.user_id=target AND o.organization_id=org AND o.state='ACTIVE' AND u.status='ACTIVE' AND (NOT iam.mfa_required() OR (u.mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)))
 AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org
 AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))))
$$;
ALTER FUNCTION iam.company_permission_owner_active(uuid,uuid) OWNER TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION iam.company_full_access_active(target uuid, org uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam'
    AS $$
 SELECT iam.company_permission_owner_active(target,org) OR EXISTS(
  SELECT 1 FROM iam.admin_users a WHERE a.user_id=target AND a.status='ACTIVE' AND (NOT iam.mfa_required() OR (a.mfa_status='ENROLLED'
  AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target
   AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)))
  AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=target AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
$$;
ALTER FUNCTION iam.company_full_access_active(uuid,uuid) OWNER TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION iam.function_action_eligible(target uuid, org uuid, station uuid, permission text, legacy_roles text[]) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam'
    AS $$
 SELECT iam.company_member_access_allowed(target,org) AND (EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE' AND (NOT iam.mfa_required() OR (u.mfa_status='ENROLLED'
 AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)))
 AND iam.function_override(target,org,permission) IS DISTINCT FROM false
 AND iam.function_override(target,org,'surface.backend.access') IS DISTINCT FROM false
 AND NOT EXISTS(SELECT 1 FROM iam.function_permission_sets s WHERE s.user_id=target AND s.organization_id=org AND s.surface_mode='SCREEN_ONLY')
 AND (iam.function_override(target,org,permission) IS TRUE OR EXISTS(
 SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=target AND r.status='ACTIVE' AND r.role_code=ANY(legacy_roles) AND p.permission_code=permission
 AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 AND (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=target AND r.status='ACTIVE' AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
 OR (org IS NOT NULL AND EXISTS(SELECT 1 FROM iam.user_organization_scopes os WHERE os.user_id=target AND os.organization_id=org AND os.valid_from<=now() AND (os.valid_until IS NULL OR os.valid_until>now()))
 AND (station IS NULL OR iam.company_full_access_active(target,org) OR coalesce(iam.linked_member_station_scope(target,org,station,true),
  NOT iam.station_scope_is_restricted(target) OR EXISTS(SELECT 1 FROM iam.user_station_scopes ss WHERE ss.user_id=target AND ss.station_id=station AND ss.valid_from<=now() AND (ss.valid_until IS NULL OR ss.valid_until>now()))))))))
$$;
ALTER FUNCTION iam.function_action_eligible(uuid,uuid,uuid,text,text[]) OWNER TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION iam.function_actor_can_manage(actor uuid, target uuid, org uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam'
    AS $$
 SELECT EXISTS(SELECT 1 FROM iam.admin_users a WHERE a.user_id=actor AND a.status='ACTIVE' AND (NOT iam.mfa_required() OR a.mfa_status='ENROLLED')
 AND (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor AND r.status='ACTIVE'
 AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
 OR (iam.company_permission_owner_active(actor,org)
 AND (iam.linked_company_member_exists(target,org) OR EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))
 AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=target AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))))
$$;
ALTER FUNCTION iam.function_actor_can_manage(uuid,uuid,uuid) OWNER TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.set_company_permission_owner(target uuid, org uuid, expected bigint, new_state text, change_reason text, command uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam'
    AS $$
DECLARE actor uuid; old iam.company_permission_owners%ROWTYPE; prior iam.company_permission_owner_events%ROWTYPE;
DECLARE result jsonb; hashed text;
BEGIN
 actor:=iam.require_capability('function.permissions.manage');
 PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:'||org::text,0));
 IF NOT iam.function_actor_can_manage(actor,actor,org) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 IF expected IS NULL OR expected<0 OR new_state NOT IN ('ACTIVE','REVOKED') OR command IS NULL OR change_reason IS NULL OR length(btrim(change_reason)) NOT BETWEEN 1 AND 2000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF new_state='ACTIVE' AND NOT iam.company_member_access_allowed(target,org)
  THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_TARGET_NOT_ELIGIBLE'; END IF;
 IF new_state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE' AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))) THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_TARGET_NOT_ELIGIBLE'; END IF;
 IF new_state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND (NOT iam.mfa_required() OR (u.mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)))) THEN RAISE EXCEPTION 'HUAI_REASON:MFA_ENROLLMENT_REQUIRED'; END IF;
 IF new_state='ACTIVE' AND EXISTS(SELECT 1 FROM iam.function_permission_sets p WHERE p.user_id=target AND p.organization_id=org AND (p.surface_mode='SCREEN_ONLY' OR EXISTS(SELECT 1 FROM jsonb_array_elements(p.grants) g WHERE g->>'permission_code'='surface.backend.access' AND g->>'allowed'='false'))) THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_REQUIRES_BACKEND'; END IF;
 hashed:=encode(public.digest(jsonb_build_object('target',target,'organization_id',org,'expected_version',expected,'state',new_state,'reason',btrim(change_reason))::text,'sha256'),'hex');
 SELECT * INTO prior FROM iam.company_permission_owner_events WHERE actor_id=actor AND command_id=command;
 IF FOUND THEN IF prior.request_hash<>hashed THEN RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT'; END IF;RETURN prior.after_value||jsonb_build_object('replayed',true);END IF;
 SELECT * INTO old FROM iam.company_permission_owners WHERE user_id=target AND organization_id=org FOR UPDATE;
 IF coalesce(old.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF old.state=new_state THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_STATE_UNCHANGED'; END IF;
 IF new_state='REVOKED' AND old.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_NOT_ACTIVE'; END IF;
 IF new_state='REVOKED' AND old.state='ACTIVE' AND NOT iam.company_full_access_active(actor,NULL) AND NOT EXISTS(SELECT 1 FROM iam.company_permission_owners o WHERE o.organization_id=org AND o.user_id<>target AND o.state='ACTIVE' AND iam.company_permission_owner_active(o.user_id,org)) THEN RAISE EXCEPTION 'HUAI_REASON:LAST_COMPANY_PERMISSION_OWNER:请先指定接任负责人，再撤销最后一位最高负责人'; END IF;
 INSERT INTO iam.company_permission_owners(organization_id,user_id,version,state,appointed_by) VALUES(org,target,expected+1,new_state,actor)
 ON CONFLICT(organization_id,user_id) DO UPDATE SET version=excluded.version,state=excluded.state,
 appointed_by=CASE WHEN excluded.state='ACTIVE' THEN actor ELSE company_permission_owners.appointed_by END,
 appointed_at=CASE WHEN excluded.state='ACTIVE' THEN now() ELSE company_permission_owners.appointed_at END,updated_at=now();
 SELECT to_jsonb(o)||jsonb_build_object('replayed',false) INTO result FROM iam.company_permission_owners o WHERE o.organization_id=org AND o.user_id=target;
 INSERT INTO iam.company_permission_owner_events(organization_id,user_id,actor_id,version,command_id,request_hash,reason,before_value,after_value) VALUES(org,target,actor,expected+1,command,hashed,btrim(change_reason),CASE WHEN old.user_id IS NULL THEN NULL ELSE to_jsonb(old) END,result);
 INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash) VALUES(command,actor::text,'iam.company_permission_owner.replace',target::text,'RECORDED','COMPANY_PERMISSION_OWNER_CHANGED',hashed);
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid) OWNER TO huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.phone_identity(op text, p jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'iam', 'admin_rpc'
    AS $_$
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
     AND NOT EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id=uid AND (NOT iam.mfa_required() OR mfa_status='ENROLLED'));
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
END $_$;
ALTER FUNCTION admin_rpc.phone_identity(text,jsonb) OWNER TO huahai_admin_rpc_owner;

COMMIT;
