-- 回退 150：拍照计划约束改回每天 1–12 轮；盒子页读数函数换回 135 的版本（去掉 wifi_ssid_hex）。
-- hello 表的三列读授权、策略和索引是 149 的，这里不收。不改任何数据。
-- 已有拍照计划超过 12 轮时拒绝（报 CAMERA_SCHEDULE_TOO_MANY_HOURS，什么都不改）：先在后台把那几台盒子的
-- 计划改到 12 轮以内再回退。回退前先把后台、后端切回不依赖 150 的版本。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m150_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $guard$
DECLARE too_many bigint;
BEGIN
  IF NOT (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION '150 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（拍照计划表强制行级安全，看不全会误判）';
  END IF;
  -- 锁住后再数，数完到改约束之间不会有人存进 13 轮以上的计划
  LOCK TABLE farm.camera_schedules IN ACCESS EXCLUSIVE MODE;
  SELECT count(*) INTO too_many FROM farm.camera_schedules WHERE cardinality(capture_hours) > 12;
  IF too_many > 0 THEN
    RAISE EXCEPTION 'CAMERA_SCHEDULE_TOO_MANY_HOURS' USING ERRCODE = '55000',
      DETAIL = format('有 %s 台盒子的拍照计划超过 12 轮，先在后台改到 12 轮以内再回退。', too_many);
  END IF;
END $guard$;

ALTER TABLE farm.camera_schedules DROP CONSTRAINT IF EXISTS camera_schedules_capture_hours_check;
ALTER TABLE farm.camera_schedules ADD CONSTRAINT camera_schedules_capture_hours_check CHECK (
  cardinality(capture_hours) BETWEEN 1 AND 12
  AND capture_hours <@ '{0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23}'::smallint[]);

-- 以下照 135 原样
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

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m150_contract) THEN
    RAISE EXCEPTION '150 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
