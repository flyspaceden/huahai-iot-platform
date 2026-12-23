-- 156 的回退：删掉按页读审计的两个函数。后台发现没有就退回整表读取（只是慢），不用重启服务，数据不受影响。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS admin_rpc.page_audit_events(jsonb, integer, integer);
DROP FUNCTION IF EXISTS admin_rpc.audit_event_organizations();
COMMIT;
