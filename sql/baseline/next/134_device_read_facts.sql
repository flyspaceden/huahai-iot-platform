-- 134：设备页、盒子页、基地页一次取齐设备资料用的两个只读函数。
-- farm.device_box_facts(uuid[])：本公司每台盒子一行——版本、机身编号、最近联系时间（last_hello_at）、
--   最近一次接入会话（阶段、上次做到哪步、是不是本人在装、装的人、起止时间、错误码）、是否装成过、
--   目标设置版本是什么时候存的。
-- farm.device_probe_readings(uuid[])：盒子上每只探头每个通道最近一条读数。去重带实物探头编号：
--   同一通道换过探头时两只各留一条；每组最大时间与 009 的 farm.device_probe_last_data 相同。
-- 属主、限定、授权与 009 / 132 同模式；132、009 的函数不动，旧代码照用。
-- iot.gateway_onboardings 只补 132 没授的 5 列（行策略 132 已建）；iot.gateway_onboarding_events
-- 强制行级安全、属主原来读不到，授 4 列并加一条只读策略（有授权没策略会静默返回空）。
-- 不改已有数据和别的函数，可重复执行。
-- 回退：sql/baseline/next/rollback/134_device_read_facts_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

GRANT SELECT (id, actor_id, expires_at, ready_at, error_code)
  ON iot.gateway_onboardings TO huahai_farm_iot_read_owner;
GRANT SELECT (event_id, session_id, previous_phase, phase)
  ON iot.gateway_onboarding_events TO huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS farm_device_facts_read ON iot.gateway_onboarding_events;
CREATE POLICY farm_device_facts_read ON iot.gateway_onboarding_events
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);

CREATE OR REPLACE FUNCTION farm.device_box_facts(selected uuid[])
RETURNS TABLE(gateway_id uuid, gateway_version bigint, serial_no text, last_hello_at timestamptz,
  session_id uuid, session_phase text, session_step text, session_mine boolean, session_actor_name text,
  session_created_at timestamptz, session_expires_at timestamptz, session_error text,
  ever_ready boolean, desired_created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT g.gateway_id, g.version, g.serial_no, c.last_hello_at,
         o.id, o.phase,
         -- 取消、过期的会话：触发器在阶段变化时记了变之前的阶段，就是上次做到的那步；查不到为空
         CASE WHEN o.phase IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED') THEN
           (SELECT e.previous_phase FROM iot.gateway_onboarding_events e
             WHERE e.session_id = o.id
               AND e.phase IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED')
               AND e.previous_phase NOT IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED')
             ORDER BY e.event_id DESC LIMIT 1)
         ELSE o.phase END,
         o.id IS NOT NULL AND EXISTS (
           SELECT 1 FROM farm.business_users b
            WHERE b.user_id = farm.actor() AND b.linked_admin_user_id = o.actor_id),
         (SELECT a.display_name FROM iam.admin_users a WHERE a.user_id = o.actor_id),
         o.created_at, o.expires_at, o.error_code,
         EXISTS (SELECT 1 FROM iot.gateway_onboardings r
                  WHERE r.gateway_id = g.gateway_id AND r.ready_at IS NOT NULL),
         v.created_at
  FROM iot.gateways g
  JOIN iot.stations s ON s.station_id = g.station_id
  LEFT JOIN iot.sensor_control_state c ON c.gateway_id = g.gateway_id
  LEFT JOIN LATERAL (
    SELECT x.id, x.phase, x.actor_id, x.created_at, x.expires_at, x.error_code
      FROM iot.gateway_onboardings x
     WHERE x.gateway_id = g.gateway_id ORDER BY x.created_at DESC LIMIT 1) o ON true
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id = g.gateway_id
  LEFT JOIN iot.sensor_configuration_versions v
         ON v.gateway_id = g.gateway_id AND v.revision = cs.desired_revision
  WHERE g.gateway_id = ANY(selected)
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
$$;
ALTER FUNCTION farm.device_box_facts(uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_box_facts(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_box_facts(uuid[]) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.device_probe_readings(selected uuid[])
RETURNS TABLE(gateway_id uuid, technical_asset_id text, physical_asset_id text, channel_id text,
  metric_code integer, unit text, value_text text, quality text, calibration_state text,
  source_type text, config_revision bigint, observed_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT DISTINCT ON (l.gateway_id, l.frozen->>'asset_id',
                      l.frozen#>>'{collection_provenance,physical_asset_id}', l.channel_id)
         l.gateway_id, l.frozen->>'asset_id',
         l.frozen#>>'{collection_provenance,physical_asset_id}', l.channel_id,
         (l.frozen->>'metric_code')::integer, l.frozen->>'unit', l.frozen->>'value',
         l.frozen->>'quality', l.frozen->>'calibration_state', l.frozen->>'source_type',
         l.config_revision, to_timestamp(l.observed_at_ms / 1000.0)
  FROM iot.channel_public_latest l
  JOIN iot.gateways g ON g.gateway_id = l.gateway_id
  JOIN iot.stations s ON s.station_id = g.station_id
  WHERE l.gateway_id = ANY(selected)
    AND l.station_id = g.station_id  -- 只要盒子当前基地的读数：转基地 / 转公司前的不返回
    AND l.frozen->>'asset_id' IS NOT NULL
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
  ORDER BY l.gateway_id, l.frozen->>'asset_id',
           l.frozen#>>'{collection_provenance,physical_asset_id}', l.channel_id,
           l.observed_at_ms DESC, l.config_revision DESC
$$;
ALTER FUNCTION farm.device_probe_readings(uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_probe_readings(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_probe_readings(uuid[]) TO huahai_farm_runtime;

COMMIT;
