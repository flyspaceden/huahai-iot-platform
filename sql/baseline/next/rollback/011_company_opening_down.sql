-- 回退 011_company_opening：删成员表触发器、删本迁移新增的函数、原样恢复本迁移改过的 farm.reset_linked_member_access、
-- 收回本迁移补充的授权。
-- 不删已开通的数据（公司、人员、影子后台账号、负责人行与事件、审计、幂等记录均保留）。
BEGIN;

-- 原样恢复 011 之前的 farm.reset_linked_member_access（函数体与 search_path 与原库逐字一致；属主与授权未改动）
CREATE OR REPLACE FUNCTION farm.reset_linked_member_access(target_membership uuid, expected_version bigint, trace uuid, current_session uuid)
 RETURNS text
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
DECLARE company_id uuid:=farm.company(); actor_iam uuid; target_iam uuid; admin_ref text;
 owner_before iam.company_permission_owners%ROWTYPE; owner_after jsonb;
 settings_before iam.function_permission_sets%ROWTYPE; settings_after jsonb;
 is_platform boolean:=false; target_is_platform boolean; evidence text;
BEGIN
 IF company_id IS NULL OR trace IS NULL THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:'||company_id::text,0));
 IF NOT farm.current_actor_is_company_permission_owner() THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 SELECT b.linked_admin_user_id INTO actor_iam FROM farm.business_users b WHERE b.user_id=farm.actor();
 IF actor_iam IS NULL AND nullif(current_setting('farm.admin_id',true),'') IS NULL THEN
  RETURN farm.reset_wechat_owner_linked_access(target_membership,expected_version,trace);
 END IF;
 admin_ref:=nullif(current_setting('farm.admin_id',true),'');
 IF admin_ref IS NOT NULL THEN
  IF actor_iam::text IS DISTINCT FROM admin_ref OR NOT EXISTS(
   SELECT 1 FROM iam.admin_sessions s JOIN iam.admin_users a USING(user_id)
   WHERE s.session_id=current_session AND s.user_id=actor_iam AND s.user_version=a.version
    AND s.revoked_at IS NULL AND s.idle_expires_at>now() AND s.absolute_expires_at>now()
    AND s.mfa_assurance IN ('TOTP','RECOVERY_CODE')
  ) THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
  SELECT EXISTS(
   SELECT 1 FROM iam.user_roles u JOIN iam.roles r USING(role_id)
   WHERE u.user_id=actor_iam AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
    AND u.valid_from<=now() AND (u.valid_until IS NULL OR u.valid_until>now())
  ) INTO is_platform;
 END IF;
 SELECT b.linked_admin_user_id INTO target_iam
 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=company_id AND m.membership_id=target_membership AND m.version=expected_version;
 IF NOT FOUND THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 IF target_iam IS NULL THEN RETURN NULL; END IF;
 SELECT EXISTS(
  SELECT 1 FROM iam.user_roles u JOIN iam.roles r USING(role_id)
  WHERE u.user_id=target_iam AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND u.valid_from<=now() AND (u.valid_until IS NULL OR u.valid_until>now())
 ) INTO target_is_platform;
 IF target_is_platform AND NOT is_platform THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 SELECT * INTO owner_before FROM iam.company_permission_owners
  WHERE organization_id=company_id AND user_id=target_iam AND state='ACTIVE' FOR UPDATE;
 IF FOUND THEN
  IF NOT is_platform AND NOT EXISTS(
   SELECT 1 FROM iam.company_permission_owners o WHERE o.organization_id=company_id
    AND o.user_id<>target_iam AND o.state='ACTIVE' AND iam.company_permission_owner_active(o.user_id,company_id)
  ) THEN RETURN 'LAST_COMPANY_PERMISSION_OWNER'; END IF;
  UPDATE iam.company_permission_owners o SET state='REVOKED',version=o.version+1,updated_at=now()
   WHERE o.organization_id=company_id AND o.user_id=target_iam RETURNING to_jsonb(o) INTO owner_after;
  evidence:=encode(public.digest(jsonb_build_object('trace',trace,'before',to_jsonb(owner_before),'after',owner_after)::text,'sha256'),'hex');
  INSERT INTO iam.company_permission_owner_events(
   organization_id,user_id,actor_id,version,command_id,request_hash,reason,before_value,after_value
  ) VALUES(company_id,target_iam,actor_iam,owner_before.version+1,gen_random_uuid(),evidence,
   '本公司成员停用或旧权限清理',to_jsonb(owner_before),owner_after);
  INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash)
   VALUES(trace,actor_iam::text,'iam.company_permission_owner.replace',target_iam::text,'RECORDED','COMPANY_PERMISSION_OWNER_CHANGED',evidence);
 END IF;
 UPDATE iam.user_organization_scopes SET valid_until=greatest(now(),valid_from)
 WHERE organization_id=company_id AND user_id=target_iam AND (valid_until IS NULL OR valid_until>now())
  AND (valid_until IS NULL OR valid_until>valid_from);
 UPDATE iam.user_station_scopes u SET valid_until=greatest(now(),u.valid_from) FROM iot.stations s
 WHERE s.station_id=u.station_id AND s.organization_id=company_id AND u.user_id=target_iam
  AND (u.valid_until IS NULL OR u.valid_until>now()) AND (u.valid_until IS NULL OR u.valid_until>u.valid_from);
 SELECT * INTO settings_before FROM iam.function_permission_sets
  WHERE user_id=target_iam AND organization_id=company_id FOR UPDATE;
 INSERT INTO iam.function_permission_sets AS p(user_id,organization_id,version,updated_by,inherit_role_permissions)
 VALUES(target_iam,company_id,1,actor_iam,false)
 ON CONFLICT(user_id,organization_id) DO UPDATE SET version=p.version+1,grants='[]',
  surface_mode='BACKEND_AND_SCREEN',updated_by=actor_iam,updated_at=now(),inherit_role_permissions=false
 RETURNING to_jsonb(p) INTO settings_after;
 evidence:=encode(public.digest(jsonb_build_object('trace',trace,'before',to_jsonb(settings_before),'after',settings_after)::text,'sha256'),'hex');
 INSERT INTO iam.function_permission_events(actor_id,user_id,organization_id,command_id,request_hash,before_value,after_value,reason)
 VALUES(actor_iam,target_iam,company_id,gen_random_uuid(),evidence,
  coalesce(to_jsonb(settings_before),'{}'),settings_after,'本公司成员停用或旧权限清理');
 INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,reason_code,context_hash)
 VALUES(trace,actor_iam::text,'iam.function_permissions.replace',target_iam::text,'RECORDED','FUNCTION_PERMISSIONS_UPDATED',evidence);
 RETURN NULL;
