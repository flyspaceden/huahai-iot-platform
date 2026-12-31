-- 先退后台代码再跑：新代码还在时，取程序文件会报错。
-- 158 的回退：删掉取程序文件、顶掉卡住的升级这两个函数，收回为后者补的列授权。之后插 USB 换不了程序，别的都不受影响。
-- 已经顶掉的升级留着原样（状态是平台本来就有的 RECOVERY_REQUIRED），没有数据要处理。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS admin_rpc.sensor_app_deployment_replace(uuid, text, bigint, text, text, uuid, interval);
REVOKE UPDATE (status, last_error, updated_at) ON iot.sensor_app_deployments FROM huahai_admin_data_rpc_owner;
DROP FUNCTION IF EXISTS admin_rpc.sensor_app_release_files(text);
COMMIT;
