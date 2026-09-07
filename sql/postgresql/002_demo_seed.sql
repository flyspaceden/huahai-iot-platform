\set ON_ERROR_STOP on

-- Explicit demo-only metadata matching the supplied PC generator.  Replace it
-- with registered production organizations/devices before real device ingress.
SET search_path = iot, public;

INSERT INTO organizations (organization_id, name, status)
VALUES ('00000000-0000-0000-0000-000000000001', '华海农业物联网', 'ACTIVE')
ON CONFLICT (organization_id) DO NOTHING;

-- Coordinates below are demo city-center points for the five locations named
-- by 展示数据说明; they are not surveyed farm coordinates. Only the current
-- aquaculture code path is ACTIVE and bound to a gateway in this seed.
INSERT INTO stations (
  station_id, organization_id, station_code, name, station_type,
  province, city, latitude, longitude, status
) VALUES
(
  '00000000-0000-0000-0000-000000000010',
  '00000000-0000-0000-0000-000000000001',
  'aquaculture_station_01', '武汉水产养殖基地', 'AQUACULTURE',
  '湖北省', '武汉市', 30.5928, 114.3055, 'ACTIVE'
),
(
  '00000000-0000-0000-0000-000000000011',
  '00000000-0000-0000-0000-000000000001',
  'crop_station_01', '长沙农作物种植基地', 'CROP',
  '湖南省', '长沙市', 28.2282, 112.9388, 'INACTIVE'
),
(
  '00000000-0000-0000-0000-000000000012',
  '00000000-0000-0000-0000-000000000001',
  'poultry_station_01', '喀什禽类养殖基地', 'POULTRY',
  '新疆维吾尔自治区', '喀什市', 39.4704, 75.9898, 'INACTIVE'
),
(
  '00000000-0000-0000-0000-000000000013',
  '00000000-0000-0000-0000-000000000001',
  'livestock_station_01', '长沙畜类养殖基地', 'LIVESTOCK',
  '湖南省', '长沙市', 28.2282, 112.9388, 'INACTIVE'
),
(
  '00000000-0000-0000-0000-000000000014',
  '00000000-0000-0000-0000-000000000001',
  'mixed_station_01', '番禺综合种养基地', 'MIXED',
  '广东省', '广州市番禺区', 22.9377, 113.3841, 'INACTIVE'
)
ON CONFLICT (station_code) DO NOTHING;

INSERT INTO gateways (
  gateway_id, station_id, gateway_code, node_id, serial_no, auth_status
) VALUES (
  '00000000-0000-0000-0000-000000000100',
  '00000000-0000-0000-0000-000000000010',
  'haas506-ed1-demo-01', 'aquaculture_station_01', 'DEMO-NOT-A-REAL-SERIAL',
  'ACTIVE'
)
ON CONFLICT (gateway_code) DO NOTHING;

INSERT INTO sensors (
  gateway_id, sensor_code, metric_code, install_position,
  calibration_version, calibration_due_at, status
)
SELECT
  '00000000-0000-0000-0000-000000000100',
  'demo-sensor-' || code::text,
  code,
  '演示数据源；非真实传感器',
  'demo-cal-v1',
  TIMESTAMPTZ '2099-12-31 23:59:59+00',
  'ACTIVE'
FROM metric_definitions
WHERE metadata @> '{"storage":["tdengine"]}'::jsonb
  AND 'AQUACULTURE' = ANY(allowed_station_types)
ON CONFLICT (sensor_code) DO NOTHING;

INSERT INTO production_batches (
  batch_id, station_id, batch_code, species, growth_stage, start_date,
  initial_quantity, current_quantity, status
) VALUES (
  '00000000-0000-0000-0000-000000001000',
  '00000000-0000-0000-0000-000000000010',
  'batch-demo-01', 'grass-carp', 'adult', DATE '2026-08-01',
  2000, 2000, 'ACTIVE'
)
ON CONFLICT (batch_code) DO NOTHING;
