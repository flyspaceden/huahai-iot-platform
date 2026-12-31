-- 先退后台代码再跑：新代码还在时，取程序文件会报错。
-- 158 的回退：删掉取程序文件的函数。之后插 USB 换程序取不到文件，别的都不受影响；没有数据要处理。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS admin_rpc.sensor_app_release_files(text);
COMMIT;
