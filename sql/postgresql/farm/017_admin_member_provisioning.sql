-- 依赖 permissions/003。IAM账号建立独立业务操作者；不按手机号/姓名合并微信身份。
BEGIN;
CREATE TABLE farm.admin_identity_events (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid REFERENCES iot.organizations,
 user_id uuid NOT NULL REFERENCES farm.business_users,admin_user_id uuid NOT NULL REFERENCES iam.admin_users,
 initiated_by uuid REFERENCES farm.business_users,action text NOT NULL CHECK(action IN ('SELF_MANAGEMENT_ACTOR','MEMBER_FROM_ADMIN')),
 details jsonb NOT NULL DEFAULT '{}'::jsonb,created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE farm.admin_identity_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.admin_identity_events FORCE ROW LEVEL SECURITY;
CREATE POLICY admin_identity_event_company ON farm.admin_identity_events TO huahai_admin_rpc_owner
 USING(organization_id IS NULL OR organization_id=farm.company())
 WITH CHECK(organization_id IS NULL OR organization_id=farm.company());
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.admin_identity_events
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
GRANT INSERT ON farm.admin_identity_events TO huahai_admin_rpc_owner;
GRANT SELECT,INSERT ON farm.business_users TO huahai_admin_rpc_owner;
GRANT SELECT,INSERT ON farm.company_memberships TO huahai_admin_rpc_owner;
CREATE POLICY trusted_admin_identity_bridge ON farm.business_users TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);

CREATE FUNCTION farm.current_admin_permission_company_ids() RETURNS uuid[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,farm AS $$
 SELECT coalesce(array_agg(o.organization_id),'{}'::uuid[]) FROM iam.company_permission_owners o
 WHERE o.user_id=nullif(current_setting('farm.admin_id',true),'')::uuid
 AND iam.company_permission_owner_active(o.user_id,o.organization_id)
$$;
ALTER FUNCTION farm.current_admin_permission_company_ids() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_admin_permission_company_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_admin_permission_company_ids() TO huahai_farm_runtime;
CREATE POLICY farm_current_admin_owner_directory ON iot.organizations FOR SELECT TO huahai_farm_runtime
 USING(organization_id=ANY(farm.current_admin_permission_company_ids()));

CREATE FUNCTION farm.ensure_current_admin_actor() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,farm AS $$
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
END $$;
ALTER FUNCTION farm.ensure_current_admin_actor() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.ensure_current_admin_actor() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ensure_current_admin_actor() TO huahai_farm_runtime;

CREATE FUNCTION farm.add_current_company_admin_member(target uuid,requested_role text,requested_scope text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,farm AS $$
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
END $$;
ALTER FUNCTION farm.add_current_company_admin_member(uuid,text,text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.add_current_company_admin_member(uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.add_current_company_admin_member(uuid,text,text) TO huahai_farm_runtime;
COMMIT;
