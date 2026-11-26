\set ON_ERROR_STOP on

-- 华海农业物联网 PostgreSQL 16 schema.
-- The v2.1 protocol remains authoritative: unknown production metric codes must
-- not be auto-registered by an application.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA IF NOT EXISTS iot;
COMMENT ON SCHEMA iot IS 'Huahai IoT relational metadata, reliable ingest, decisions, feeding, and audit';
SET search_path = iot, public;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_ingest') THEN
    CREATE ROLE huahai_ingest NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_worker') THEN
    CREATE ROLE huahai_worker NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_api') THEN
    CREATE ROLE huahai_api NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_ai') THEN
    CREATE ROLE huahai_ai NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_inspection') THEN
    CREATE ROLE huahai_inspection NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_control') THEN
    CREATE ROLE huahai_control NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_backup') THEN
    CREATE ROLE huahai_backup NOLOGIN;
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS organizations (
  organization_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL CHECK (btrim(name) <> ''),
  credit_subject_ref TEXT,
  status TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'INACTIVE', 'SUSPENDED')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS stations (
  station_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id UUID NOT NULL REFERENCES organizations(organization_id),
  station_code VARCHAR(64) NOT NULL UNIQUE,
  name TEXT NOT NULL CHECK (btrim(name) <> ''),
  station_type VARCHAR(24) NOT NULL
    CHECK (station_type IN ('CROP', 'LIVESTOCK', 'POULTRY', 'AQUACULTURE', 'LAB', 'MIXED')),
  subtype TEXT,
  province TEXT,
  city TEXT,
  district TEXT,
  latitude NUMERIC(9, 6) CHECK (latitude BETWEEN -90 AND 90),
  longitude NUMERIC(9, 6) CHECK (longitude BETWEEN -180 AND 180),
  status TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'INACTIVE', 'MAINTENANCE')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gateways (
  gateway_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  station_id UUID NOT NULL REFERENCES stations(station_id),
  gateway_code VARCHAR(64) NOT NULL UNIQUE,
  node_id VARCHAR(128) NOT NULL UNIQUE,
  serial_no VARCHAR(128) UNIQUE,
  firmware_version VARCHAR(64),
  auth_status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (auth_status IN ('PENDING', 'ACTIVE', 'REVOKED', 'QUARANTINED')),
  last_seen_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS metric_definitions (
  code INTEGER PRIMARY KEY CHECK (code BETWEEN 10000 AND 99999),
  name TEXT NOT NULL,
  unit VARCHAR(24),
  value_type VARCHAR(16) NOT NULL
    CHECK (value_type IN ('NUMBER', 'INTEGER', 'STRING', 'BOOLEAN', 'JSON')),
  recommended_interval_seconds INTEGER CHECK (recommended_interval_seconds > 0),
  display_interval_seconds INTEGER CHECK (display_interval_seconds > 0),
  valid_min DOUBLE PRECISION,
  valid_max DOUBLE PRECISION,
  allowed_station_types TEXT[] NOT NULL DEFAULT '{}',
  registry_status TEXT NOT NULL DEFAULT 'PENDING_CONFIRMATION'
    CHECK (registry_status IN ('ACTIVE', 'PENDING_CONFIRMATION', 'TEST_ONLY', 'DEPRECATED')),
  protocol_version VARCHAR(16) NOT NULL DEFAULT 'v2.1',
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (valid_min IS NULL OR valid_max IS NULL OR valid_min <= valid_max)
);

-- Frozen v2.1/overall-design registry baseline. Unknown production codes are
-- rejected by the application and must not be auto-created in this table.
INSERT INTO metric_definitions (
  code, name, unit, value_type, recommended_interval_seconds,
  display_interval_seconds, registry_status, metadata
) VALUES
  (40105, '在线状态', 'bool', 'BOOLEAN', NULL, NULL, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"event"}'::jsonb),
  (41101, '空气温度', '℃', 'NUMBER', 300, 300, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41102, '相对湿度', '%', 'NUMBER', 300, 300, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41105, '光照强度', 'lux', 'NUMBER', 300, 300, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41107, '二氧化碳', 'ppm', 'NUMBER', 300, 300, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41108, '氨气', 'ppm', 'NUMBER', 600, 600, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41201, '水温', '℃', 'NUMBER', 600, 600, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41202, 'pH', '—', 'NUMBER', 900, 1800, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (41203, '浊度', 'NTU', 'NUMBER', 1800, 1800, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41204, '电导率', 'μS/cm', 'NUMBER', 1800, 3600, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (41206, '溶解氧', 'mg/L', 'NUMBER', 300, 300, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41207, '氨氮', 'mg/L', 'NUMBER', 900, 900, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41208, '亚硝酸盐', 'mg/L', 'NUMBER', 900, 900, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41209, '蓝绿藻浓度', 'cells/mL', 'NUMBER', 30, 30, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent","measurement_method":"fluorescence"}'::jsonb),
  (41210, '水体盐度', 'ppm', 'NUMBER', 30, 30, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent","unit_basis":"manufacturer_reported_ppm"}'::jsonb),
  (41211, '总溶解固体（TDS）', 'ppm', 'NUMBER', 30, 30, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent","unit_basis":"manufacturer_reported_ppm"}'::jsonb),
  (41212, '硝酸盐', 'mg/L', 'NUMBER', 900, 900, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41213, '氧化还原电位（ORP）', 'mV', 'NUMBER', 900, 900, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41301, '土壤温度', '℃', 'NUMBER', 1800, 1800, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41302, '土壤湿度', '%VWC', 'NUMBER', 1800, 1800, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41303, '土壤电导率', 'mS/cm', 'NUMBER', 3600, 3600, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41304, '土壤pH', '—', 'NUMBER', 7200, 7200, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41307, '速效氮', 'mg/kg', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41308, '速效磷', 'mg/kg', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41309, '速效钾', 'mg/kg', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (41311, '底泥氨氮', 'mg/kg', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42201, '个体重量', 'kg', 'NUMBER', 604800, 86400, 'PENDING_CONFIRMATION', '{"storage":["tdengine","postgresql"],"registry_status":"needs_confirmation"}'::jsonb),
  (42202, '平均日龄', 'd', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"computed"}'::jsonb),
  (42203, '存栏数量', '头', 'NUMBER', 1800, 3600, 'PENDING_CONFIRMATION', '{"storage":["tdengine","postgresql"],"registry_status":"needs_confirmation"}'::jsonb),
  (42204, '品种信息', 'string', 'STRING', NULL, NULL, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"event"}'::jsonb),
  (42208, '日采食量', 'kg', 'NUMBER', NULL, 14400, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"protocol_revision"}'::jsonb),
  (42211, '日饮水量', 'L', 'NUMBER', 86400, 14400, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (42215, '活动量指数', '—', 'NUMBER', 900, 900, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42216, '体温', '℃', 'NUMBER', 3600, 3600, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42301, '存栏数量', '只', 'NUMBER', 600, 3600, 'PENDING_CONFIRMATION', '{"storage":["tdengine","postgresql"],"registry_status":"needs_confirmation"}'::jsonb),
  (42302, '平均日龄', 'd', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"computed"}'::jsonb),
  (42303, '品种信息', 'string', 'STRING', NULL, NULL, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"event"}'::jsonb),
  (42304, '平均体重', 'kg', 'NUMBER', 604800, 86400, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (42305, '日产蛋量', '枚', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42306, '产蛋率', '%', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42310, '采食活跃度', '%', 'NUMBER', 1800, 1800, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42312, '活动量指数', '—', 'NUMBER', 900, 900, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42401, '鱼群密度', '尾/m³', 'NUMBER', 300, 3600, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (42402, '平均日龄', 'd', 'NUMBER', 86400, 86400, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"computed"}'::jsonb),
  (42403, '存活数量', '尾', 'NUMBER', 86400, 3600, 'PENDING_CONFIRMATION', '{"storage":["tdengine","postgresql"],"registry_status":"needs_confirmation"}'::jsonb),
  (42404, '平均体重', 'kg', 'NUMBER', 604800, 86400, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (42405, '品种信息', 'string', 'STRING', NULL, NULL, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"event"}'::jsonb),
  (42406, '摄食活跃度', '%', 'NUMBER', NULL, 1800, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (42407, '游动速度', 'cm/s', 'NUMBER', 600, 600, 'ACTIVE', '{"storage":["tdengine"],"registry_status":"consistent"}'::jsonb),
  (42410, '单次投喂量', 'kg', 'NUMBER', NULL, NULL, 'ACTIVE', '{"storage":["tdengine","postgresql"],"registry_status":"event"}'::jsonb),
  (42411, '日摄食量', 'kg', 'NUMBER', 86400, 14400, 'PENDING_CONFIRMATION', '{"storage":["tdengine"],"registry_status":"needs_confirmation"}'::jsonb),
  (42413, '生长阶段', 'string', 'STRING', 604800, NULL, 'ACTIVE', '{"storage":["postgresql"],"registry_status":"event"}'::jsonb),
  (42414, 'DNA品种编码', 'string', 'STRING', NULL, NULL, 'PENDING_CONFIRMATION', '{"storage":["postgresql","oss"],"registry_status":"inspection"}'::jsonb)
ON CONFLICT (code) DO NOTHING;

-- Broad physical sanity limits mirror the application registry. They are not
-- agronomic alert thresholds and must be refined after final sensor selection.
UPDATE metric_definitions AS definition
SET valid_min = ranges.valid_min,
    valid_max = ranges.valid_max
FROM (VALUES
  (41101, -100.0, 200.0),
  (41102, 0.0, 100.0),
  (41105, 0.0, 1000000.0),
  (41107, 0.0, 1000000.0),
  (41108, 0.0, 100000.0),
  (41201, -20.0, 100.0),
  (41202, 0.0, 14.0),
  (41203, 0.0, 1000000.0),
  (41204, 0.0, 10000000.0),
  (41206, 0.0, 1000.0),
  (41207, 0.0, 100000.0),
  (41208, 0.0, 100000.0),
  (41209, 0.0, 300000.0),
  (41210, 0.0, 65535.0),
  (41211, 0.0, 65535.0),
  (41212, 0.0, 100000.0),
  (41213, -2000.0, 2000.0),
  (41301, -100.0, 200.0),
  (41302, 0.0, 100.0),
  (41303, 0.0, 100000.0),
  (41304, 0.0, 14.0),
  (41307, 0.0, 10000000.0),
  (41308, 0.0, 10000000.0),
  (41309, 0.0, 10000000.0),
  (41311, 0.0, 10000000.0),
  (42201, 0.0, 100000.0),
  (42202, 0.0, 100000.0),
  (42203, 0.0, 1000000000000.0),
  (42208, 0.0, 1000000000.0),
  (42211, 0.0, 1000000000.0),
  (42215, 0.0, 100.0),
  (42216, 0.0, 100.0),
  (42301, 0.0, 1000000000000.0),
  (42302, 0.0, 100000.0),
  (42304, 0.0, 100000.0),
  (42305, 0.0, 1000000000000.0),
  (42306, 0.0, 100.0),
  (42310, 0.0, 100.0),
  (42312, 0.0, 100.0),
  (42401, 0.0, 1000000000.0),
  (42402, 0.0, 100000.0),
  (42403, 0.0, 1000000000000.0),
  (42404, 0.0, 1000000.0),
  (42406, 0.0, 100.0),
  (42407, 0.0, 1000000.0),
  (42410, 0.0, 1000000000.0),
  (42411, 0.0, 1000000000.0)
) AS ranges(code, valid_min, valid_max)
WHERE definition.code = ranges.code;

-- The supplied display-data document assigns each metric family to explicit
-- station domains. Keep this populated so seed data and runtime resolution
-- fail closed on cross-industry packets.
UPDATE metric_definitions
SET allowed_station_types = CASE
  WHEN code = 40105 THEN ARRAY['CROP', 'LIVESTOCK', 'POULTRY', 'AQUACULTURE', 'LAB', 'MIXED']
  WHEN code BETWEEN 41100 AND 41199 THEN ARRAY['CROP', 'LIVESTOCK', 'POULTRY', 'AQUACULTURE', 'MIXED']
  WHEN code BETWEEN 41200 AND 41299 THEN ARRAY['AQUACULTURE', 'MIXED']
  WHEN code = 41311 THEN ARRAY['AQUACULTURE', 'MIXED']
  WHEN code BETWEEN 41300 AND 41399 THEN ARRAY['CROP', 'LIVESTOCK', 'POULTRY', 'MIXED']
  WHEN code BETWEEN 42100 AND 42199 THEN ARRAY['CROP', 'MIXED']
  WHEN code BETWEEN 42200 AND 42299 THEN ARRAY['LIVESTOCK', 'MIXED']
  WHEN code BETWEEN 42300 AND 42399 THEN ARRAY['POULTRY', 'MIXED']
  WHEN code BETWEEN 42400 AND 42499 THEN ARRAY['AQUACULTURE', 'MIXED']
  ELSE ARRAY[]::TEXT[]
END
WHERE code BETWEEN 40000 AND 49999;

CREATE TABLE IF NOT EXISTS sensors (
  sensor_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL REFERENCES gateways(gateway_id),
  sensor_code VARCHAR(64) NOT NULL UNIQUE,
  metric_code INTEGER NOT NULL REFERENCES metric_definitions(code),
  modbus_address SMALLINT CHECK (modbus_address BETWEEN 0 AND 247),
  install_position TEXT,
  calibration_version VARCHAR(32),
  calibration_due_at TIMESTAMPTZ,
  status TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('ACTIVE', 'INACTIVE', 'CALIBRATION_DUE', 'FAULT')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (gateway_id, metric_code, modbus_address)
);

CREATE OR REPLACE FUNCTION enforce_single_active_sensor_per_station_metric()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
  target_station UUID;
  target_station_type TEXT;
  permitted_station_types TEXT[];
BEGIN
  IF NEW.status <> 'ACTIVE' THEN
    RETURN NEW;
  END IF;
  SELECT gateway.station_id, station.station_type
  INTO target_station, target_station_type
  FROM iot.gateways AS gateway
  JOIN iot.stations AS station ON station.station_id = gateway.station_id
  WHERE gateway.gateway_id = NEW.gateway_id;
  IF target_station IS NULL THEN
    RAISE EXCEPTION 'sensor gateway must resolve to a station';
  END IF;
  SELECT definition.allowed_station_types INTO permitted_station_types
  FROM iot.metric_definitions AS definition
  WHERE definition.code = NEW.metric_code;
  IF permitted_station_types IS NULL
     OR cardinality(permitted_station_types) = 0
     OR NOT (target_station_type = ANY(permitted_station_types)) THEN
    RAISE EXCEPTION 'metric is not allowed for the gateway station type';
  END IF;
  -- A transaction lock closes the concurrent INSERT/UPDATE TOCTOU window.
  PERFORM pg_advisory_xact_lock(
    hashtextextended(target_station::text || ':' || NEW.metric_code::text, 0)
  );
  IF EXISTS (
    SELECT 1
    FROM iot.sensors AS sensor
    JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
    WHERE gateway.station_id = target_station
      AND sensor.metric_code = NEW.metric_code
      AND sensor.status = 'ACTIVE'
      AND sensor.sensor_id <> NEW.sensor_id
  ) THEN
    RAISE EXCEPTION 'MVP permits only one ACTIVE sensor per station and metric';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS sensor_single_source_guard ON sensors;
CREATE TRIGGER sensor_single_source_guard
  BEFORE INSERT OR UPDATE OF gateway_id, metric_code, status ON sensors
  FOR EACH ROW EXECUTE FUNCTION enforce_single_active_sensor_per_station_metric();

CREATE TABLE IF NOT EXISTS production_batches (
  batch_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  station_id UUID NOT NULL REFERENCES stations(station_id),
  batch_code VARCHAR(64) NOT NULL UNIQUE,
  species TEXT NOT NULL,
  growth_stage TEXT,
  start_date DATE NOT NULL,
  end_date DATE,
  initial_quantity NUMERIC(18, 3) CHECK (initial_quantity >= 0),
  current_quantity NUMERIC(18, 3) CHECK (current_quantity >= 0),
  traceability JSONB NOT NULL DEFAULT '{}'::jsonb,
  status TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK (status IN ('PLANNED', 'ACTIVE', 'COMPLETED', 'CANCELLED')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (end_date IS NULL OR end_date >= start_date)
);

CREATE TABLE IF NOT EXISTS ingest_messages (
  message_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  trace_id UUID NOT NULL DEFAULT gen_random_uuid(),
  fingerprint CHAR(64) NOT NULL UNIQUE,
  observation_key CHAR(64) NOT NULL UNIQUE,
  gateway_id UUID REFERENCES gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL,
  metric_code INTEGER CHECK (metric_code BETWEEN 10000 AND 99999),
  source_type VARCHAR(24) NOT NULL
    CHECK (source_type IN ('DEVICE', 'TEST_GENERATOR', 'MANUAL', 'LAB', 'AI_DERIVED')),
  quality VARCHAR(16) NOT NULL
    CHECK (quality IN ('GOOD', 'SUSPECT', 'BAD', 'MISSING')),
  time_source VARCHAR(24) NOT NULL
    CHECK (time_source IN ('DEVICE_RTC', 'SERVER_RECEIVE', 'BACKFILL')),
  raw_json JSONB NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'RECEIVED'
    CHECK (status IN ('RECEIVED', 'PROCESSING', 'PROCESSED', 'RETRY', 'REJECTED', 'DEAD')),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  next_attempt_at TIMESTAMPTZ,
  processed_at TIMESTAMPTZ,
  last_error TEXT,
  CONSTRAINT ingest_messages_trace_id_unique UNIQUE (trace_id)
);

CREATE INDEX IF NOT EXISTS ingest_messages_pending_idx
  ON ingest_messages (next_attempt_at, received_at)
  WHERE status IN ('RECEIVED', 'RETRY');
CREATE INDEX IF NOT EXISTS ingest_messages_node_time_idx
  ON ingest_messages (node_id, received_at DESC);

CREATE TABLE IF NOT EXISTS ingest_rejections (
  rejection_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  trace_id UUID,
  reason_code VARCHAR(64) NOT NULL,
  safe_excerpt TEXT,
  remote_address INET,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS observation_events (
  event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  ingest_message_id UUID NOT NULL UNIQUE REFERENCES ingest_messages(message_id),
  station_id UUID NOT NULL REFERENCES stations(station_id),
  batch_id UUID REFERENCES production_batches(batch_id),
  metric_code INTEGER NOT NULL REFERENCES metric_definitions(code),
  value_text TEXT NOT NULL,
  observed_at TIMESTAMPTZ NOT NULL,
  source_type VARCHAR(24) NOT NULL
    CHECK (source_type IN ('DEVICE', 'TEST_GENERATOR', 'MANUAL', 'LAB', 'AI_DERIVED')),
  quality VARCHAR(16) NOT NULL DEFAULT 'GOOD'
    CHECK (quality IN ('GOOD', 'SUSPECT', 'BAD', 'MISSING')),
  time_source VARCHAR(24) NOT NULL
    CHECK (time_source IN ('DEVICE_RTC', 'SERVER_RECEIVE', 'BACKFILL')),
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS observation_events_station_time_idx
  ON observation_events (station_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS inspection_records (
  inspection_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id UUID NOT NULL REFERENCES production_batches(batch_id),
  inspection_type VARCHAR(32) NOT NULL
    CHECK (inspection_type IN ('VIRUS_BACTERIA', 'DNA', 'ANTIBIOTIC_FREE', 'DRUG_RESIDUE', 'FEED', 'OTHER')),
  result_status VARCHAR(24) NOT NULL
    CHECK (result_status IN ('PENDING', 'PASS', 'FAIL', 'INCONCLUSIVE', 'CANCELLED')),
  result TEXT,
  laboratory TEXT NOT NULL,
  sample_chain_ref TEXT,
  sampled_at TIMESTAMPTZ NOT NULL,
  reported_at TIMESTAMPTZ,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (reported_at IS NULL OR reported_at >= sampled_at)
);

CREATE INDEX IF NOT EXISTS inspection_records_batch_time_idx
  ON inspection_records (batch_id, inspection_type, sampled_at DESC);

CREATE TABLE IF NOT EXISTS inspection_assets (
  asset_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  inspection_id UUID NOT NULL REFERENCES inspection_records(inspection_id),
  oss_key TEXT NOT NULL CHECK (btrim(oss_key) <> ''),
  sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  content_type VARCHAR(128) NOT NULL,
  version_id TEXT,
  size_bytes BIGINT CHECK (size_bytes >= 0),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (oss_key, version_id)
);

CREATE TABLE IF NOT EXISTS alerts (
  alert_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  station_id UUID NOT NULL REFERENCES stations(station_id),
  metric_code INTEGER REFERENCES metric_definitions(code),
  alert_type VARCHAR(64) NOT NULL,
  severity VARCHAR(16) NOT NULL
    CHECK (severity IN ('INFO', 'WARNING', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
  status VARCHAR(16) NOT NULL DEFAULT 'OPEN'
    CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'SUPPRESSED')),
  title TEXT NOT NULL,
  message TEXT NOT NULL,
  evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
  triggered_at TIMESTAMPTZ NOT NULL,
  handled_at TIMESTAMPTZ,
  handled_by TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (handled_at IS NULL OR handled_at >= triggered_at)
);

CREATE INDEX IF NOT EXISTS alerts_open_station_idx
  ON alerts (station_id, severity, triggered_at DESC)
  WHERE status IN ('OPEN', 'ACKNOWLEDGED');

CREATE TABLE IF NOT EXISTS decision_advice (
  advice_id VARCHAR(96) PRIMARY KEY,
  station_id UUID NOT NULL REFERENCES stations(station_id),
  batch_id UUID REFERENCES production_batches(batch_id),
  advice_type VARCHAR(32) NOT NULL
    CHECK (advice_type IN ('WATER_QUALITY', 'DISEASE', 'CROP', 'FEEDING', 'RISK', 'CREDIT_EVIDENCE')),
  severity VARCHAR(16) NOT NULL
    CHECK (severity IN ('INFO', 'WARNING', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  confidence NUMERIC(5, 4) CHECK (confidence BETWEEN 0 AND 1),
  rule_version VARCHAR(64),
  model_name VARCHAR(128),
  model_version VARCHAR(128),
  config_hash CHAR(64),
  evidence_window TSTZRANGE,
  snapshot_hash CHAR(64) NOT NULL,
  generated_by TEXT NOT NULL DEFAULT 'rule-engine' CHECK (btrim(generated_by) <> ''),
  review_status VARCHAR(24) NOT NULL DEFAULT 'PENDING_REVIEW'
    CHECK (review_status IN ('PENDING_REVIEW', 'APPROVED', 'REJECTED', 'EXPIRED')),
  action_status VARCHAR(24) NOT NULL DEFAULT 'NONE'
    CHECK (action_status IN ('NONE', 'PLANNED', 'DISPATCHED', 'COMPLETED', 'FAILED')),
  valid_from TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until TIMESTAMPTZ,
  generated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  feedback JSONB NOT NULL DEFAULT '{}'::jsonb,
  CHECK (valid_until IS NULL OR valid_until > valid_from)
);

CREATE INDEX IF NOT EXISTS decision_advice_visible_idx
  ON decision_advice (station_id, valid_until, generated_at DESC)
  WHERE review_status = 'APPROVED';

CREATE TABLE IF NOT EXISTS decision_evidence (
  evidence_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  advice_id VARCHAR(96) NOT NULL REFERENCES decision_advice(advice_id) ON DELETE CASCADE,
  evidence_type VARCHAR(24) NOT NULL
    CHECK (evidence_type IN ('TELEMETRY', 'INSPECTION', 'ASSET', 'BATCH', 'RULE_OUTPUT')),
  evidence_ref JSONB NOT NULL,
  evidence_role VARCHAR(32) NOT NULL DEFAULT 'SUPPORTING',
  snapshot_hash CHAR(64) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS advice_reviews (
  review_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  advice_id VARCHAR(96) NOT NULL UNIQUE REFERENCES decision_advice(advice_id),
  reviewer TEXT NOT NULL CHECK (btrim(reviewer) <> ''),
  decision VARCHAR(16) NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
  comment TEXT,
  reviewed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION enforce_advice_review_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.review_status <> 'PENDING_REVIEW' THEN
      RAISE EXCEPTION 'decision advice initial status must be PENDING_REVIEW';
    END IF;
    IF NEW.action_status <> 'NONE' THEN
      RAISE EXCEPTION 'decision advice initial action status must be NONE';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.review_status IS DISTINCT FROM OLD.review_status THEN
    IF NOT (
      (OLD.review_status = 'PENDING_REVIEW' AND NEW.review_status IN ('APPROVED', 'REJECTED', 'EXPIRED')) OR
      (OLD.review_status = 'APPROVED' AND NEW.review_status = 'EXPIRED')
    ) THEN
      RAISE EXCEPTION 'invalid advice review transition % -> %', OLD.review_status, NEW.review_status;
    END IF;
    IF NEW.review_status IN ('APPROVED', 'REJECTED')
       AND NOT EXISTS (
         SELECT 1
         FROM iot.advice_reviews AS review
         WHERE review.advice_id = NEW.advice_id
           AND review.decision = NEW.review_status
           AND review.reviewer <> NEW.generated_by
           AND review.reviewed_at >= NEW.generated_at
           AND review.reviewed_at <= now()
           AND (NEW.valid_until IS NULL OR review.reviewed_at <= NEW.valid_until)
       ) THEN
      RAISE EXCEPTION 'approved/rejected advice requires a current independent review';
    END IF;
    IF NEW.review_status = 'APPROVED'
       AND NEW.valid_until IS NOT NULL AND NEW.valid_until <= now() THEN
      RAISE EXCEPTION 'expired advice cannot be approved';
    END IF;
  END IF;
  IF NEW.action_status IS DISTINCT FROM OLD.action_status THEN
    IF NEW.review_status <> 'APPROVED' OR NOT (
      (OLD.action_status = 'NONE' AND NEW.action_status = 'PLANNED') OR
      (OLD.action_status = 'PLANNED' AND NEW.action_status IN ('DISPATCHED', 'FAILED')) OR
      (OLD.action_status = 'DISPATCHED' AND NEW.action_status IN ('COMPLETED', 'FAILED'))
    ) THEN
      RAISE EXCEPTION 'invalid advice action transition % -> %', OLD.action_status, NEW.action_status;
    END IF;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS decision_advice_review_guard ON decision_advice;
CREATE TRIGGER decision_advice_review_guard
  BEFORE UPDATE OF review_status, action_status ON decision_advice
  FOR EACH ROW EXECUTE FUNCTION enforce_advice_review_transition();

DROP TRIGGER IF EXISTS decision_advice_insert_guard ON decision_advice;
CREATE TRIGGER decision_advice_insert_guard
  BEFORE INSERT ON decision_advice
  FOR EACH ROW EXECUTE FUNCTION enforce_advice_review_transition();

CREATE TABLE IF NOT EXISTS feeding_plans (
  plan_id VARCHAR(96) PRIMARY KEY,
  batch_id UUID NOT NULL REFERENCES production_batches(batch_id),
  advice_id VARCHAR(96) REFERENCES decision_advice(advice_id),
  submitted_by TEXT NOT NULL DEFAULT 'rule-engine' CHECK (btrim(submitted_by) <> ''),
  target_kg NUMERIC(12, 3) NOT NULL CHECK (target_kg > 0),
  planned_windows JSONB NOT NULL,
  factors JSONB NOT NULL,
  calibration_version VARCHAR(32),
  status VARCHAR(24) NOT NULL DEFAULT 'DRAFT'
    CHECK (status IN ('DRAFT', 'PENDING_REVIEW', 'APPROVED', 'REJECTED', 'DISPATCHED', 'EXECUTING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')),
  approved_by TEXT,
  approved_at TIMESTAMPTZ,
  expires_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (
    status NOT IN ('APPROVED', 'DISPATCHED', 'EXECUTING', 'SUCCEEDED', 'FAILED')
    OR (approved_by IS NOT NULL AND approved_at IS NOT NULL)
  ),
  CHECK (approved_by IS NULL OR (btrim(approved_by) <> '' AND approved_by <> submitted_by)),
  CHECK (approved_at IS NULL OR approved_at >= created_at),
  CHECK (expires_at IS NULL OR expires_at > created_at)
);

CREATE TABLE IF NOT EXISTS feeding_commands (
  command_id VARCHAR(96) PRIMARY KEY,
  plan_id VARCHAR(96) NOT NULL UNIQUE REFERENCES feeding_plans(plan_id),
  code INTEGER NOT NULL CHECK (code = 30212),
  node_id VARCHAR(128) NOT NULL,
  duration_sec DOUBLE PRECISION NOT NULL CHECK (duration_sec > 0 AND duration_sec <= 3600),
  payload JSONB NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING', 'DISPATCHED', 'ACKNOWLEDGED', 'EXECUTING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')),
  idempotency_key VARCHAR(128) NOT NULL UNIQUE,
  expires_at TIMESTAMPTZ NOT NULL,
  dispatched_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (expires_at > created_at)
);

CREATE OR REPLACE FUNCTION enforce_feeding_command_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.status <> 'PENDING' THEN
    RAISE EXCEPTION 'feeding command initial status must be PENDING';
  END IF;
  IF NEW.dispatched_at IS NOT NULL THEN
    RAISE EXCEPTION 'PENDING feeding command cannot have dispatched_at';
  END IF;
  IF NEW.expires_at <= now() THEN
    RAISE EXCEPTION 'feeding command must be unexpired when created';
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM iot.feeding_plans AS plan
    JOIN iot.production_batches AS batch ON batch.batch_id = plan.batch_id
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    JOIN iot.gateways AS gateway ON gateway.station_id = batch.station_id
    WHERE plan.plan_id = NEW.plan_id
      AND plan.status = 'APPROVED'
      AND plan.expires_at IS NOT NULL
      AND plan.expires_at > now()
      AND NEW.expires_at <= plan.expires_at
      AND batch.status = 'ACTIVE'
      AND station.status = 'ACTIVE'
      AND gateway.node_id = NEW.node_id
      AND gateway.auth_status = 'ACTIVE'
  ) THEN
    RAISE EXCEPTION 'feeding command target must match an active, unexpired approved plan station';
  END IF;
  IF jsonb_typeof(NEW.payload) <> 'object'
     OR jsonb_typeof(NEW.payload -> 'code') <> 'number'
     OR NEW.payload ->> 'code' IS DISTINCT FROM '30212'
     OR jsonb_typeof(NEW.payload -> 'type') <> 'string'
     OR NEW.payload ->> 'type' IS DISTINCT FROM 'json'
     OR jsonb_typeof(NEW.payload -> 'data') <> 'object'
     OR jsonb_typeof(NEW.payload -> 'data' -> 'node_id') <> 'string'
     OR NEW.payload -> 'data' ->> 'node_id' IS DISTINCT FROM NEW.node_id
     OR jsonb_typeof(NEW.payload -> 'data' -> 'duration_sec') <> 'number'
     OR (NEW.payload -> 'data' ->> 'duration_sec')::double precision IS DISTINCT FROM NEW.duration_sec
     OR NEW.payload - 'code' - 'type' - 'data' <> '{}'::jsonb
     OR (NEW.payload -> 'data') - 'node_id' - 'duration_sec' <> '{}'::jsonb THEN
    RAISE EXCEPTION 'feeding command payload must exactly match v2.1 30212 envelope';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_command_insert_guard ON feeding_commands;
CREATE TRIGGER feeding_command_insert_guard
  BEFORE INSERT ON feeding_commands
  FOR EACH ROW EXECUTE FUNCTION enforce_feeding_command_insert();

CREATE OR REPLACE FUNCTION enforce_feeding_command_update()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.plan_id IS DISTINCT FROM OLD.plan_id
     OR NEW.code IS DISTINCT FROM OLD.code
     OR NEW.node_id IS DISTINCT FROM OLD.node_id
     OR NEW.duration_sec IS DISTINCT FROM OLD.duration_sec
     OR NEW.payload IS DISTINCT FROM OLD.payload
     OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding command identity and payload are immutable';
  END IF;
  IF OLD.dispatched_at IS NOT NULL
     AND NEW.dispatched_at IS DISTINCT FROM OLD.dispatched_at THEN
    RAISE EXCEPTION 'feeding command dispatch time is immutable once set';
  END IF;
  IF NEW.dispatched_at IS DISTINCT FROM OLD.dispatched_at
     AND NOT (OLD.status = 'PENDING' AND NEW.status = 'DISPATCHED') THEN
    RAISE EXCEPTION 'dispatched_at may only be set during dispatch';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'PENDING' AND NEW.status IN ('DISPATCHED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status IN ('DISPATCHED', 'ACKNOWLEDGED') AND NEW.status IN ('ACKNOWLEDGED', 'EXECUTING', 'FAILED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'EXECUTING' AND NEW.status IN ('SUCCEEDED', 'FAILED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid feeding command status transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status IN ('DISPATCHED', 'ACKNOWLEDGED', 'EXECUTING', 'SUCCEEDED', 'FAILED')
     AND NEW.dispatched_at IS NULL THEN
    RAISE EXCEPTION 'dispatched command state requires dispatched_at';
  END IF;
  IF NEW.status = 'EXECUTING' AND NOT EXISTS (
    SELECT 1 FROM iot.feeding_executions AS execution
    WHERE execution.command_id = NEW.command_id
      AND execution.started_at IS NOT NULL
  ) THEN
    RAISE EXCEPTION 'EXECUTING command requires a started execution';
  END IF;
  IF NEW.status = 'SUCCEEDED' AND NOT EXISTS (
    SELECT 1 FROM iot.feeding_executions AS execution
    WHERE execution.command_id = NEW.command_id
      AND execution.result = 'SUCCEEDED'
  ) THEN
    RAISE EXCEPTION 'SUCCEEDED command requires a successful execution';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_command_update_guard ON feeding_commands;
CREATE TRIGGER feeding_command_update_guard
  BEFORE UPDATE ON feeding_commands
  FOR EACH ROW EXECUTE FUNCTION enforce_feeding_command_update();

CREATE TABLE IF NOT EXISTS feeding_executions (
  execution_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  command_id VARCHAR(96) NOT NULL UNIQUE REFERENCES feeding_commands(command_id),
  started_at TIMESTAMPTZ,
  ended_at TIMESTAMPTZ,
  actual_kg NUMERIC(12, 3) CHECK (actual_kg >= 0),
  result VARCHAR(16) NOT NULL CHECK (result IN ('PENDING', 'SUCCEEDED', 'FAILED', 'PARTIAL', 'UNKNOWN')),
  receipt_source VARCHAR(24)
    CHECK (receipt_source IS NULL OR receipt_source IN ('DEVICE', 'MANUAL', 'DEVICE_AND_MANUAL')),
  failure_reason TEXT,
  receipt JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (ended_at IS NULL OR started_at IS NULL OR ended_at >= started_at)
);

CREATE OR REPLACE FUNCTION enforce_feeding_execution_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.result <> 'PENDING' THEN
    RAISE EXCEPTION 'feeding execution initial result must be PENDING';
  END IF;
  IF NEW.started_at IS NOT NULL OR NEW.ended_at IS NOT NULL
     OR NEW.actual_kg IS NOT NULL OR NEW.failure_reason IS NOT NULL
     OR NEW.receipt_source IS NOT NULL OR NEW.receipt <> '{}'::jsonb THEN
    RAISE EXCEPTION 'PENDING execution cannot contain completion evidence';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM iot.feeding_commands AS command
    WHERE command.command_id = NEW.command_id
      AND command.status IN ('DISPATCHED', 'ACKNOWLEDGED', 'EXECUTING')
  ) THEN
    RAISE EXCEPTION 'feeding execution requires a dispatched command';
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_execution_insert_guard ON feeding_executions;
CREATE TRIGGER feeding_execution_insert_guard
  BEFORE INSERT ON feeding_executions
  FOR EACH ROW EXECUTE FUNCTION enforce_feeding_execution_insert();

CREATE OR REPLACE FUNCTION enforce_feeding_execution_update()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.command_id IS DISTINCT FROM OLD.command_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding execution identity is immutable';
  END IF;
  IF OLD.receipt_source IS NOT NULL
     AND NEW.receipt_source IS DISTINCT FROM OLD.receipt_source THEN
    RAISE EXCEPTION 'feeding execution receipt source is immutable once set';
  END IF;
  IF NEW.result = 'PENDING'
     AND (NEW.ended_at IS NOT NULL OR NEW.actual_kg IS NOT NULL
          OR NEW.failure_reason IS NOT NULL OR NEW.receipt_source IS NOT NULL
          OR NEW.receipt <> '{}'::jsonb) THEN
    RAISE EXCEPTION 'PENDING execution cannot contain completion evidence';
  END IF;
  IF NEW.result IS DISTINCT FROM OLD.result
     AND NOT (OLD.result = 'PENDING' AND NEW.result IN ('SUCCEEDED', 'FAILED', 'PARTIAL', 'UNKNOWN')) THEN
    RAISE EXCEPTION 'invalid feeding execution result transition % -> %', OLD.result, NEW.result;
  END IF;
  IF NEW.result IN ('SUCCEEDED', 'PARTIAL')
     AND (NEW.started_at IS NULL OR NEW.ended_at IS NULL
          OR NEW.actual_kg IS NULL OR NEW.receipt = '{}'::jsonb) THEN
    RAISE EXCEPTION '% execution requires timing, actual_kg, and receipt evidence', NEW.result;
  END IF;
  IF NEW.result IN ('SUCCEEDED', 'PARTIAL')
     AND NEW.receipt_source <> 'DEVICE_AND_MANUAL' THEN
    RAISE EXCEPTION '% execution requires device and manual confirmation', NEW.result;
  END IF;
  IF NEW.result IN ('FAILED', 'UNKNOWN')
     AND (NEW.ended_at IS NULL OR NEW.failure_reason IS NULL
          OR NEW.receipt_source IS NULL
          OR NEW.receipt = '{}'::jsonb) THEN
    RAISE EXCEPTION '% execution requires ended_at, failure reason, and receipt evidence', NEW.result;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_execution_update_guard ON feeding_executions;
CREATE TRIGGER feeding_execution_update_guard
  BEFORE UPDATE ON feeding_executions
  FOR EACH ROW EXECUTE FUNCTION enforce_feeding_execution_update();

CREATE OR REPLACE FUNCTION enforce_feeding_plan_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'DRAFT' THEN
      RAISE EXCEPTION 'feeding plan initial status must be DRAFT';
    END IF;
    IF NEW.approved_by IS NOT NULL OR NEW.approved_at IS NOT NULL THEN
      RAISE EXCEPTION 'DRAFT feeding plan cannot contain approval identity';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.batch_id IS DISTINCT FROM OLD.batch_id
     OR NEW.advice_id IS DISTINCT FROM OLD.advice_id
     OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
     OR NEW.target_kg IS DISTINCT FROM OLD.target_kg
     OR NEW.planned_windows IS DISTINCT FROM OLD.planned_windows
     OR NEW.factors IS DISTINCT FROM OLD.factors
     OR NEW.calibration_version IS DISTINCT FROM OLD.calibration_version
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding plan evidence and target are immutable';
  END IF;
  IF (NEW.approved_by IS DISTINCT FROM OLD.approved_by
      OR NEW.approved_at IS DISTINCT FROM OLD.approved_at)
     AND NOT (OLD.status = 'PENDING_REVIEW' AND NEW.status = 'APPROVED') THEN
    RAISE EXCEPTION 'feeding plan approval identity is immutable outside approval';
  END IF;
  IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
    RETURN NEW;
  END IF;
  IF NOT (
    (OLD.status = 'DRAFT' AND NEW.status IN ('PENDING_REVIEW', 'CANCELLED')) OR
    (OLD.status = 'PENDING_REVIEW' AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'APPROVED' AND NEW.status IN ('DISPATCHED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'DISPATCHED' AND NEW.status IN ('EXECUTING', 'FAILED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'EXECUTING' AND NEW.status IN ('SUCCEEDED', 'FAILED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid feeding plan status transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status = 'APPROVED' THEN
    IF NEW.expires_at IS NULL OR NEW.expires_at <= now()
       OR NEW.approved_at IS NULL OR NEW.approved_at > now() THEN
      RAISE EXCEPTION 'approved feeding plan requires current approval and future expiry';
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM iot.production_batches AS batch
      JOIN iot.stations AS station ON station.station_id = batch.station_id
      WHERE batch.batch_id = NEW.batch_id
        AND batch.status = 'ACTIVE'
        AND station.status = 'ACTIVE'
    ) THEN
      RAISE EXCEPTION 'approved feeding plan requires an active batch and station';
    END IF;
  END IF;
  IF NEW.status = 'DISPATCHED' AND NOT EXISTS (
    SELECT 1 FROM iot.feeding_commands AS command
    WHERE command.plan_id = NEW.plan_id
      AND command.status IN ('DISPATCHED', 'ACKNOWLEDGED', 'EXECUTING', 'SUCCEEDED')
  ) THEN
    RAISE EXCEPTION 'DISPATCHED requires a dispatched command';
  END IF;
  IF NEW.status IN ('EXECUTING', 'SUCCEEDED', 'FAILED') AND NOT EXISTS (
    SELECT 1
    FROM iot.feeding_commands AS command
    JOIN iot.feeding_executions AS execution
      ON execution.command_id = command.command_id
    WHERE command.plan_id = NEW.plan_id
      AND (
        (NEW.status = 'EXECUTING' AND command.status = 'EXECUTING'
          AND execution.started_at IS NOT NULL) OR
        (NEW.status = 'SUCCEEDED' AND command.status = 'SUCCEEDED'
          AND execution.result = 'SUCCEEDED') OR
        (NEW.status = 'FAILED' AND command.status = 'FAILED'
          AND execution.result = 'FAILED')
      )
  ) THEN
    RAISE EXCEPTION '% requires a matching execution fact', NEW.status;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS feeding_plan_transition_guard ON feeding_plans;
CREATE TRIGGER feeding_plan_transition_guard
  BEFORE UPDATE ON feeding_plans
  FOR EACH ROW EXECUTE FUNCTION enforce_feeding_plan_transition();

DROP TRIGGER IF EXISTS feeding_plan_insert_guard ON feeding_plans;
CREATE TRIGGER feeding_plan_insert_guard
  BEFORE INSERT ON feeding_plans
  FOR EACH ROW EXECUTE FUNCTION enforce_feeding_plan_transition();

CREATE TABLE IF NOT EXISTS integration_outbox (
  event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  event_type VARCHAR(128) NOT NULL,
  aggregate_type VARCHAR(64) NOT NULL,
  aggregate_id TEXT NOT NULL,
  payload JSONB NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING', 'PROCESSING', 'PUBLISHED', 'RETRY', 'DEAD')),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  locked_at TIMESTAMPTZ,
  published_at TIMESTAMPTZ,
  last_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS integration_outbox_pending_idx
  ON integration_outbox (next_attempt_at, created_at)
  WHERE status IN ('PENDING', 'RETRY');

CREATE TABLE IF NOT EXISTS audit_logs (
  audit_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  trace_id UUID,
  actor_type VARCHAR(24) NOT NULL,
  actor_id TEXT NOT NULL,
  action VARCHAR(128) NOT NULL,
  object_type VARCHAR(64) NOT NULL,
  object_id TEXT NOT NULL,
  before_hash CHAR(64),
  after_hash CHAR(64),
  context JSONB NOT NULL DEFAULT '{}'::jsonb,
  occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS audit_logs_object_idx
  ON audit_logs (object_type, object_id, occurred_at DESC);

CREATE OR REPLACE FUNCTION reject_audit_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'audit_logs is append-only';
END
$$;

DROP TRIGGER IF EXISTS audit_logs_no_update_delete ON audit_logs;
CREATE TRIGGER audit_logs_no_update_delete
  BEFORE UPDATE OR DELETE ON audit_logs
  FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation();

REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM PUBLIC;
GRANT USAGE ON SCHEMA iot TO huahai_ingest, huahai_worker, huahai_api, huahai_ai, huahai_inspection, huahai_control, huahai_backup;

GRANT SELECT ON stations, gateways, sensors, metric_definitions TO huahai_ingest;
GRANT INSERT ON ingest_messages, ingest_rejections TO huahai_ingest;
GRANT SELECT (fingerprint, message_id, trace_id, status, observation_key)
  ON ingest_messages TO huahai_ingest;

GRANT SELECT, UPDATE ON ingest_messages TO huahai_worker;
GRANT SELECT ON stations, gateways, sensors, metric_definitions, production_batches TO huahai_worker;
GRANT UPDATE (last_seen_at) ON gateways TO huahai_worker;
GRANT INSERT ON observation_events, alerts, audit_logs TO huahai_worker;
GRANT SELECT, INSERT, UPDATE ON integration_outbox TO huahai_worker;

GRANT SELECT ON organizations, stations, gateways, sensors, metric_definitions,
  production_batches, observation_events, inspection_records, inspection_assets,
  alerts, decision_advice, decision_evidence, feeding_plans,
  feeding_commands, feeding_executions, advice_reviews TO huahai_api;

GRANT SELECT ON stations, sensors, metric_definitions, production_batches,
  ingest_messages, observation_events, inspection_records, inspection_assets,
  alerts TO huahai_ai;
GRANT INSERT ON decision_advice, decision_evidence, integration_outbox,
  audit_logs TO huahai_ai;

GRANT SELECT ON stations, production_batches TO huahai_inspection;
GRANT SELECT, INSERT, UPDATE ON inspection_records TO huahai_inspection;
GRANT SELECT, INSERT ON inspection_assets TO huahai_inspection;
GRANT INSERT ON integration_outbox, audit_logs TO huahai_inspection;

GRANT SELECT ON stations, gateways, production_batches, decision_advice,
  decision_evidence, advice_reviews, alerts, feeding_plans, feeding_commands,
  feeding_executions TO huahai_control;
GRANT UPDATE (review_status, action_status, feedback) ON decision_advice TO huahai_control;
GRANT INSERT ON advice_reviews TO huahai_control;
GRANT INSERT, UPDATE ON alerts, feeding_plans, feeding_commands,
  feeding_executions TO huahai_control;
GRANT INSERT ON integration_outbox, audit_logs TO huahai_control;

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA iot TO huahai_worker, huahai_ai, huahai_inspection, huahai_control;

GRANT SELECT ON ALL TABLES IN SCHEMA iot TO huahai_backup;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA iot TO huahai_backup;

COMMENT ON TABLE ingest_messages IS 'Durable v2.1 inbox; persist before TDengine/business fan-out';
COMMENT ON COLUMN observation_events.ingest_message_id IS 'One durable inbox message can create at most one PostgreSQL observation event';
COMMENT ON TABLE integration_outbox IS 'Reliable external/domain event outbox; not a substitute for authorization';
COMMENT ON TABLE inspection_records IS 'Batch-scoped virus/bacteria, DNA, antibiotic-free, drug-residue, and feed inspection facts';
COMMENT ON TABLE inspection_assets IS 'Private OSS references and hashes; report/file bodies do not belong in PostgreSQL';
COMMENT ON TABLE alerts IS 'Operational alert lifecycle, separate from immutable raw telemetry and AI advice';
COMMENT ON TABLE decision_advice IS 'Versioned AI/rule advice; defaults to PENDING_REVIEW and never overwrites raw facts';
COMMENT ON TABLE feeding_commands IS 'Approved 3xxxx command envelope; v2.1 30212 payload remains duration_sec only';
COMMENT ON TABLE audit_logs IS 'Append-only operational audit; database owner access must be separately controlled';
COMMENT ON COLUMN decision_advice.advice_id IS 'Application-generated prefixed ID such as adv-<uuidhex>';
COMMENT ON COLUMN feeding_plans.plan_id IS 'Application-generated prefixed ID such as feed-plan-<uuidhex>';
COMMENT ON COLUMN feeding_commands.command_id IS 'Application-generated prefixed ID such as feed-cmd-<uuidhex>';
COMMENT ON COLUMN decision_advice.station_id IS 'Internal station FK; persistence must resolve API station code or gateway node_id instead of casting it to UUID';
COMMENT ON COLUMN feeding_plans.batch_id IS 'Internal batch FK; persistence must resolve application batch code instead of casting it to UUID';
