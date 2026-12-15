-- 回退 132：删掉盒子接入阶段 / 最近联系时间的只读函数，收回为它加的两条策略和列授权（不动任何数据）。
-- 先把 API 切回不依赖 132 的 release（新代码启动核对要求 farm.device_gateway_link）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS farm.device_gateway_link(uuid[]);
DROP POLICY IF EXISTS farm_device_link_read ON iot.gateway_onboardings;
DROP POLICY IF EXISTS farm_device_link_read ON iot.sensor_control_state;
REVOKE SELECT (gateway_id, phase, created_at) ON iot.gateway_onboardings FROM huahai_farm_iot_read_owner;
REVOKE SELECT (gateway_id, last_hello_at) ON iot.sensor_control_state FROM huahai_farm_iot_read_owner;

COMMIT;
