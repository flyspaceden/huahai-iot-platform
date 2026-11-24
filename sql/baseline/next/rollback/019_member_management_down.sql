-- 回退 019_member_management：恢复 012 版认领判定 / 执行、010 版 admin_rpc.phone_identity，删本迁移新增的函数、
-- 申请的基地列（连同外键与索引）、收回补充授权；认领记录的结果检查收窄回 CLAIM / REBIND / MERGE（NOT VALID，
-- 已写的 RETIRE / UNBIND 行保留，记录表只追加不可删）。
-- 不回退已发生的数据：已添加 / 恢复的人员与成员关系、清掉的号码与微信绑定、换过的手机号与电脑登录名都保留；
-- 让号时解除的旧电脑账号关联也不恢复（旧账号已是 released_…、不能登录；原关联留在 RETIRE 记录的 moved_admin_user_id）；
-- 加入申请上已选的基地随列删除（申请本身保留）。可重复执行。
BEGIN;

DROP FUNCTION IF EXISTS farm.change_own_phone(text, text);
DROP FUNCTION IF EXISTS farm.sync_shadow_display_name(uuid);
DROP FUNCTION IF EXISTS admin_rpc.sync_shadow_display_name(uuid, text);
DROP FUNCTION IF EXISTS admin_rpc.sync_shadow_phone(uuid, text);
DROP FUNCTION IF EXISTS farm.company_member_identity_flags();
DROP FUNCTION IF EXISTS farm.unbind_member_wechat(uuid);
DROP FUNCTION IF EXISTS farm.restore_member_phone(uuid, text);
DROP FUNCTION IF EXISTS farm.add_member_by_phone(text, text, text, text, text);
DROP FUNCTION IF EXISTS farm.member_phone_check(text);
DROP FUNCTION IF EXISTS farm.member_phone_outcome(uuid, text);
DROP FUNCTION IF EXISTS farm.join_request_station_name(uuid);
DROP FUNCTION IF EXISTS farm.public_join_stations(uuid);

-- 012 原文（去掉 RETIRE）；须先于删除 release_person_phone / person_fully_stopped
CREATE OR REPLACE FUNCTION farm.phone_claim_outcome(target text)
RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me farm.business_users%ROWTYPE;
  other farm.business_users%ROWTYPE;
  me_blank boolean;
  ref record;
  referenced boolean;
BEGIN
  -- 读别人的行依赖属主能绕过行级策略（见文件头）；做不到就拒绝，不在看不全时判定
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF farm.actor() IS NULL OR target IS NULL THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO other FROM farm.business_users b WHERE b.phone = target AND b.user_id <> farm.actor();
  IF NOT FOUND THEN RETURN 'NEW'; END IF;
  IF other.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO me FROM farm.business_users b WHERE b.user_id = farm.actor();
  IF NOT FOUND OR me.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;

  me_blank := me.phone_verified_at IS NULL AND me.linked_admin_user_id IS NULL
    AND EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = me.user_id)
    AND NOT EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = me.user_id)
    AND NOT EXISTS (SELECT 1 FROM farm.company_join_requests j WHERE j.user_id = me.user_id);

  IF EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = other.user_id) THEN
    RETURN CASE WHEN me_blank THEN 'REBIND' ELSE 'CONFLICT' END;
  END IF;
  IF me_blank THEN RETURN 'CLAIM'; END IF;

  -- 以下为 MERGE 候选：对方必须没有历史
  IF other.phone_verified_at IS NOT NULL THEN RETURN 'CONFLICT'; END IF;
  FOR ref IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, a.attname AS column_name
    FROM pg_catalog.pg_constraint k
    JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_catalog.pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
    WHERE k.contype = 'f' AND k.confrelid = 'farm.business_users'::pg_catalog.regclass
      AND pg_catalog.array_length(k.conkey, 1) = 1
      AND (n.nspname, c.relname, a.attname) NOT IN (
        ('farm', 'company_memberships', 'user_id'),
        ('farm', 'wechat_identities', 'user_id'),
        ('farm', 'phone_bind_challenges', 'user_id'))
    ORDER BY 1, 2, 3
  LOOP
    EXECUTE pg_catalog.format('SELECT EXISTS (SELECT 1 FROM %I.%I WHERE %I = $1)',
                              ref.schema_name, ref.table_name, ref.column_name)
      INTO referenced USING other.user_id;
    IF referenced THEN RETURN 'CONFLICT'; END IF;
  END LOOP;

  -- MERGE 结构条件
  IF me.linked_admin_user_id IS NOT NULL AND other.linked_admin_user_id IS NOT NULL THEN RETURN 'CONFLICT'; END IF;
  IF EXISTS (
    SELECT 1 FROM farm.company_memberships a JOIN farm.company_memberships b ON b.organization_id = a.organization_id
    WHERE a.user_id = me.user_id AND b.user_id = other.user_id) THEN
    RETURN 'CONFLICT';
  END IF;
  IF other.linked_admin_user_id IS NOT NULL AND me.linked_admin_user_id IS NULL AND EXISTS (
    SELECT 1 FROM farm.company_permission_owners p WHERE p.user_id = me.user_id AND p.state = 'ACTIVE') THEN
    RETURN 'CONFLICT';
  END IF;
  RETURN 'MERGE';
