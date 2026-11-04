-- 恢复后按新岗位的显式功能授权，不把维护自动扩成新增。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$
DECLARE
 fn regprocedure:=to_regprocedure('iam.function_override(uuid,uuid,text)');
 source text;
 marker text:=$m$  CASE code WHEN 'gateway:create' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update')
   WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END,$m$;
 replacement text:=$m$  CASE WHEN NOT EXISTS (SELECT 1 FROM iam.function_permission_sets s
   WHERE s.user_id=target AND s.organization_id=org AND NOT s.inherit_role_permissions) THEN
   CASE code WHEN 'gateway:create' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update')
    WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END
  END,$m$;
BEGIN
 SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef AND provolatile='s'
  AND pg_get_userbyid(proowner)='huahai_admin_rpc_owner';
 IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1
  OR position('AND NOT s.inherit_role_permissions' IN source)=0 THEN
  RAISE EXCEPTION '132 当前权限函数不是已知成员停用版本，停止更新';
 END IF;
 EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,replacement));
END $$;
COMMIT;
