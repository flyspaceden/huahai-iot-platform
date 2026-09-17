\set ON_ERROR_STOP on

-- Narrow public dashboard read projection for stored HH-MQTT-v2 channels.
-- This migration never reads the wire payload and never exposes direct table
-- privileges to the runtime login.  channel_ingest.state='STORED' is the
-- materialization proof written only after a confirmed TDengine insert.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_configuration_versions') IS NULL
     OR to_regclass('iot.sensor_configuration_state') IS NULL
     OR to_regclass('iot.channel_ingest') IS NULL
     OR to_regclass('iot.measurement_points') IS NULL THEN
    RAISE EXCEPTION '009_channel_public_read requires 001, 004 and 005 sensor migrations';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_schema_owner') THEN
    CREATE ROLE huahai_schema_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_runtime') THEN
    CREATE ROLE huahai_runtime NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_channel_read_rpc_owner') THEN
    CREATE ROLE huahai_channel_read_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END $$;
ALTER ROLE huahai_channel_read_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

CREATE SCHEMA IF NOT EXISTS service_rpc;
ALTER SCHEMA service_rpc OWNER TO huahai_schema_owner;
REVOKE ALL ON SCHEMA service_rpc FROM PUBLIC;
GRANT USAGE ON SCHEMA service_rpc TO huahai_runtime, huahai_channel_read_rpc_owner;
GRANT USAGE ON SCHEMA iot, iam, public TO huahai_channel_read_rpc_owner;

-- The RPC owner has SELECT only on the exact source tables.  The runtime
-- login receives no table DML or SELECT; it can execute the fixed function.
REVOKE ALL ON iot.channel_ingest, iot.channel_stream_clock, iot.channel_receipts
  FROM huahai_runtime;
REVOKE ALL ON iot.sensor_configuration_versions, iot.sensor_configuration_state
  FROM huahai_runtime;
REVOKE ALL ON iot.measurement_points FROM huahai_runtime;
GRANT SELECT ON iot.channel_ingest TO huahai_channel_read_rpc_owner;
GRANT SELECT ON iot.sensor_configuration_versions, iot.sensor_configuration_state
  TO huahai_channel_read_rpc_owner;
GRANT SELECT ON iot.measurement_points, iot.stations, iot.organizations,
  iot.metric_definitions TO huahai_channel_read_rpc_owner;

