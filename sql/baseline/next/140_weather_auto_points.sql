-- 140：加了气象探头，自动算作基地气象（设计稿 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 8.3）。
--   farm.alert_weather_auto_points    气象探头和它的测点在来源里的进出，一个基地里一只探头一行：
--     PENDING 等第一条读数；ADDED 已在基地气象来源里；FULL 来源已满 30 个；DISMISSED 人去掉了，不再加回；
--     ENDING 探头不在了，等评价任务去掉它的测点；ENDED 已了结。
--   farm.weather_auto_point_pending() 存新设置时，比上一版多出来的气象探头记 PENDING；少了的探头，测点在来源里
--     （不管人选的还是自动加的）或还没加上的，记 ENDING。“是不是气象”只看平台型号名单的“用在哪”（139）；
--     不在名单里的型号、以前就装着的探头都不自动加。
--   farm.weather_point_stations(uuid,uuid)  哪些基地的气象来源里有这个测点（上面的触发器用）
--   farm.weather_point_in_use(...)    除了这只探头，还有没有别的在用设置在写这个测点（评价任务用）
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
  reason text CHECK (reason IN ('SOURCE_FULL', 'REMOVED_BY_PERSON', 'PROBE_GONE')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (gateway_id, asset_id, point_id, station_id),
  FOREIGN KEY (organization_id, station_id) REFERENCES iot.stations (organization_id, station_id)
);
CREATE INDEX IF NOT EXISTS alert_weather_auto_points_open ON farm.alert_weather_auto_points
  (organization_id, station_id) WHERE state IN ('PENDING', 'ADDED', 'FULL', 'ENDING');
ALTER TABLE farm.alert_weather_auto_points OWNER TO huahai_owner;
ALTER TABLE farm.alert_weather_auto_points ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE farm.alert_weather_auto_points FROM PUBLIC;
GRANT SELECT ON TABLE farm.alert_weather_auto_points TO huahai_farm_runtime;
GRANT INSERT, UPDATE (state, reason, updated_at) ON TABLE farm.alert_weather_auto_points TO huahai_farm_runtime;
GRANT SELECT, INSERT, UPDATE ON TABLE farm.alert_weather_auto_points TO huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS company_boundary ON farm.alert_weather_auto_points;
CREATE POLICY company_boundary ON farm.alert_weather_auto_points TO huahai_farm_runtime
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
DROP POLICY IF EXISTS weather_auto_point_writer ON farm.alert_weather_auto_points;
CREATE POLICY weather_auto_point_writer ON farm.alert_weather_auto_points TO huahai_farm_iot_read_owner
  USING (true) WITH CHECK (true);

-- 后台存设置时没有公司上下文，来源表的行策略看不到行，所以这个函数的属主是表属主
CREATE OR REPLACE FUNCTION farm.weather_point_stations(p_organization uuid, p_point uuid) RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT s.station_id FROM farm.alert_weather_sources s
  WHERE s.organization_id = p_organization AND p_point = ANY (s.observed_point_ids)
