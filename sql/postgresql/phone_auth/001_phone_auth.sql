BEGIN;
-- Apply after IAM foundation as migration owner; runtime has RPC access only.
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_phone_owner') THEN
 CREATE ROLE huahai_phone_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
 END IF;
END $$;
GRANT USAGE ON SCHEMA iam,admin_rpc TO huahai_phone_owner;
CREATE TABLE IF NOT EXISTS iam.phone_challenges (
 challenge_id text PRIMARY KEY, phone_hash text NOT NULL, purpose text NOT NULL
 CHECK(purpose IN ('LOGIN','CHANGE_PHONE')), browser_hash text NOT NULL,
 code_hash text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 delivered boolean NOT NULL DEFAULT false, consumed boolean NOT NULL DEFAULT false,
 attempts integer NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS iam.phone_proofs (proof_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 phone_hash text NOT NULL, purpose text NOT NULL, browser_hash text NOT NULL,
 expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '5 minutes', consumed boolean NOT NULL DEFAULT false);
ALTER TABLE iam.phone_proofs OWNER TO huahai_phone_owner;
REVOKE ALL ON iam.phone_proofs FROM PUBLIC,huahai_admin_login;
CREATE TABLE IF NOT EXISTS iam.phone_budgets (budget_key text PRIMARY KEY, attempts timestamptz[] NOT NULL);
ALTER TABLE iam.phone_challenges OWNER TO huahai_phone_owner;
ALTER TABLE iam.phone_budgets OWNER TO huahai_phone_owner;
REVOKE ALL ON iam.phone_challenges,iam.phone_budgets FROM PUBLIC,huahai_admin_login;
CREATE OR REPLACE FUNCTION admin_rpc.phone_challenge(op text,p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE r iam.phone_challenges%ROWTYPE; k text; keys text[]; limits integer[];
 ats timestamptz[]; proof uuid; i integer; n timestamptz:=clock_timestamp();
BEGIN
 -- Lock serializes both per-phone invalidation and budget accounting across workers.
 PERFORM pg_advisory_xact_lock(776428194);
 IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR op NOT IN ('request','delivery','verify')
 OR jsonb_typeof(p->'challenge_id') IS DISTINCT FROM 'string' OR length(p->>'challenge_id') NOT BETWEEN 32 AND 128 THEN
 RETURN jsonb_build_object('error','INVALID_CHALLENGE'); END IF;
 IF op='delivery' AND jsonb_typeof(p->'success') IS DISTINCT FROM 'boolean' THEN
 RETURN jsonb_build_object('error','INVALID_CHALLENGE'); END IF;
 IF op IN ('request','verify') AND (
 jsonb_typeof(p->'purpose') IS DISTINCT FROM 'string' OR p->>'purpose' NOT IN ('LOGIN','CHANGE_PHONE')
 OR coalesce(p->>'browser_hash','')!~'^[0-9a-f]{64}$'
 OR coalesce(p->>'code_hash','')!~'^[0-9a-f]{64}$'
 OR coalesce(p->>'client_hash','')!~'^[0-9a-f]{64}$') THEN
 RETURN jsonb_build_object('error','INVALID_CHALLENGE'); END IF;
 IF op='request' AND coalesce(p->>'phone_hash','')!~'^[0-9a-f]{64}$' THEN
 RETURN jsonb_build_object('error','INVALID_CHALLENGE'); END IF;
 IF op='delivery' THEN
 UPDATE iam.phone_challenges SET delivered=(p->>'success')::boolean,
 consumed=consumed OR NOT (p->>'success')::boolean WHERE challenge_id=p->>'challenge_id';
 RETURN '{}'::jsonb;
 ELSIF op='request' THEN
 IF p->>'purpose' NOT IN ('LOGIN','CHANGE_PHONE') THEN RETURN jsonb_build_object('error','INVALID_CHALLENGE'); END IF;
 IF EXISTS(SELECT 1 FROM iam.phone_challenges WHERE phone_hash=p->>'phone_hash'
 AND created_at>n-interval '60 seconds') THEN RETURN jsonb_build_object('error','RATE_LIMITED'); END IF;
 keys:=ARRAY['send-phone:'||(p->>'phone_hash'),'send-client:'||(p->>'client_hash'),'send-global'];
 limits:=ARRAY[5,20,1000];
 ELSIF op='verify' THEN
 SELECT * INTO r FROM iam.phone_challenges WHERE challenge_id=p->>'challenge_id' FOR UPDATE;
 keys:=ARRAY['verify-client:'||(p->>'client_hash')]; limits:=ARRAY[40];
 IF r.challenge_id IS NOT NULL THEN keys:=array_append(keys,'verify-phone:'||r.phone_hash); limits:=array_append(limits,10); END IF;
 ELSE RAISE EXCEPTION 'unsupported phone operation'; END IF;
 FOR i IN 1..array_length(keys,1) LOOP
 k:=keys[i];
 INSERT INTO iam.phone_budgets VALUES(k,'{}') ON CONFLICT DO NOTHING;
 SELECT coalesce(array_agg(a),'{}') INTO ats FROM iam.phone_budgets b,
 unnest(b.attempts) a WHERE b.budget_key=k AND a>n-interval '1 hour';
 UPDATE iam.phone_budgets SET attempts=ats WHERE budget_key=k;
 IF cardinality(ats)>=limits[i] THEN RETURN jsonb_build_object('error','RATE_LIMITED'); END IF;
 END LOOP;
 UPDATE iam.phone_budgets SET attempts=array_append(attempts,n) WHERE budget_key=ANY(keys);
 IF op='request' THEN
 UPDATE iam.phone_challenges SET consumed=true WHERE phone_hash=p->>'phone_hash' AND purpose=p->>'purpose';
 INSERT INTO iam.phone_challenges(challenge_id,phone_hash,purpose,browser_hash,code_hash)
 VALUES(p->>'challenge_id',p->>'phone_hash',p->>'purpose',p->>'browser_hash',p->>'code_hash');
 RETURN '{}'::jsonb;
 END IF;
 UPDATE iam.phone_challenges SET attempts=attempts+1 WHERE challenge_id=r.challenge_id;
 IF r.challenge_id IS NULL OR r.attempts>=5 OR r.consumed OR NOT r.delivered OR r.created_at+interval '5 minutes'<=n
 OR r.browser_hash IS DISTINCT FROM p->>'browser_hash' OR r.purpose IS DISTINCT FROM p->>'purpose'
 OR r.code_hash IS DISTINCT FROM p->>'code_hash' THEN
 RETURN jsonb_build_object('error','INVALID_CODE'); END IF;
 UPDATE iam.phone_challenges SET consumed=true WHERE challenge_id=r.challenge_id;
 INSERT INTO iam.phone_proofs(phone_hash,purpose,browser_hash) VALUES(r.phone_hash,r.purpose,r.browser_hash)
 RETURNING proof_id INTO proof;
 RETURN jsonb_build_object('phone_hash',r.phone_hash,'purpose',r.purpose,'proof_id',proof);
END $$;
ALTER FUNCTION admin_rpc.phone_challenge(text,jsonb) OWNER TO huahai_phone_owner;
REVOKE ALL ON FUNCTION admin_rpc.phone_challenge(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.phone_challenge(text,jsonb) TO huahai_admin_login;

CREATE TABLE IF NOT EXISTS iam.phone_identities (
 phone_hash text PRIMARY KEY, user_id uuid UNIQUE NOT NULL REFERENCES iam.admin_users,
 password_disabled boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS iam.phone_invitations (
 invitation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 phone_hash text NOT NULL REFERENCES iam.phone_identities ON UPDATE CASCADE,
 user_id uuid NOT NULL REFERENCES iam.admin_users,
 change_request_id uuid UNIQUE NOT NULL REFERENCES iam.change_requests,
 expires_at timestamptz NOT NULL, accepted_at timestamptz
);
CREATE TABLE IF NOT EXISTS iam.phone_used_stepups (challenge_hash text PRIMARY KEY);
ALTER TABLE iam.phone_used_stepups OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON iam.phone_used_stepups FROM PUBLIC,huahai_admin_login;
CREATE TABLE IF NOT EXISTS iam.phone_auth_audit (event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 user_id uuid NOT NULL, action text NOT NULL, occurred_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE IF NOT EXISTS iam.phone_onboarding (
 token_hash text PRIMARY KEY, browser_hash text NOT NULL,
 user_id uuid NOT NULL REFERENCES iam.admin_users,
 expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '10 minutes',
 consumed boolean NOT NULL DEFAULT false, mfa_attempts integer NOT NULL DEFAULT 0
);
ALTER TABLE iam.phone_auth_audit OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.phone_identities OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.phone_invitations OWNER TO huahai_admin_rpc_owner;
ALTER TABLE iam.phone_onboarding OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON iam.phone_auth_audit,iam.phone_identities,iam.phone_invitations,iam.phone_onboarding FROM PUBLIC,huahai_admin_login;
GRANT SELECT,UPDATE ON iam.phone_proofs TO huahai_admin_rpc_owner;
GRANT SELECT,UPDATE ON iam.phone_challenges TO huahai_admin_rpc_owner;
GRANT INSERT,UPDATE ON iam.admin_mfa_credentials TO huahai_admin_rpc_owner;
GRANT UPDATE(mfa_status) ON iam.admin_users TO huahai_admin_rpc_owner;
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
ALTER FUNCTION admin_rpc.phone_identity(text,jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.phone_identity(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.phone_identity(text,jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION iam.phone_invitation_apply_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
BEGIN
 IF NEW.status='APPLIED' AND OLD.status IS DISTINCT FROM 'APPLIED'
 AND NEW.object_type='admin_user' AND (
 EXISTS(SELECT 1 FROM iam.admin_users WHERE user_id::text=NEW.object_id AND login_name LIKE 'sms\_%' ESCAPE '\')
 OR EXISTS(SELECT 1 FROM iam.phone_invitations WHERE change_request_id=NEW.request_id))
 AND NOT EXISTS(SELECT 1 FROM iam.phone_invitations WHERE change_request_id=NEW.request_id
 AND accepted_at IS NOT NULL AND expires_at>clock_timestamp()) THEN
 RAISE EXCEPTION 'HUAI_REASON:PHONE_INVITATION_REQUIRED'; END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION iam.phone_invitation_apply_guard() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.phone_invitation_apply_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS phone_invitation_apply_guard ON iam.change_requests;
CREATE TRIGGER phone_invitation_apply_guard BEFORE UPDATE ON iam.change_requests
FOR EACH ROW EXECUTE FUNCTION iam.phone_invitation_apply_guard();

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details)
VALUES('phone_auth_001',encode(public.digest('phone_auth_001:v1:proof-bound-onboarding','sha256'),'hex'),
 'APPLIED','{"proof_bound":true,"maker_checker_guard":true,"pending_mfa":true}')
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=clock_timestamp(),
 contract_checksum=EXCLUDED.contract_checksum,details=EXCLUDED.details;
CREATE OR REPLACE FUNCTION admin_rpc.phone_contract() RETURNS jsonb
LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc AS $$
 SELECT jsonb_build_object('contract','phone_auth_001:v1:proof-bound-onboarding','complete',
 EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='phone_auth_001' AND status='APPLIED'
 AND contract_checksum=encode(public.digest('phone_auth_001:v1:proof-bound-onboarding','sha256'),'hex'))
 AND to_regclass('iam.phone_proofs') IS NOT NULL
 AND to_regclass('iam.phone_used_stepups') IS NOT NULL
 AND to_regclass('iam.phone_challenges') IS NOT NULL
 AND to_regclass('iam.phone_onboarding') IS NOT NULL
 AND to_regclass('iam.phone_invitations') IS NOT NULL
 AND to_regprocedure('admin_rpc.phone_challenge(text,jsonb)') IS NOT NULL
 AND to_regprocedure('admin_rpc.phone_identity(text,jsonb)') IS NOT NULL
 AND EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid='iam.change_requests'::regclass
 AND tgname='phone_invitation_apply_guard' AND tgenabled='O'
 AND tgfoid='iam.phone_invitation_apply_guard()'::regprocedure));
$$;
ALTER FUNCTION admin_rpc.phone_contract() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.phone_contract() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.phone_contract() TO huahai_admin_login;
COMMIT;
