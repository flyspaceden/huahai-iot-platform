-- 回退 135：删掉只读函数，收回为它加的策略和列授权（不动任何数据）。
-- 先把 API 切回不依赖 135 的 release（新代码启动核对要求这个函数）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS farm.device_box_records(uuid);
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_gateway_state;
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_deployments;
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_releases;
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_gateway_capabilities;
DROP POLICY IF EXISTS farm_device_box_read ON iot.channel_calibrations;
REVOKE SELECT (gateway_id, desired_release_id, active_release_id, status, updated_at)
  ON iot.sensor_app_gateway_state FROM huahai_farm_iot_read_owner;
REVOKE SELECT (deployment_id, gateway_id, release_id, rollback_of, status, created_at, updated_at)
  ON iot.sensor_app_deployments FROM huahai_farm_iot_read_owner;
REVOKE SELECT (release_id, version) ON iot.sensor_app_releases FROM huahai_farm_iot_read_owner;
REVOKE SELECT (gateway_id, hardware) ON iot.sensor_app_gateway_capabilities FROM huahai_farm_iot_read_owner;
REVOKE SELECT (hardware, display_name, network_mode)
  ON iot.gateway_hardware_models FROM huahai_farm_iot_read_owner;
REVOKE SELECT (organization_id, gateway_id, channel_id, version, outcome, performed_at, due_at, created_at)
  ON iot.channel_calibrations FROM huahai_farm_iot_read_owner;

COMMIT;
