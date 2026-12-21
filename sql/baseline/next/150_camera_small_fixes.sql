-- 150：果园摄像头小改（计划 docs/plans/ORCHARD_CAMERA_SMALL_FIXES_PLAN_20261221.md Task 1）。
--
--   farm.camera_schedules     约束 camera_schedules_capture_hours_check 从“每天 1–12 轮”放宽到 1–24 轮，
--                             钟点仍只能是 0–23（数组里有空值时 <@ 为假，同样拒绝）。不改已有的行。
--   farm.device_box_records   盒子页读数函数照 135 原样重建，只多一个顶层键 wifi_ssid_hex：这台盒子最新一条
--                             iot.sensor_control_hello_events 的 capabilities->>'wifi_ssid_hex'（盒子 2.4.0-ed2 起上报，
--                             WiFi 名称 UTF-8 字节的小写 hex），符合 ^([0-9a-f]{2}){1,32}$ 原样给，否则（没升级的盒子
--                             没有这个键、或内容不对）给 null；只看最新一条，不往回找旧的。WiFi 密码盒子不报，平台不存。
--                             属主、限定、授权与 135 相同：属主 huahai_farm_iot_read_owner、SECURITY DEFINER、
--                             search_path pg_catalog、只给 huahai_farm_runtime；不是本公司的盒子返回空。
--   iot.sensor_control_hello_events
--                             huahai_farm_iot_read_owner 读 gateway_id、received_at、capabilities 三列。149 已给过这三列
--                             和只读策略 farm_ptz_capability_read，这里照写一遍授权（重复执行无副作用），策略和
--                             按盒子查最新一条用的索引 sensor_control_hello_events_gateway_received_idx 都沿用 149 的。
--
-- 依赖 120（拍照计划表）、135（盒子页读数函数）、149（hello 表的策略和索引），缺哪个会拒绝并写明。
-- 不改 farm.history_projection_contract 登记的对象，执行前后 farm._history_contract_ok() / _hash() 不变。可重复执行。
-- 回退：sql/baseline/next/rollback/150_camera_small_fixes_down.sql（有哪台盒子的拍照计划超过 12 轮时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m150_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 前置检查
DO $$
BEGIN
  IF to_regclass('farm.camera_schedules') IS NULL THEN
    RAISE EXCEPTION '150 被拒绝：120 尚未执行（farm.camera_schedules 不存在）' USING ERRCODE = '55000';
  END IF;
  IF to_regprocedure('farm.device_box_records(uuid)') IS NULL THEN
    RAISE EXCEPTION '150 被拒绝：135 尚未执行（farm.device_box_records 不存在）' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('iot.sensor_control_hello_events_gateway_received_idx') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_policy
                    WHERE polrelid = 'iot.sensor_control_hello_events'::regclass
                      AND polname = 'farm_ptz_capability_read') THEN
    RAISE EXCEPTION '150 被拒绝：149 尚未执行（hello 表缺按盒子查的索引或 farm_ptz_capability_read 策略）'
      USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 拍照计划：每天最多 24 轮 ──────────────────────────────────────────────────────────
ALTER TABLE farm.camera_schedules DROP CONSTRAINT IF EXISTS camera_schedules_capture_hours_check;
ALTER TABLE farm.camera_schedules ADD CONSTRAINT camera_schedules_capture_hours_check CHECK (
  cardinality(capture_hours) BETWEEN 1 AND 24
  AND capture_hours <@ '{0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23}'::smallint[]);

-- ── 盒子页读数：多给 WiFi 名称 ───────────────────────────────────────────────────────
GRANT SELECT (gateway_id, received_at, capabilities)
  ON iot.sensor_control_hello_events TO huahai_farm_iot_read_owner;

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
         ORDER BY c.channel_id, c.version DESC) k), '[]'::jsonb),
    -- 150：最新一条 hello 里的 WiFi 名称（小写 hex），不合格当没有
    'wifi_ssid_hex', (
      SELECT CASE WHEN h.capabilities->>'wifi_ssid_hex' ~ '^([0-9a-f]{2}){1,32}$'
                  THEN h.capabilities->>'wifi_ssid_hex' END
        FROM iot.sensor_control_hello_events h
       WHERE h.gateway_id = g.gateway_id
       ORDER BY h.received_at DESC LIMIT 1))
  FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
  WHERE g.gateway_id = target
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
$$;
ALTER FUNCTION farm.device_box_records(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_box_records(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_box_records(uuid) TO huahai_farm_runtime;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m150_contract) THEN
    RAISE EXCEPTION '150 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
