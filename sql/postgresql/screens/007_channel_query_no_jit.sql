-- 每基地只有少量最新通道；JIT 编译开销超过实际读取，配置仅限此 RPC。
-- 保留原 SQL、RLS、IAM、force_generic_plan 和五秒查询上限，不更改历史数据。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text)
 SET jit='off';
COMMIT;
