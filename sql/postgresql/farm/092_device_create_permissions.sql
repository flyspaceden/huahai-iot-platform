-- 新增和维护可独立设置；未设置新动作时保留旧维护授权及其显式禁用。
BEGIN;
SET LOCAL lock_timeout='10s';
INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required)
VALUES('gateway:create','gateway','create','SENSITIVE',false),
 ('sensor:create','sensor','create','SENSITIVE',false);
INSERT INTO iam.function_permission_catalog(permission_code,label,group_code,platform_only,delegable)
VALUES('gateway:create','网关 · 新增','gateway',false,true),
 ('sensor:create','传感器 · 新增','sensor',false,true);
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT rp.role_id,n.permission_id FROM iam.role_permissions rp JOIN iam.permissions old USING(permission_id)
JOIN iam.permissions n ON n.permission_code=CASE old.permission_code
 WHEN 'gateway:update' THEN 'gateway:create' WHEN 'sensor:update' THEN 'sensor:create' END
WHERE old.permission_code IN('gateway:update','sensor:update');

ALTER FUNCTION iam.permission_for_admin_action(text) RENAME TO permission_for_admin_action_pre_device_create_092;
CREATE FUNCTION iam.permission_for_admin_action(target_action text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,iam AS $$
 SELECT CASE target_action WHEN 'gateway.create' THEN 'gateway:create' WHEN 'sensor.create' THEN 'sensor:create'
 ELSE iam.permission_for_admin_action_pre_device_create_092(target_action) END
$$;
ALTER FUNCTION iam.permission_for_admin_action(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.permission_for_admin_action(text) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.permission_for_admin_action(text) TO huahai_admin_data_rpc_owner;

ALTER FUNCTION iam.function_override(uuid,uuid,text) RENAME TO function_override_pre_device_create_092;
CREATE FUNCTION iam.function_override(target uuid,org uuid,code text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT coalesce(iam.function_override_pre_device_create_092(target,org,code),
  CASE code WHEN 'gateway:create' THEN iam.function_override_pre_device_create_092(target,org,'gateway:update')
   WHEN 'sensor:create' THEN iam.function_override_pre_device_create_092(target,org,'sensor:update') END)
$$;
ALTER FUNCTION iam.function_override(uuid,uuid,text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.function_override(uuid,uuid,text) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.function_override(uuid,uuid,text) TO huahai_admin_data_rpc_owner;
COMMIT;