-- Keep one latest STORED row per gateway/channel/config revision for the public
-- projection.  A newer revision may be STORED before it is reported; the old
-- reported revision must retain its own latest row until the device reports it.
-- The inbox remains the immutable historical source; this additive table only
-- bounds the recurring latest read and is never exposed to huahai_runtime.
CREATE TABLE IF NOT EXISTS iot.channel_public_latest (
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  channel_id TEXT NOT NULL CHECK(channel_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  config_revision BIGINT NOT NULL CHECK(config_revision > 0),
  event_id UUID PRIMARY KEY REFERENCES iot.channel_ingest(event_id),
  observed_at_ms BIGINT NOT NULL,
  storage_ts_ms BIGINT NOT NULL,
  frozen JSONB NOT NULL CHECK(jsonb_typeof(frozen)='object'),
  UNIQUE(gateway_id,channel_id,config_revision)
);
ALTER TABLE iot.channel_public_latest ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.channel_public_latest FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.channel_public_latest FROM PUBLIC,huahai_runtime;
DROP POLICY IF EXISTS channel_public_latest_owner ON iot.channel_public_latest;
CREATE POLICY channel_public_latest_owner ON iot.channel_public_latest
  FOR ALL TO huahai_channel_read_rpc_owner USING(true) WITH CHECK(true);
GRANT SELECT,INSERT,UPDATE ON iot.channel_public_latest TO huahai_channel_read_rpc_owner;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_data_rpc_owner') THEN
    EXECUTE 'DROP POLICY IF EXISTS channel_public_latest_admin ON iot.channel_public_latest';
    EXECUTE 'CREATE POLICY channel_public_latest_admin ON iot.channel_public_latest '
      'FOR SELECT TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id))';
    EXECUTE 'GRANT SELECT ON iot.channel_public_latest TO huahai_admin_data_rpc_owner';
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS channel_ingest_public_trend_idx
  ON iot.channel_ingest(station_id,observed_at_ms DESC,gateway_id)
  WHERE state='STORED';
CREATE INDEX IF NOT EXISTS channel_public_latest_station_idx
  ON iot.channel_public_latest(station_id,gateway_id,config_revision,channel_id);
CREATE INDEX IF NOT EXISTS sensor_configuration_reported_lookup_idx
  ON iot.sensor_configuration_state(gateway_id,reported_revision)
  WHERE reported_revision IS NOT NULL;

CREATE OR REPLACE FUNCTION iot.channel_public_latest_maintain()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
DECLARE channel_id_value TEXT;
DECLARE config_revision_value BIGINT;
BEGIN
  IF NEW.state IS DISTINCT FROM 'STORED' OR NEW.frozen IS NULL THEN
    RETURN NEW;
  END IF;
  channel_id_value:=NEW.frozen->>'channel_id';
  IF channel_id_value IS NULL
     OR channel_id_value !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' THEN
    RETURN NEW;
  END IF;
  IF NEW.frozen->>'config_revision' IS NULL
     OR NEW.frozen->>'config_revision' !~ '^[1-9][0-9]*$'
     OR (NEW.frozen->>'config_revision')::NUMERIC > 9223372036854775807 THEN
    RETURN NEW;
  END IF;
  config_revision_value:=(NEW.frozen->>'config_revision')::BIGINT;
  INSERT INTO iot.channel_public_latest(
    gateway_id,station_id,channel_id,config_revision,event_id,observed_at_ms,storage_ts_ms,frozen
  ) VALUES(
    NEW.gateway_id,NEW.station_id,channel_id_value,config_revision_value,NEW.event_id,
    NEW.observed_at_ms,NEW.storage_ts_ms,NEW.frozen
  ) ON CONFLICT(gateway_id,channel_id,config_revision) DO UPDATE SET
    station_id=EXCLUDED.station_id,event_id=EXCLUDED.event_id,
    observed_at_ms=EXCLUDED.observed_at_ms,storage_ts_ms=EXCLUDED.storage_ts_ms,
    frozen=EXCLUDED.frozen
   WHERE EXCLUDED.observed_at_ms>iot.channel_public_latest.observed_at_ms
      OR (EXCLUDED.observed_at_ms=iot.channel_public_latest.observed_at_ms
          AND EXCLUDED.storage_ts_ms>iot.channel_public_latest.storage_ts_ms)
      OR (EXCLUDED.observed_at_ms=iot.channel_public_latest.observed_at_ms
          AND EXCLUDED.storage_ts_ms=iot.channel_public_latest.storage_ts_ms
          AND EXCLUDED.event_id>iot.channel_public_latest.event_id);
  RETURN NEW;
END
$$;
ALTER FUNCTION iot.channel_public_latest_maintain() OWNER TO huahai_channel_read_rpc_owner;
REVOKE ALL ON FUNCTION iot.channel_public_latest_maintain() FROM PUBLIC;
DROP TRIGGER IF EXISTS channel_public_latest_maintain ON iot.channel_ingest;
CREATE TRIGGER channel_public_latest_maintain
  AFTER INSERT OR UPDATE OF state,observed_at_ms,storage_ts_ms ON iot.channel_ingest
  FOR EACH ROW EXECUTE FUNCTION iot.channel_public_latest_maintain();

-- One-time/replay-safe backfill for STORED rows that predate this projection.
INSERT INTO iot.channel_public_latest(
  gateway_id,station_id,channel_id,config_revision,event_id,observed_at_ms,storage_ts_ms,frozen
)
SELECT gateway_id,station_id,channel_id,config_revision,event_id,observed_at_ms,storage_ts_ms,frozen
FROM (
  SELECT DISTINCT ON (gateway_id,channel_id,config_revision)
    gateway_id,station_id,channel_id,config_revision,event_id,
    observed_at_ms,storage_ts_ms,frozen
  FROM (
    SELECT gateway_id,station_id,frozen->>'channel_id' AS channel_id,
      CASE
        WHEN frozen->>'config_revision' ~ '^[1-9][0-9]*$'
             AND (frozen->>'config_revision')::NUMERIC <= 9223372036854775807
          THEN (frozen->>'config_revision')::BIGINT
        ELSE 0
      END AS config_revision,
      event_id,observed_at_ms,storage_ts_ms,frozen
    FROM iot.channel_ingest
    WHERE state='STORED'
      AND frozen->>'channel_id' ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
  ) candidates
  WHERE config_revision>0
  ORDER BY gateway_id,channel_id,config_revision,
    observed_at_ms DESC,storage_ts_ms DESC,event_id DESC
) latest
ON CONFLICT(gateway_id,channel_id,config_revision) DO UPDATE SET
  station_id=EXCLUDED.station_id,event_id=EXCLUDED.event_id,
  observed_at_ms=EXCLUDED.observed_at_ms,storage_ts_ms=EXCLUDED.storage_ts_ms,
  frozen=EXCLUDED.frozen
WHERE EXCLUDED.observed_at_ms>iot.channel_public_latest.observed_at_ms
   OR (EXCLUDED.observed_at_ms=iot.channel_public_latest.observed_at_ms
       AND EXCLUDED.storage_ts_ms>iot.channel_public_latest.storage_ts_ms)
   OR (EXCLUDED.observed_at_ms=iot.channel_public_latest.observed_at_ms
       AND EXCLUDED.storage_ts_ms=iot.channel_public_latest.storage_ts_ms
       AND EXCLUDED.event_id>iot.channel_public_latest.event_id);

DO $$
DECLARE table_name TEXT;
BEGIN
  FOREACH table_name IN ARRAY ARRAY[
    'channel_ingest', 'sensor_configuration_versions',
    'sensor_configuration_state', 'measurement_points', 'stations', 'organizations'
  ] LOOP
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY', table_name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY', table_name);
    EXECUTE format('DROP POLICY IF EXISTS channel_public_read_owner ON iot.%I', table_name);
    EXECUTE format(
      'CREATE POLICY channel_public_read_owner ON iot.%I '
      'FOR SELECT TO huahai_channel_read_rpc_owner USING(true)', table_name
    );
  END LOOP;
