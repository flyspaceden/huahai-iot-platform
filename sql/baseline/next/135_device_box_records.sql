-- 135：盒子页要的另一半资料，一个只读函数 farm.device_box_records(uuid) 一次给齐本公司一台盒子的：
--   gateway_code、型号、程序（现在哪版、要升到哪版、最近 20 次升级）、设置版本记录（最近 20 版）、
--   每个通道最近一次校准。不是本公司的盒子返回空。
-- 校准的附件、备注、操作凭据哈希不给，也不授权。
-- 属主、限定、授权与 134 同模式。程序四张表和校准表强制行级安全、属主原来读不到：补列授权，
-- 同时补只读策略 farm_device_box_read（有授权没策略会静默返回空）；型号表没开行级安全，只补授权。
-- iot.sensor_configuration_versions 属主本来就能读，这里不动它的授权。
-- 不改已有数据和别的函数，可重复执行。
-- 回退：sql/baseline/next/rollback/135_device_box_records_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

GRANT SELECT (gateway_id, desired_release_id, active_release_id, status, updated_at)
  ON iot.sensor_app_gateway_state TO huahai_farm_iot_read_owner;
GRANT SELECT (deployment_id, gateway_id, release_id, rollback_of, status, created_at, updated_at)
  ON iot.sensor_app_deployments TO huahai_farm_iot_read_owner;
GRANT SELECT (release_id, version) ON iot.sensor_app_releases TO huahai_farm_iot_read_owner;
GRANT SELECT (gateway_id, hardware) ON iot.sensor_app_gateway_capabilities TO huahai_farm_iot_read_owner;
GRANT SELECT (hardware, display_name, network_mode)
  ON iot.gateway_hardware_models TO huahai_farm_iot_read_owner;
GRANT SELECT (organization_id, gateway_id, channel_id, version, outcome, performed_at, due_at, created_at)
  ON iot.channel_calibrations TO huahai_farm_iot_read_owner;

DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_gateway_state;
CREATE POLICY farm_device_box_read ON iot.sensor_app_gateway_state
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_deployments;
CREATE POLICY farm_device_box_read ON iot.sensor_app_deployments
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_releases;
CREATE POLICY farm_device_box_read ON iot.sensor_app_releases
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);
DROP POLICY IF EXISTS farm_device_box_read ON iot.sensor_app_gateway_capabilities;
CREATE POLICY farm_device_box_read ON iot.sensor_app_gateway_capabilities
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);
DROP POLICY IF EXISTS farm_device_box_read ON iot.channel_calibrations;
CREATE POLICY farm_device_box_read ON iot.channel_calibrations
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);

CREATE OR REPLACE FUNCTION farm.device_box_records(target uuid)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT jsonb_build_object(
    'gateway_code', g.gateway_code,
    'hardware', (
      SELECT jsonb_build_object('code', c.hardware, 'display_name', coalesce(m.display_name, c.hardware),
                                'network_mode', m.network_mode)
        FROM iot.sensor_app_gateway_capabilities c
        LEFT JOIN iot.gateway_hardware_models m ON m.hardware = c.hardware
       WHERE c.gateway_id = g.gateway_id),
    'app', (
      SELECT jsonb_build_object('active_version', a.version, 'status', t.status,
                                'desired_version', d.version, 'updated_at', t.updated_at)
        FROM iot.sensor_app_gateway_state t
        LEFT JOIN iot.sensor_app_releases a ON a.release_id = t.active_release_id
        LEFT JOIN iot.sensor_app_releases d ON d.release_id = t.desired_release_id
       WHERE t.gateway_id = g.gateway_id),
    'app_history', coalesce((
      SELECT jsonb_agg(to_jsonb(h) ORDER BY h.created_at DESC) FROM (
        SELECT r.version, d.status, d.rollback_of IS NOT NULL AS rollback, d.created_at, d.updated_at
          FROM iot.sensor_app_deployments d JOIN iot.sensor_app_releases r ON r.release_id = d.release_id
         WHERE d.gateway_id = g.gateway_id ORDER BY d.created_at DESC LIMIT 20) h), '[]'::jsonb),
    'config_history', coalesce((
      SELECT jsonb_agg(to_jsonb(h) ORDER BY h.revision DESC) FROM (
        SELECT v.revision, v.created_at FROM iot.sensor_configuration_versions v
         WHERE v.gateway_id = g.gateway_id ORDER BY v.revision DESC LIMIT 20) h), '[]'::jsonb),
    'calibrations', coalesce((
      SELECT jsonb_agg(to_jsonb(k) ORDER BY k.channel_id) FROM (
        SELECT DISTINCT ON (c.channel_id) c.channel_id, c.performed_at, c.due_at, c.outcome, c.created_at
          FROM iot.channel_calibrations c
         WHERE c.gateway_id = g.gateway_id
           AND c.organization_id = s.organization_id  -- 转公司前的不给
         ORDER BY c.channel_id, c.version DESC) k), '[]'::jsonb))
  FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
  WHERE g.gateway_id = target
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
$$;
ALTER FUNCTION farm.device_box_records(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_box_records(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_box_records(uuid) TO huahai_farm_runtime;

COMMIT;
