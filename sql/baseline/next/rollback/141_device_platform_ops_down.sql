-- 回退 141：删掉 6 个新函数。不动任何数据，可重复执行。
-- 先把后台切回不调用它们的版本，再执行本文件。已经做过的操作（隔离、撤销、重新开始等）照样有效。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_action(uuid,text,uuid,text,bigint,interval,interval,jsonb);
DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_versions();
DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_search(text,text,boolean,interval,interval,uuid,integer);
DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_items(uuid,text,text,boolean,interval,interval,uuid,integer,uuid);
DROP FUNCTION IF EXISTS farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid);
DROP FUNCTION IF EXISTS farm.platform_person_name(uuid);

COMMIT;
