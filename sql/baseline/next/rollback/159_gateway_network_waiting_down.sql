-- 159 的回退：删掉“有没有等着取的联网设置”这个函数。没有数据要处理；盒子回到每 10 分钟自己来取。可重复执行。
-- 新的下发服务还在时也能跑：问不到就不通知，别的不受影响。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS service_rpc.gateway_network_waiting(text);
COMMIT;