$$;
ALTER FUNCTION farm.weather_point_stations(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.weather_point_stations(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.weather_point_stations(uuid, uuid) TO huahai_farm_iot_read_owner;

-- 换盒时新盒子先存、旧盒子后存，测点可能已经由另一台盒子在写
CREATE OR REPLACE FUNCTION farm.weather_point_in_use(p_point uuid, p_gateway uuid, p_asset text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS (SELECT 1 FROM iot.stations s
    JOIN iot.gateways g ON g.station_id = s.station_id AND g.auth_status NOT IN ('QUARANTINED', 'REVOKED')
    JOIN iot.sensor_configuration_state c ON c.gateway_id = g.gateway_id
    JOIN iot.sensor_configuration_versions v ON v.gateway_id = g.gateway_id AND v.revision = c.desired_revision
    CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb -> 'devices') d
    WHERE s.organization_id = farm.company() AND d.value ->> 'point_id' = p_point::text
      AND (g.gateway_id, d.value ->> 'asset_id') IS DISTINCT FROM (p_gateway, p_asset))
$$;
ALTER FUNCTION farm.weather_point_in_use(uuid, uuid, text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.weather_point_in_use(uuid, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.weather_point_in_use(uuid, uuid, text) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.weather_auto_point_pending() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE devices jsonb := coalesce(NEW.canonical_payload::jsonb -> 'devices', '[]'); previous jsonb;
  probe record; place uuid;
BEGIN
  SELECT v.canonical_payload::jsonb -> 'devices' INTO previous FROM iot.sensor_configuration_versions v
    WHERE v.gateway_id = NEW.gateway_id AND v.revision < NEW.revision ORDER BY v.revision DESC LIMIT 1;
  previous := coalesce(previous, '[]');

  -- 少了的探头
  FOR probe IN
    SELECT d.value ->> 'asset_id' AS asset_id, m.point_id, s.organization_id
    FROM jsonb_array_elements(previous) d
    JOIN iot.measurement_points m ON m.point_id::text = d.value ->> 'point_id'
    JOIN iot.stations s ON s.station_id = NEW.station_id
    WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(devices) n
      WHERE n.value ->> 'asset_id' = d.value ->> 'asset_id')
  LOOP
    UPDATE farm.alert_weather_auto_points SET state = 'ENDING', reason = 'PROBE_GONE', updated_at = now()
      WHERE gateway_id = NEW.gateway_id AND asset_id = probe.asset_id AND state IN ('PENDING', 'ADDED', 'FULL');
    INSERT INTO farm.alert_weather_auto_points
      (organization_id, station_id, point_id, gateway_id, asset_id, state, reason)
    SELECT probe.organization_id, t.station_id, probe.point_id, NEW.gateway_id, probe.asset_id, 'ENDING', 'PROBE_GONE'
    FROM farm.weather_point_stations(probe.organization_id, probe.point_id) t(station_id)
    ON CONFLICT (gateway_id, asset_id, point_id, station_id) DO UPDATE
      SET state = 'ENDING', reason = 'PROBE_GONE', updated_at = now();
  END LOOP;

  -- 刚删掉、还没处理就又装回来的：测点不用去掉。没有新探头时不碰登记表，免得和评价任务撞上
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(devices) n WHERE NOT EXISTS
      (SELECT 1 FROM jsonb_array_elements(previous) o WHERE o.value ->> 'asset_id' = n.value ->> 'asset_id')) THEN
    UPDATE farm.alert_weather_auto_points a SET state = 'ENDED', reason = NULL, updated_at = now()
      WHERE a.gateway_id = NEW.gateway_id AND a.state = 'ENDING'
        AND EXISTS (SELECT 1 FROM jsonb_array_elements(devices) n WHERE n.value ->> 'asset_id' = a.asset_id)
        AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(previous) o WHERE o.value ->> 'asset_id' = a.asset_id);
  END IF;

  -- 多出来的气象探头
  FOR probe IN
    SELECT d.value ->> 'asset_id' AS asset_id, m.point_id
    FROM jsonb_array_elements(devices) d
    JOIN iot.sensor_template_platform p ON p.use_kind = 'WEATHER'
      AND p.template_id = d.value #>> '{template,template_id}' AND p.version::text = d.value #>> '{template,version}'
      AND p.canonical_template = d.value -> 'template'
    JOIN iot.measurement_points m ON m.point_id::text = d.value ->> 'point_id'
    WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(previous) o
      WHERE o.value ->> 'asset_id' = d.value ->> 'asset_id')
  LOOP
    -- 换过塘的盒子，读数归现在那口塘的基地，不一定是登记盒子时的基地
    place := coalesce((farm.collection_pond_assignment(NEW.gateway_id, clock_timestamp()) ->> 'station_id')::uuid,
      NEW.station_id);
    INSERT INTO farm.alert_weather_auto_points AS a (organization_id, station_id, point_id, gateway_id, asset_id)
    SELECT s.organization_id, s.station_id, probe.point_id, NEW.gateway_id, probe.asset_id
    FROM iot.stations s WHERE s.station_id = place
    -- 同一只取下后又装回来：重新算；人去掉过的（DISMISSED）不再加回
    ON CONFLICT (gateway_id, asset_id, point_id, station_id) DO UPDATE
      SET state = 'PENDING', reason = NULL, updated_at = now() WHERE a.state = 'ENDED';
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
