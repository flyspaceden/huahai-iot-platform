-- 回退 134：删掉两个只读函数，收回为它们加的策略和列授权（不动任何数据；132 授过的列不收）。
-- 先把 API 切回不依赖 134 的 release（新代码启动核对要求这两个函数）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS farm.device_box_facts(uuid[]);
DROP FUNCTION IF EXISTS farm.device_probe_readings(uuid[]);
DROP POLICY IF EXISTS farm_device_facts_read ON iot.gateway_onboarding_events;
REVOKE SELECT (event_id, session_id, previous_phase, phase)
  ON iot.gateway_onboarding_events FROM huahai_farm_iot_read_owner;
REVOKE SELECT (id, actor_id, expires_at, ready_at, error_code)
  ON iot.gateway_onboardings FROM huahai_farm_iot_read_owner;

COMMIT;
