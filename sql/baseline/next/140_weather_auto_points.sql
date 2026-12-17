-- 140：加了气象探头，自动算作基地气象（设计稿 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 8.3）。
--   farm.alert_weather_auto_points    系统自己加的气象测点，每只探头一行：
--     PENDING 等第一条读数；ADDED 已加进基地气象来源；FULL 来源已满 30 个；DISMISSED 归人管，系统不再动；
--     ENDING 探头取下或换走了，等评价任务去掉；ENDED 已了结。added_at 不为空 = 这个测点是系统加进去的。
--   farm.weather_auto_point_pending() 存新设置时，比上一版多出来的气象探头记 PENDING。
--     “是不是气象”只看平台型号名单的“用在哪”（139）；不在名单里的型号、以前就装着的探头都不记。
-- 真正改气象来源由预警评价任务做（weather_points.py）。只加触发器，不动 iot.sensor_configuration_versions 的授权，
--   新对象也不登记进历史投影合同。不改已有数据，可重复执行。先执行 139，再执行本迁移，最后上新代码。
-- 回退：sql/baseline/next/rollback/140_weather_auto_points_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE TEMP TABLE _m140_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;
DO $$ BEGIN
  IF to_regclass('iot.sensor_template_platform') IS NULL THEN
    RAISE EXCEPTION '140 被拒绝：139 尚未执行，先执行 139' USING ERRCODE = '55000'; END IF;
END $$;

CREATE TABLE IF NOT EXISTS farm.alert_weather_auto_points (
  organization_id uuid NOT NULL,
  station_id uuid NOT NULL,
  point_id uuid NOT NULL,
  gateway_id uuid NOT NULL REFERENCES iot.gateways (gateway_id),
  asset_id text NOT NULL,
  state text NOT NULL DEFAULT 'PENDING'
    CHECK (state IN ('PENDING', 'ADDED', 'FULL', 'DISMISSED', 'ENDING', 'ENDED')),
  reason text CHECK (reason IN ('SOURCE_FULL', 'ALREADY_SELECTED', 'REMOVED_BY_PERSON', 'PROBE_GONE')),
  added_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (gateway_id, asset_id, point_id),
  FOREIGN KEY (organization_id, station_id) REFERENCES iot.stations (organization_id, station_id)
);
CREATE INDEX IF NOT EXISTS alert_weather_auto_points_open ON farm.alert_weather_auto_points
  (organization_id, station_id) WHERE state IN ('PENDING', 'ADDED', 'FULL', 'ENDING');
ALTER TABLE farm.alert_weather_auto_points OWNER TO huahai_owner;
ALTER TABLE farm.alert_weather_auto_points ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE farm.alert_weather_auto_points FROM PUBLIC;
GRANT SELECT ON TABLE farm.alert_weather_auto_points TO huahai_farm_runtime;
GRANT UPDATE (state, reason, added_at, updated_at) ON TABLE farm.alert_weather_auto_points TO huahai_farm_runtime;
GRANT SELECT, INSERT, UPDATE ON TABLE farm.alert_weather_auto_points TO huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS company_boundary ON farm.alert_weather_auto_points;
CREATE POLICY company_boundary ON farm.alert_weather_auto_points TO huahai_farm_runtime
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
DROP POLICY IF EXISTS weather_auto_point_writer ON farm.alert_weather_auto_points;
CREATE POLICY weather_auto_point_writer ON farm.alert_weather_auto_points TO huahai_farm_iot_read_owner
  USING (true) WITH CHECK (true);

CREATE OR REPLACE FUNCTION farm.weather_auto_point_pending() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE previous jsonb; probe record; place uuid;
BEGIN
  SELECT v.canonical_payload::jsonb -> 'devices' INTO previous FROM iot.sensor_configuration_versions v
    WHERE v.gateway_id = NEW.gateway_id AND v.revision < NEW.revision ORDER BY v.revision DESC LIMIT 1;
  FOR probe IN
    SELECT d.value ->> 'asset_id' AS asset_id, m.point_id
    FROM jsonb_array_elements(NEW.canonical_payload::jsonb -> 'devices') d
    JOIN iot.sensor_template_platform p ON p.use_kind = 'WEATHER'
      AND p.template_id = d.value #>> '{template,template_id}' AND p.version::text = d.value #>> '{template,version}'
    JOIN iot.measurement_points m ON m.point_id::text = d.value ->> 'point_id'
    WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(previous, '[]')) o
      WHERE o.value ->> 'asset_id' = d.value ->> 'asset_id')
  LOOP
    -- 换过塘的盒子，读数归现在那口塘的基地，不一定是登记盒子时的基地
    place := coalesce((farm.collection_pond_assignment(NEW.gateway_id, clock_timestamp()) ->> 'station_id')::uuid,
      NEW.station_id);
    INSERT INTO farm.alert_weather_auto_points AS a (organization_id, station_id, point_id, gateway_id, asset_id)
    SELECT s.organization_id, s.station_id, probe.point_id, NEW.gateway_id, probe.asset_id
    FROM iot.stations s WHERE s.station_id = place
    -- 同一只取下后又装回来：重新算；人去掉过的（DISMISSED）不再加回
    ON CONFLICT (gateway_id, asset_id, point_id) DO UPDATE SET station_id = excluded.station_id, reason = NULL,
      state = CASE WHEN a.state = 'ENDING' AND a.added_at IS NOT NULL THEN 'ADDED' ELSE 'PENDING' END,
      added_at = CASE WHEN a.state = 'ENDING' THEN a.added_at END, updated_at = now()
      WHERE a.state IN ('ENDING', 'ENDED');
  END LOOP;
  RETURN NULL;
END $$;
ALTER FUNCTION farm.weather_auto_point_pending() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.weather_auto_point_pending() FROM PUBLIC;
-- 同一时机的触发器按名字排序：要排在 collection_saved_configuration_lineage 之后，那时盒子归哪口塘才写好
CREATE OR REPLACE TRIGGER weather_auto_point_pending AFTER INSERT ON iot.sensor_configuration_versions
  FOR EACH ROW EXECUTE FUNCTION farm.weather_auto_point_pending();

DO $$ BEGIN
  IF (SELECT ok_before FROM _m140_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '140 被拒绝：历史投影合同被本迁移改坏'; END IF;
END $$;
COMMIT;
