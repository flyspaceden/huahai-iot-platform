-- 132：设备中心分清“还没装好”和“已上线，待加探头”的盒子。
-- farm.device_gateway_link(uuid[])：只读本公司盒子的两项——最近一次接入会话的阶段（iot.gateway_onboardings，
-- 按 created_at 最新；没有会话为空）、平台最近一次收到它联系的时间（iot.sensor_control_state.last_hello_at，
-- 每台一行；从没联系过为空）。与 009 的 farm.device_probe_last_data 同属主、同模式。
-- 这两张表都强制行级安全，属主 huahai_farm_iot_read_owner 原来读不到：只授上面用到的 5 列的 SELECT，
-- 各加一条只给它、只能读的策略（有授权没策略会静默返回空）。会话里的密钥摘要、硬件摘要等列仍读不到。
-- 不改已有数据和别的函数，可重复执行。
-- 回退：sql/baseline/next/rollback/132_device_gateway_link_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

GRANT SELECT (gateway_id, phase, created_at) ON iot.gateway_onboardings TO huahai_farm_iot_read_owner;
GRANT SELECT (gateway_id, last_hello_at) ON iot.sensor_control_state TO huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS farm_device_link_read ON iot.gateway_onboardings;
CREATE POLICY farm_device_link_read ON iot.gateway_onboardings
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);
DROP POLICY IF EXISTS farm_device_link_read ON iot.sensor_control_state;
CREATE POLICY farm_device_link_read ON iot.sensor_control_state
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);

CREATE OR REPLACE FUNCTION farm.device_gateway_link(selected uuid[])
RETURNS TABLE(gateway_id uuid, onboarding_phase text, last_contact_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT g.gateway_id,
         (SELECT o.phase FROM iot.gateway_onboardings o
           WHERE o.gateway_id = g.gateway_id ORDER BY o.created_at DESC LIMIT 1),
         c.last_hello_at
  FROM iot.gateways g
  JOIN iot.stations s ON s.station_id = g.station_id
  LEFT JOIN iot.sensor_control_state c ON c.gateway_id = g.gateway_id
  WHERE g.gateway_id = ANY(selected)
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
$$;
ALTER FUNCTION farm.device_gateway_link(uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_gateway_link(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_gateway_link(uuid[]) TO huahai_farm_runtime;

COMMIT;
