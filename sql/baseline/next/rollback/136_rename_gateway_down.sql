-- 回退 136：去掉改名的两个函数和 display_name 一列的授权。已经改过的名称保留。可重复执行。
-- 先退回不再调用它们的后台代码；“换一台新盒子”的迁移还在时，先回退那一个。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS admin_rpc.rename_gateway(uuid, uuid, bigint, text, jsonb);
DROP FUNCTION IF EXISTS iot.set_gateway_display_name(uuid, text);
REVOKE UPDATE (display_name) ON iot.gateways FROM huahai_admin_rpc_owner;
COMMIT;
