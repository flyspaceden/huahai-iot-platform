-- 停用仅撤本公司旧配置；已有成员不回填。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.member_permission_audits ADD COLUMN access_before jsonb;
ALTER TABLE iam.function_permission_sets ADD COLUMN inherit_role_permissions boolean NOT NULL DEFAULT true;
DO $$
DECLARE tab regclass; old_name text; matches integer;
BEGIN
 FOREACH tab IN ARRAY ARRAY['iam.user_organization_scopes'::regclass,'iam.user_station_scopes'::regclass] LOOP
  SELECT count(*),min(conname) INTO matches,old_name FROM pg_constraint
   WHERE conrelid=tab AND contype='c'
    AND pg_get_expr(conbin,conrelid)='((valid_until IS NULL) OR (valid_until > valid_from))';
  IF matches<>1 THEN RAISE EXCEPTION '128 IAM范围间隔约束不匹配：%',tab; END IF;
  EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I',tab,old_name);
  EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I CHECK(valid_until IS NULL OR valid_until>=valid_from)',tab,old_name);
 END LOOP;
END $$;
-- 只有同事务停用桥的内部身份可立即结束（含取消未来）两类公司资源范围。
DO $$
DECLARE fn oid:=to_regprocedure('iam.enforce_assignment_history()'); source text; marker text;
BEGIN
 SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND NOT prosecdef;
 marker:=$m$  IF OLD.valid_until IS NOT NULL AND NEW.valid_until IS DISTINCT FROM OLD.valid_until THEN$m$;
 IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '128 IAM历史触发器位置不匹配';
 END IF;
 EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,$m$  IF current_user='huahai_admin_rpc_owner' AND TG_TABLE_SCHEMA='iam'
   AND TG_TABLE_NAME IN ('user_organization_scopes','user_station_scopes')
   AND NEW.valid_until=greatest(now(),OLD.valid_from)
   AND (OLD.valid_until IS NULL OR NEW.valid_until<OLD.valid_until) THEN
    RETURN NEW;
  END IF;
$m$||marker));
END $$;
-- 结束时间不改变历史行归属；不要因关闭旧基地范围升级全局账号版本并踢出其他公司。
DROP TRIGGER preserve_station_scope_limit ON iam.user_station_scopes;
CREATE TRIGGER preserve_station_scope_limit AFTER INSERT OR DELETE ON iam.user_station_scopes
 FOR EACH ROW EXECUTE FUNCTION iam.preserve_station_scope_limit();
GRANT SELECT(version) ON farm.company_memberships TO huahai_admin_rpc_owner;
GRANT UPDATE(valid_until) ON iam.user_organization_scopes,iam.user_station_scopes TO huahai_admin_rpc_owner;
GRANT SELECT(session_id,user_id,user_version,revoked_at,idle_expires_at,absolute_expires_at,mfa_assurance)
 ON iam.admin_sessions TO huahai_admin_rpc_owner;

CREATE FUNCTION farm.reset_linked_member_access(
 target_membership uuid, expected_version bigint, trace uuid, current_session uuid
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE company_id uuid:=farm.company(); actor_iam uuid; target_iam uuid; admin_ref text;
 owner_before iam.company_permission_owners%ROWTYPE; owner_after jsonb;
 settings_before iam.function_permission_sets%ROWTYPE; settings_after jsonb;
 is_platform boolean:=false; target_is_platform boolean; evidence text;
BEGIN
 IF company_id IS NULL OR trace IS NULL THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('company-permission-owner:'||company_id::text,0));
 IF NOT farm.current_actor_is_company_permission_owner() THEN RETURN 'SCOPE_FORBIDDEN'; END IF;
 SELECT b.linked_admin_user_id INTO actor_iam FROM farm.business_users b WHERE b.user_id=farm.actor();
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
END $$;
ALTER FUNCTION farm.reset_linked_member_access(uuid,bigint,uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.reset_linked_member_access(uuid,bigint,uuid,uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION farm.reset_linked_member_access(uuid,bigint,uuid,uuid) TO huahai_farm_runtime;

-- 没有显式新配置的动作不再从其他公司共用的全局角色继承。
CREATE OR REPLACE FUNCTION iam.function_override(target uuid,org uuid,code text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT coalesce(iam.function_override_pre_device_create_092(target,org,code),
  CASE code WHEN 'gateway:create' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update')
   WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END,
  (SELECT false FROM iam.function_permission_sets s WHERE s.user_id=target AND s.organization_id=org
   AND NOT s.inherit_role_permissions))
$$;

-- 既有读写合同增加一个布尔标记，普通权限编辑不会改变它。
DO $$
DECLARE sig text; source text; old_text text; new_text text; fn oid;
BEGIN
 FOR sig,old_text,new_text IN VALUES
  ('admin_rpc.get_function_permissions(uuid,uuid)',
   $a$'has_active_owner_appointment',EXISTS$a$,
   $a$'inherit_role_permissions',coalesce(data.inherit_role_permissions,true),'has_active_owner_appointment',EXISTS$a$),
  ('admin_rpc.list_function_users(uuid,uuid,integer)',
   $a$AS surface_mode,$a$,
   $a$AS surface_mode,coalesce(p.inherit_role_permissions,true) AS inherit_role_permissions,$a$),
  ('admin_rpc.set_function_permissions(uuid,uuid,bigint,jsonb,text,text,uuid)',
   $a$'updated_at',now(),'replayed',false$a$,
   $a$'updated_at',now(),'inherit_role_permissions',old.inherit_role_permissions,'replayed',false$a$),
  ('admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid)',
   $a$old.state='ACTIVE' AND NOT EXISTS$a$,
   $a$old.state='ACTIVE' AND NOT iam.company_full_access_active(actor,NULL) AND NOT EXISTS$a$)
 LOOP
  fn:=to_regprocedure(sig);
  SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef
   AND pg_get_userbyid(proowner)='huahai_admin_rpc_owner';
  IF source IS NULL OR (length(source)-length(replace(source,old_text,'')))/length(old_text)<>1 THEN
   RAISE EXCEPTION '128 IAM函数位置不匹配：%',sig;
  END IF;
  EXECUTE replace(pg_get_functiondef(fn),source,replace(source,old_text,new_text));
 END LOOP;
END $$;
COMMIT;