END $function$;

DROP TRIGGER IF EXISTS guard_super_admin_membership ON farm.company_memberships;
DROP FUNCTION IF EXISTS farm.guard_super_admin_membership();
DROP FUNCTION IF EXISTS admin_rpc.guard_super_admin_membership_change(uuid, uuid, text, text, uuid);
DROP FUNCTION IF EXISTS farm.assert_super_admin_change_allowed(uuid, uuid, text, text);
DROP FUNCTION IF EXISTS admin_rpc.assert_super_admin_change_allowed(uuid, uuid, text, text);
DROP FUNCTION IF EXISTS admin_rpc.find_user_by_phone_hash(text);
DROP FUNCTION IF EXISTS admin_rpc.set_own_password_without_old(text);
DROP FUNCTION IF EXISTS admin_rpc.list_company_super_admins(uuid);
DROP FUNCTION IF EXISTS admin_rpc.add_company_super_admin(uuid, text, text, text, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.open_company(text, text, text, text, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.provision_company_super_admin(uuid, text, text, text, text, uuid);

REVOKE SELECT, INSERT, UPDATE ON TABLE iam.idempotency_requests FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION admin_rpc.begin_idempotent_write(uuid, text, character, character) FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION admin_rpc.finish_idempotent_write(uuid, text, character, jsonb) FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION admin_rpc.write_success_audit(uuid, jsonb, text, text, jsonb, jsonb) FROM huahai_admin_rpc_owner;
REVOKE INSERT (name, credit_subject_ref, status, source_type, data_truth, truth_label, field_telemetry_verified),
       UPDATE (status) ON TABLE iot.organizations FROM huahai_admin_rpc_owner;
REVOKE INSERT (organization_id, public_join_enabled) ON TABLE farm.company_directory_settings FROM huahai_admin_rpc_owner;
REVOKE INSERT (login_name, display_name, password_hash, status) ON TABLE iam.admin_users FROM huahai_admin_rpc_owner;
REVOKE INSERT (user_id, role_id, valid_from, granted_by) ON TABLE iam.user_roles FROM huahai_admin_rpc_owner;
REVOKE UPDATE (linked_admin_user_id) ON TABLE farm.business_users FROM huahai_admin_rpc_owner;
REVOKE UPDATE (role_code, scope_mode, status, revoked_at) ON TABLE farm.company_memberships FROM huahai_admin_rpc_owner;

COMMIT;