END $$;

-- Keep the IAM/RLS helper executable by the definer owner for deployments
-- where the shared policy layer checks function privileges, without using a
-- browser/admin session or inheriting an organization capability.
GRANT EXECUTE ON FUNCTION iam.capability_allows_gateway(UUID),
  iam.capability_allows_station(UUID) TO huahai_channel_read_rpc_owner;

CREATE OR REPLACE FUNCTION service_rpc.sensor_channel_public_read(
  target_station TEXT,
  maximum_per_channel INTEGER DEFAULT 120
)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot
AS $$
DECLARE
  station_uuid UUID;
  now_ms BIGINT;
  active_channel_count INTEGER;
  result JSONB;
BEGIN
  IF target_station IS NULL OR target_station !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR maximum_per_channel IS NULL OR maximum_per_channel < 1
     OR maximum_per_channel > 120 THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANNEL_READ_INVALID';
  END IF;
  SELECT station.station_id
    INTO station_uuid
  FROM iot.stations AS station
  JOIN iot.organizations AS organization
    ON organization.organization_id = station.organization_id
  WHERE station.status = 'ACTIVE'
    AND organization.status = 'ACTIVE'
    AND (station.station_code = target_station OR station.station_id::TEXT = target_station)
  ORDER BY (station.station_code = target_station) DESC, station.station_id
  LIMIT 1;
  IF station_uuid IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  now_ms := floor(extract(epoch FROM clock_timestamp()) * 1000)::BIGINT;

  -- Public current data is deliberately bounded to the active reported
  -- configuration.  A desired revision that has not been ACKed must not
  -- remove the previously reported channels, while a station with no
  -- reported revision returns an empty current projection.
  SELECT count(*)::INTEGER
    INTO active_channel_count
  FROM iot.sensor_configuration_state AS state
  JOIN iot.sensor_configuration_versions AS version
    ON version.gateway_id = state.gateway_id
   AND version.revision = state.reported_revision
   AND version.station_id = station_uuid
  CROSS JOIN LATERAL jsonb_array_elements(version.canonical_payload::JSONB->'devices') AS device_def(value)
  CROSS JOIN LATERAL jsonb_array_elements(device_def.value->'channels') AS channel_def(value)
  WHERE state.reported_revision IS NOT NULL
    AND state.reported_revision > 0
    AND COALESCE((device_def.value->>'enabled')::BOOLEAN, false)
    AND COALESCE((channel_def.value->>'enabled')::BOOLEAN, false);
  IF active_channel_count > 64 THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANNEL_READ_TOO_MANY_CHANNELS';
  END IF;

  WITH current_versions AS MATERIALIZED (
    SELECT state.gateway_id,
           state.reported_revision AS revision,
           version.node_id,
           version.canonical_payload::JSONB AS payload
    FROM iot.sensor_configuration_state AS state
    JOIN iot.sensor_configuration_versions AS version
      ON version.gateway_id = state.gateway_id
     AND version.revision = state.reported_revision
     AND version.station_id = station_uuid
    WHERE state.reported_revision IS NOT NULL
      AND state.reported_revision > 0
  ),
  current_channels AS MATERIALIZED (
    SELECT current_version.gateway_id,
           current_version.revision,
           current_version.node_id,
           device_def.value AS device_def,
           channel_def.value AS channel_def
    FROM current_versions AS current_version
    CROSS JOIN LATERAL jsonb_array_elements(current_version.payload->'devices') AS device_def(value)
    CROSS JOIN LATERAL jsonb_array_elements(device_def.value->'channels') AS channel_def(value)
    WHERE COALESCE((device_def.value->>'enabled')::BOOLEAN, false)
      AND COALESCE((channel_def.value->>'enabled')::BOOLEAN, false)
  ),
  latest_source AS (
    SELECT latest.event_id,
           latest.gateway_id,
           latest.storage_ts_ms,
           latest.observed_at_ms,
           latest.frozen->>'channel_id' AS channel_id,
           COALESCE(current_channel.channel_def->>'channel_key', latest.frozen->>'channel_id') AS channel_key,
           COALESCE(current_channel.device_def->>'asset_id', latest.frozen->>'asset_id') AS asset_id,
           latest.frozen->>'point_id' AS point_id,
           point.name AS point_label,
           metric.code AS metric_code,
           metric.name AS metric_name,
           latest.frozen->>'unit' AS unit,
           latest.frozen->'value' AS value,
           latest.frozen->>'quality' AS quality,
           latest.frozen->>'source_type' AS source_type,
           CASE
             WHEN latest.frozen->>'config_epoch' ~ '^[0-9]+$'
                  AND (latest.frozen->>'config_epoch')::NUMERIC <= 9223372036854775807
               THEN (latest.frozen->>'config_epoch')::BIGINT
             ELSE 0
           END AS config_epoch,
           latest.config_revision AS config_revision,
           CASE
             WHEN latest.frozen->>'binding_revision' ~ '^[0-9]+$'
                  AND (latest.frozen->>'binding_revision')::NUMERIC <= 9223372036854775807
               THEN (latest.frozen->>'binding_revision')::BIGINT
             ELSE 0
           END AS binding_revision,
           CASE
             WHEN latest.frozen->>'interval_seconds' ~ '^[0-9]+$'
                  AND (latest.frozen->>'interval_seconds')::NUMERIC BETWEEN 1 AND 86400
               THEN (latest.frozen->>'interval_seconds')::INTEGER
             ELSE 30
           END AS interval_seconds,
           jsonb_build_object(
             'gateway_id', latest.gateway_id,
             'channel_id', latest.frozen->>'channel_id',
             'channel_key', COALESCE(current_channel.channel_def->>'channel_key', latest.frozen->>'channel_id'),
             'asset_id', COALESCE(current_channel.device_def->>'asset_id', latest.frozen->>'asset_id'),
             'point_id', latest.frozen->>'point_id',
             'point_label', point.name,
             'metric_code', metric.code,
             'metric_name', metric.name,
             'unit', latest.frozen->>'unit',
             'value', latest.frozen->'value',
             'observed_at_ms', latest.observed_at_ms,
             'quality', latest.frozen->>'quality',
             'source_type', latest.frozen->>'source_type',
             'config_epoch', CASE
               WHEN latest.frozen->>'config_epoch' ~ '^[0-9]+$'
                    AND (latest.frozen->>'config_epoch')::NUMERIC <= 9223372036854775807
                 THEN (latest.frozen->>'config_epoch')::BIGINT
               ELSE 0 END,
             'config_revision', latest.config_revision,
             'binding_revision', CASE
               WHEN latest.frozen->>'binding_revision' ~ '^[0-9]+$'
                    AND (latest.frozen->>'binding_revision')::NUMERIC <= 9223372036854775807
                 THEN (latest.frozen->>'binding_revision')::BIGINT
               ELSE 0 END,
             'interval_seconds', CASE
               WHEN latest.frozen->>'interval_seconds' ~ '^[0-9]+$'
                    AND (latest.frozen->>'interval_seconds')::NUMERIC BETWEEN 1 AND 86400
                 THEN (latest.frozen->>'interval_seconds')::INTEGER
               ELSE 30 END
           ) AS item
    FROM iot.channel_public_latest AS latest
    JOIN current_versions AS current_version
      ON current_version.gateway_id = latest.gateway_id
     AND latest.config_revision = current_version.revision
     AND latest.frozen->>'node_id' = current_version.node_id
    JOIN current_channels AS current_channel
      ON current_channel.gateway_id = current_version.gateway_id
     AND current_channel.revision = current_version.revision
     AND current_channel.node_id = current_version.node_id
     AND latest.frozen->>'channel_id' = current_channel.channel_def->>'channel_id'
    LEFT JOIN iot.metric_definitions AS metric
      ON metric.code::TEXT = latest.frozen->>'metric_code'
    LEFT JOIN iot.measurement_points AS point
      ON point.station_id = station_uuid
     AND point.point_id::TEXT = latest.frozen->>'point_id'
    WHERE latest.station_id = station_uuid
      AND latest.frozen->>'gateway_id' = latest.gateway_id::TEXT
      AND jsonb_typeof(latest.frozen->'value') = 'number'
  ),
  latest_rows AS (
    SELECT DISTINCT ON (gateway_id, channel_id)
      gateway_id, channel_id, observed_at_ms, storage_ts_ms, event_id, item
    FROM latest_source
    ORDER BY gateway_id, channel_id, observed_at_ms DESC, storage_ts_ms DESC, event_id DESC
  ),
  trend_source AS (
    SELECT
      channel.event_id,
      channel.gateway_id,
      channel.storage_ts_ms,
      channel.observed_at_ms,
      COALESCE(channel_def.value->>'channel_id', channel.frozen->>'channel_id') AS channel_id,
      COALESCE(channel_def.value->>'channel_key', channel.frozen->>'channel_id') AS channel_key,
      COALESCE(device_def.value->>'asset_id', channel.frozen->>'asset_id') AS asset_id,
      channel.frozen->>'point_id' AS point_id,
      point.name AS point_label,
      metric.code AS metric_code,
      metric.name AS metric_name,
      channel.frozen->>'unit' AS unit,
      channel.frozen->'value' AS value,
      channel.frozen->>'quality' AS quality,
      channel.frozen->>'source_type' AS source_type,
      CASE
        WHEN channel.frozen->>'config_epoch' ~ '^[0-9]+$'
             AND (channel.frozen->>'config_epoch')::NUMERIC <= 9223372036854775807
          THEN (channel.frozen->>'config_epoch')::BIGINT
        ELSE 0
      END AS config_epoch,
      CASE
        WHEN channel.frozen->>'config_revision' ~ '^[1-9][0-9]*$'
             AND (channel.frozen->>'config_revision')::NUMERIC <= 9223372036854775807
          THEN (channel.frozen->>'config_revision')::BIGINT
        ELSE 0
      END AS config_revision,
      CASE
        WHEN channel.frozen->>'binding_revision' ~ '^[0-9]+$'
             AND (channel.frozen->>'binding_revision')::NUMERIC <= 9223372036854775807
          THEN (channel.frozen->>'binding_revision')::BIGINT
        ELSE 0
      END AS binding_revision,
      CASE
        WHEN channel.frozen->>'interval_seconds' ~ '^[0-9]+$'
             AND (channel.frozen->>'interval_seconds')::NUMERIC BETWEEN 1 AND 86400
          THEN (channel.frozen->>'interval_seconds')::INTEGER
        ELSE 30
      END AS interval_seconds,
      jsonb_build_object(
        'gateway_id', channel.gateway_id,
        'channel_id', channel.frozen->>'channel_id',
        'channel_key', COALESCE(channel_def.value->>'channel_key', channel.frozen->>'channel_id'),
        'asset_id', COALESCE(device_def.value->>'asset_id', channel.frozen->>'asset_id'),
        'point_id', channel.frozen->>'point_id',
        'point_label', point.name,
        'metric_code', metric.code,
        'metric_name', metric.name,
        'unit', channel.frozen->>'unit',
        'value', channel.frozen->'value',
        'observed_at_ms', channel.observed_at_ms,
        'quality', channel.frozen->>'quality',
        'source_type', channel.frozen->>'source_type',
        'config_epoch', CASE
          WHEN channel.frozen->>'config_epoch' ~ '^[0-9]+$'
               AND (channel.frozen->>'config_epoch')::NUMERIC <= 9223372036854775807
            THEN (channel.frozen->>'config_epoch')::BIGINT
          ELSE 0 END,
        'config_revision', CASE
          WHEN channel.frozen->>'config_revision' ~ '^[1-9][0-9]*$'
               AND (channel.frozen->>'config_revision')::NUMERIC <= 9223372036854775807
            THEN (channel.frozen->>'config_revision')::BIGINT
          ELSE 0 END,
        'binding_revision', CASE
          WHEN channel.frozen->>'binding_revision' ~ '^[0-9]+$'
               AND (channel.frozen->>'binding_revision')::NUMERIC <= 9223372036854775807
            THEN (channel.frozen->>'binding_revision')::BIGINT
          ELSE 0 END,
        'interval_seconds', CASE
          WHEN channel.frozen->>'interval_seconds' ~ '^[0-9]+$'
               AND (channel.frozen->>'interval_seconds')::NUMERIC BETWEEN 1 AND 86400
            THEN (channel.frozen->>'interval_seconds')::INTEGER
          ELSE 30 END
      ) AS item
    FROM iot.channel_ingest AS channel
    JOIN current_versions AS current_version
      ON current_version.gateway_id = channel.gateway_id
     AND channel.frozen->>'node_id' = current_version.node_id
    JOIN current_channels AS current_channel
      ON current_channel.gateway_id = current_version.gateway_id
     AND current_channel.revision = current_version.revision
     AND current_channel.node_id = current_version.node_id
     AND channel.frozen->>'channel_id' = current_channel.channel_def->>'channel_id'
     AND channel.frozen->>'binding_revision' = current_channel.channel_def->>'binding_revision'
    CROSS JOIN LATERAL (SELECT current_channel.device_def AS value) AS device_def(value)
    CROSS JOIN LATERAL (SELECT current_channel.channel_def AS value) AS channel_def(value)
    LEFT JOIN iot.metric_definitions AS metric
      ON metric.code::TEXT = channel.frozen->>'metric_code'
    LEFT JOIN iot.measurement_points AS point
      ON point.station_id = station_uuid
     AND point.point_id::TEXT = channel.frozen->>'point_id'
    WHERE channel.station_id = station_uuid
      AND channel.state = 'STORED'
      AND channel.frozen->>'station_id' = station_uuid::TEXT
      AND channel.frozen->>'gateway_id' = channel.gateway_id::TEXT
      AND channel.frozen->>'channel_id' = channel_def.value->>'channel_id'
      AND channel.frozen->>'config_revision' ~ '^[1-9][0-9]*$'
      AND (channel.frozen->>'config_revision')::NUMERIC <= 9223372036854775807
      AND channel.observed_at_ms BETWEEN 946684800000 AND 4102444800000
      AND jsonb_typeof(channel.frozen->'value') = 'number'
      AND channel.observed_at_ms BETWEEN greatest(946684800000, now_ms - 21600000) AND now_ms
  ),
  trend_ranked AS (
    SELECT
      trend_source.*,
      row_number() OVER (
        PARTITION BY gateway_id, channel_id ORDER BY observed_at_ms, storage_ts_ms, event_id
      ) AS row_number_value,
      count(*) OVER (PARTITION BY gateway_id, channel_id) AS row_count_value
    FROM trend_source
  ),
  trend_rows AS (
    SELECT item, gateway_id, channel_id, observed_at_ms, storage_ts_ms, event_id
    FROM trend_ranked
    WHERE row_count_value <= maximum_per_channel
       OR (maximum_per_channel = 1 AND row_number_value = row_count_value)
       OR (
         maximum_per_channel > 1
         AND (
           row_number_value = 1
           OR row_number_value = row_count_value
           OR mod(
             (row_number_value - 1) * (maximum_per_channel - 1),
             row_count_value - 1
           ) = 0
         )
       )
  ),
  active_nodes AS (
    SELECT DISTINCT current_version.node_id
    FROM current_versions AS current_version
    JOIN current_channels AS current_channel
      ON current_channel.gateway_id = current_version.gateway_id
     AND current_channel.revision = current_version.revision
     AND current_channel.node_id = current_version.node_id
    WHERE EXISTS (
        SELECT 1
        FROM iot.channel_public_latest AS proof
        WHERE proof.gateway_id = current_version.gateway_id
          AND proof.station_id = station_uuid
          AND proof.config_revision = current_version.revision
          AND proof.frozen->>'station_id' = station_uuid::TEXT
          AND proof.frozen->>'node_id' = current_version.node_id
          AND proof.frozen->>'channel_id' = current_channel.channel_def->>'channel_id'
      )
  )
  SELECT jsonb_build_object(
    'station_id', target_station,
    'latest', COALESCE((
      SELECT jsonb_agg(item ORDER BY observed_at_ms DESC, gateway_id, channel_id)
      FROM latest_rows
    ), '[]'::JSONB),
    'trends', COALESCE((
      SELECT jsonb_agg(item ORDER BY gateway_id, channel_id, observed_at_ms, storage_ts_ms, event_id)
      FROM trend_rows
    ), '[]'::JSONB),
    'active_v2_nodes', COALESCE((
      SELECT jsonb_agg(node_id ORDER BY node_id) FROM active_nodes
    ), '[]'::JSONB)
  ) INTO result;
  IF octet_length(result::TEXT) > 4194304 THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANNEL_READ_RESPONSE_TOO_LARGE';
  END IF;
  RETURN result;
END
$$;

-- UUID callers may use the same fixed contract; the dashboard normally sends
-- station_code because that is the established public station identifier.
CREATE OR REPLACE FUNCTION service_rpc.sensor_channel_public_read(
  target_station UUID,
  maximum_per_channel INTEGER DEFAULT 120
)
RETURNS JSONB
LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot
AS $$
  SELECT service_rpc.sensor_channel_public_read(target_station::TEXT, maximum_per_channel)
$$;

ALTER FUNCTION service_rpc.sensor_channel_public_read(TEXT, INTEGER)
  OWNER TO huahai_channel_read_rpc_owner;
ALTER FUNCTION service_rpc.sensor_channel_public_read(UUID, INTEGER)
  OWNER TO huahai_channel_read_rpc_owner;
REVOKE ALL ON FUNCTION
  service_rpc.sensor_channel_public_read(TEXT, INTEGER),
  service_rpc.sensor_channel_public_read(UUID, INTEGER)
  FROM PUBLIC, huahai_admin_login;
GRANT EXECUTE ON FUNCTION service_rpc.sensor_channel_public_read(TEXT, INTEGER),
  service_rpc.sensor_channel_public_read(UUID, INTEGER)
  TO huahai_runtime;

COMMIT;
