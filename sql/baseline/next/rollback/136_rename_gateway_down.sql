-- 回退 136：去掉改名的两个函数和 display_name 一列的授权。已经改过的名称保留。可重复执行。
-- 先退回不再调用它们的后台代码；“换一台新盒子”的迁移还在时，先回退那一个。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 后面的迁移还要用改名函数：它们还在就先退它们，不然它们的功能会跟着坏
DO $later$
DECLARE still text;
BEGIN
  SELECT string_agg(number, '、' ORDER BY number DESC) INTO still FROM (VALUES
    ('144', to_regprocedure('farm.device_replacement_rename(uuid)') IS NOT NULL)) AS later(number, there) WHERE there;
  IF still IS NOT NULL THEN
    RAISE EXCEPTION '136 回退被拒绝：% 还在，按编号从大到小先退', still USING ERRCODE = '55000'; END IF;
END $later$;
DROP FUNCTION IF EXISTS admin_rpc.rename_gateway(uuid, uuid, bigint, text, jsonb);
DROP FUNCTION IF EXISTS iot.set_gateway_display_name(uuid, text);
REVOKE UPDATE (display_name) ON iot.gateways FROM huahai_admin_rpc_owner;
COMMIT;
