-- 126候选：仅将既有可信最高身份接入照片日期授权，不改日期/事务/原件保护。
-- 未经Root非作者审查与应用授权，不得执行。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $patch126$
DECLARE
 target regprocedure:=to_regprocedure('farm.freeze_photo_capture_date(uuid,text)');
 original text; definition text; changed text; before_attributes jsonb; after_attributes jsonb;
 member_marker text:=$m126a$ IF requested_cause NOT IN ('CREATE','AUTO_ASSIGN','EXPLICIT_CORRECTION') OR NOT EXISTS(
  SELECT 1 FROM farm.business_users u JOIN farm.company_memberships m USING(user_id)
  WHERE u.user_id=farm.actor() AND u.status='ACTIVE' AND m.organization_id=farm.company() AND m.status='ACTIVE'
 ) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
$m126a$;
 member_replacement text:=$m126b$ IF requested_cause NOT IN ('CREATE','AUTO_ASSIGN','EXPLICIT_CORRECTION') OR NOT (EXISTS(
  SELECT 1 FROM farm.business_users u JOIN farm.company_memberships m USING(user_id)
  WHERE u.user_id=farm.actor() AND u.status='ACTIVE' AND m.organization_id=farm.company() AND m.status='ACTIVE'
 ) OR farm.current_actor_is_company_permission_owner()) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
$m126b$;
 actor_marker text:=$m126c$  OR NOT(p.original_author_id=farm.actor() OR EXISTS($m126c$;
 actor_replacement text:=$m126d$  OR NOT(p.original_author_id=farm.actor() OR farm.current_actor_is_company_permission_owner() OR EXISTS($m126d$;
BEGIN
 SELECT p.prosrc,(to_jsonb(p)-'prosrc'-'prosqlbody'-'proargdefaults')||jsonb_build_object(
  'arguments',pg_get_function_arguments(p.oid),'result',pg_get_function_result(p.oid))
 INTO original,before_attributes FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=target AND l.lanname='plpgsql' AND p.prosecdef AND p.provolatile='v'
  AND pg_get_userbyid(p.proowner)='huahai_farm_photo_date_owner'
  AND replace(array_to_string(p.proconfig,'|'),' ','')='search_path=pg_catalog,pg_temp'
  AND has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE')
  AND NOT EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) q
   WHERE q.grantee=0 AND q.privilege_type='EXECUTE');
 IF original IS NULL OR md5(original)<>'5a5710e73dfb9c477982d003b70f7a3b'
  OR (length(original)-length(replace(original,member_marker,'')))/length(member_marker)<>1
  OR (length(original)-length(replace(original,actor_marker,'')))/length(actor_marker)<>1 THEN
  RAISE EXCEPTION '126 照片日期函数基线、属性或唯一标记不符，已停止';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
  WHERE p.oid=to_regprocedure('farm.current_actor_is_company_permission_owner()')
   AND md5(p.prosrc)='76080c2091dd4b806fa103510e14a0df' AND p.prosecdef AND l.lanname='sql' AND p.provolatile='s'
   AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner'
   AND replace(array_to_string(p.proconfig,'|'),' ','')='search_path=pg_catalog,farm,iam'
   AND has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE')
   AND NOT EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) q
    WHERE q.grantee=0 AND q.privilege_type='EXECUTE'))
  OR NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
   WHERE p.oid=to_regprocedure('iam.company_full_access_active(uuid,uuid)')
    AND md5(p.prosrc)='773110ae11ea69dd5f330f8454790f5d' AND p.prosecdef AND l.lanname='sql' AND p.provolatile='s'
    AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner'
    AND replace(array_to_string(p.proconfig,'|'),' ','')='search_path=pg_catalog,iam')
  OR NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
   WHERE p.oid=to_regprocedure('iam.company_permission_owner_active(uuid,uuid)')
    AND md5(p.prosrc)='384b50a2d70a05ec017f782af7e188b5' AND p.prosecdef AND l.lanname='sql' AND p.provolatile='s'
    AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner'
    AND replace(array_to_string(p.proconfig,'|'),' ','')='search_path=pg_catalog,iam')
  OR NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
   WHERE p.oid=to_regprocedure('iam.company_member_access_allowed(uuid,uuid)')
    AND md5(p.prosrc)='4b2cf07edfa274d319670056e4efe09d' AND p.prosecdef AND l.lanname='sql' AND p.provolatile='s'
    AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner'
    AND replace(array_to_string(p.proconfig,'|'),' ','')='search_path=pg_catalog,pg_temp')
  OR has_function_privilege('huahai_farm_photo_date_owner',
   'farm.current_actor_is_company_permission_owner()','EXECUTE') THEN
  RAISE EXCEPTION '126 可信最高身份函数或内部调用权基线不符，已停止';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_photo_date_owner'
   AND NOT rolcanlogin AND NOT rolinherit AND NOT rolsuper AND NOT rolbypassrls)
  OR pg_has_role('huahai_farm_runtime','huahai_farm_photo_date_owner','MEMBER')
  OR pg_has_role('huahai_admin_login','huahai_farm_photo_date_owner','MEMBER') THEN
  RAISE EXCEPTION '126 内部照片日期角色边界不符，已停止';
 END IF;
 -- 只给既有NOLOGIN/NOBYPASS内部角色调用布尔资格函数；不授表权或登录角色成员资格。
 GRANT EXECUTE ON FUNCTION farm.current_actor_is_company_permission_owner() TO huahai_farm_photo_date_owner;
 definition:=pg_get_functiondef(target);
 EXECUTE replace(replace(definition,member_marker,member_replacement),actor_marker,actor_replacement);
 SELECT p.prosrc,(to_jsonb(p)-'prosrc'-'prosqlbody'-'proargdefaults')||jsonb_build_object(
  'arguments',pg_get_function_arguments(p.oid),'result',pg_get_function_result(p.oid))
 INTO changed,after_attributes FROM pg_proc p WHERE p.oid=target;
 IF md5(changed)<>'f099a967aa5f43ad8550608d9dbdb6e1' OR before_attributes IS DISTINCT FROM after_attributes THEN
  RAISE EXCEPTION '126 照片日期函数正文或安全属性保持失败，已回滚';
 END IF;
END $patch126$;
COMMIT;