END
$$;
ALTER FUNCTION farm.phone_claim_outcome(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_claim_outcome(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_claim_outcome(text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.claim_person_by_phone(target text)
RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id uuid := farm.actor();
  previous_company text := pg_catalog.current_setting('farm.organization_id', true);
  other farm.business_users%ROWTYPE;
  outcome text;
  moved farm.wechat_identities[];
  removed uuid[];
  moved_memberships uuid[] := ARRAY[]::uuid[];
  membership record;
BEGIN
  -- 读别人的行依赖属主能绕过行级策略（见文件头）；做不到就拒绝，不在看不全时判定
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF me_id IS NULL OR target IS NULL OR target !~ '^\+861[3-9][0-9]{9}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 短信证明：当前人刚用过（已消费）这个号码的验证码
  IF NOT EXISTS (
    SELECT 1 FROM farm.phone_bind_challenges c
    WHERE c.user_id = me_id AND c.phone = target AND c.consumed_at IS NOT NULL
      AND c.consumed_at >= pg_catalog.transaction_timestamp() - interval '2 minutes') THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_PROOF_REQUIRED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || target, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = me_id OR b.phone = target ORDER BY b.user_id FOR UPDATE;

  outcome := farm.phone_claim_outcome(target);
  IF outcome = 'NEW' THEN RETURN me_id; END IF;
  IF outcome NOT IN ('CLAIM', 'REBIND', 'MERGE') THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
  END IF;
  SELECT * INTO STRICT other FROM farm.business_users b WHERE b.phone = target AND b.user_id <> me_id;

  IF outcome IN ('CLAIM', 'REBIND') THEN
    -- 当前人（空白）：取出微信身份后删除（身份行策略只允许写本人行，故先删后以对方身份插入）、作废会话、退役
    SELECT coalesce(pg_catalog.array_agg(w), ARRAY[]::farm.wechat_identities[]) INTO moved
    FROM farm.wechat_identities w WHERE w.user_id = me_id;
    IF pg_catalog.cardinality(moved) = 0 THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER'; END IF;
    DELETE FROM farm.wechat_identities w WHERE w.user_id = me_id;
    UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = me_id AND s.revoked_at IS NULL;
    UPDATE farm.business_users b SET status = 'DISABLED', phone = NULL, version = b.version + 1
    WHERE b.user_id = me_id;

    -- 对方：一个人同一时间只绑一个微信——删原有微信身份、作废全部会话，挂上当前微信，记为已验证
    PERFORM pg_catalog.set_config('farm.actor_id', other.user_id::text, true);
    SELECT coalesce(pg_catalog.array_agg(w.identity_id ORDER BY w.identity_id), ARRAY[]::uuid[]) INTO removed
    FROM farm.wechat_identities w WHERE w.user_id = other.user_id;
    DELETE FROM farm.wechat_identities w WHERE w.user_id = other.user_id;
    UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = other.user_id AND s.revoked_at IS NULL;
    INSERT INTO farm.wechat_identities(identity_id, user_id, appid, openid, unionid, created_at, last_login_at)
    SELECT m.identity_id, other.user_id, m.appid, m.openid, m.unionid, m.created_at, m.last_login_at
    FROM pg_catalog.unnest(moved) m;
    UPDATE farm.business_users b SET phone_verified_at = now(), version = b.version + 1
    WHERE b.user_id = other.user_id;
    PERFORM pg_catalog.set_config('farm.actor_id', me_id::text, true);
    INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, moved_identity_ids, removed_identity_ids)
    VALUES (outcome, me_id, other.user_id,
      ARRAY(SELECT m.identity_id FROM pg_catalog.unnest(moved) m ORDER BY m.identity_id), removed);
    RETURN other.user_id;
  END IF;

  -- MERGE：对方（无历史的空壳）先退役并让出手机号、影子账号，再把成员关系逐家移给当前人
  PERFORM pg_catalog.set_config('farm.actor_id', other.user_id::text, true);
  UPDATE farm.business_users b SET status = 'DISABLED', phone = NULL, linked_admin_user_id = NULL,
    version = b.version + 1
  WHERE b.user_id = other.user_id;
  UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = other.user_id AND s.revoked_at IS NULL;
  FOR membership IN
    SELECT m.membership_id, m.organization_id FROM farm.company_memberships m
    WHERE m.user_id = other.user_id ORDER BY m.organization_id
  LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', membership.organization_id::text, true);
    -- 只改 user_id：成员表守卫触发器（只在 role_code / status 变化时触发）不经过
    UPDATE farm.company_memberships m SET user_id = me_id, version = m.version + 1
    WHERE m.membership_id = membership.membership_id;
    moved_memberships := moved_memberships || membership.membership_id;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
  PERFORM pg_catalog.set_config('farm.actor_id', me_id::text, true);
  UPDATE farm.business_users b SET phone = target, phone_verified_at = now(),
    linked_admin_user_id = coalesce(other.linked_admin_user_id, b.linked_admin_user_id), version = b.version + 1
  WHERE b.user_id = me_id;
  INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, moved_membership_ids, moved_admin_user_id)
  VALUES ('MERGE', other.user_id, me_id, moved_memberships, other.linked_admin_user_id);
  RETURN me_id;
END
$$;
ALTER FUNCTION farm.claim_person_by_phone(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.claim_person_by_phone(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.claim_person_by_phone(text) TO huahai_farm_runtime;

DROP FUNCTION IF EXISTS farm.release_person_phone(uuid, uuid, text);
DROP FUNCTION IF EXISTS admin_rpc.release_shadow_phone(uuid);
DROP FUNCTION IF EXISTS farm.person_fully_stopped(uuid);
DROP FUNCTION IF EXISTS farm.current_actor_can_manage_members();
DROP FUNCTION IF EXISTS farm.current_actor_is_platform_super_admin();

-- 010 原文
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

ALTER TABLE farm.person_claim_events DROP CONSTRAINT IF EXISTS person_claim_events_outcome_check;
ALTER TABLE farm.person_claim_events ADD CONSTRAINT person_claim_events_outcome_check
  CHECK (outcome IN ('CLAIM', 'REBIND', 'MERGE')) NOT VALID;

DROP INDEX IF EXISTS farm.company_join_requests_station_idx;
ALTER TABLE farm.company_join_requests DROP CONSTRAINT IF EXISTS company_join_requests_station_fkey;
ALTER TABLE farm.company_join_requests DROP COLUMN IF EXISTS station_id;

REVOKE UPDATE (phone, phone_verified_at) ON TABLE farm.business_users FROM huahai_admin_rpc_owner;
REVOKE UPDATE (login_name, display_name) ON TABLE iam.admin_users FROM huahai_admin_rpc_owner;

COMMIT;
