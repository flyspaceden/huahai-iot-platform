-- 平台跨公司权限管理标志只由原IAM实时super-admin校验后的服务端设置。
CREATE POLICY trusted_platform_farm_directory ON iot.organizations FOR SELECT TO huahai_farm_runtime
 USING(current_setting('farm.platform_super_admin',true)='true' AND farm.actor() IS NOT NULL);
