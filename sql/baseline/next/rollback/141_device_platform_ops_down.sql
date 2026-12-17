-- 回退 141：删掉 8 个新函数，收回补的两张表的列读取和策略。不动任何数据，可重复执行。
-- 146 用到这里的 farm.gateway_credential_states 和 iot.mqtt_revoke_requested，要先回退 146。
-- 先把后台切回不调用它们的版本，再执行本文件。已经做过的操作（隔离、撤销、重新开始等）照样有效。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_action(uuid,text,uuid,text,bigint,interval,jsonb);
DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_versions();
DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_search(text,text,boolean,interval,uuid,integer);
DROP FUNCTION IF EXISTS admin_rpc.platform_gateway_items(uuid,text,text,boolean,interval,uuid,integer,uuid);
DROP FUNCTION IF EXISTS farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid);
DROP FUNCTION IF EXISTS farm.platform_person_name(uuid);
DROP FUNCTION IF EXISTS farm.gateway_credential_states();
DROP FUNCTION IF EXISTS iot.mqtt_revoke_requested(uuid);
DROP POLICY IF EXISTS farm_platform_ops_read ON iot.mqtt_identities;
REVOKE SELECT (gateway_id, status, approval_id, expires_at) ON iot.mqtt_identities FROM huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS farm_platform_ops_read ON iot.mqtt_admin_requests;
REVOKE SELECT (id, action) ON iot.mqtt_admin_requests FROM huahai_farm_iot_read_owner;

COMMIT;
