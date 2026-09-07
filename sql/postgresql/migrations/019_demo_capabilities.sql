\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='018_demo_planned_sites'
 AND status='APPLIED' AND contract_checksum=encode(public.digest('018_demo_planned_sites:v1:2026-09-05','sha256'),'hex'))
 THEN RAISE EXCEPTION '019 requires exact applied 018'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='019_demo_capabilities'
 AND contract_checksum<>encode(public.digest('019_demo_capabilities:v1:2026-09-05','sha256'),'hex'))
 THEN RAISE EXCEPTION '019 checksum mismatch'; END IF;
END $$;
CREATE OR REPLACE FUNCTION iot.valid_demo_capability(doc jsonb, cat text, ts timestamptz)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
DECLARE f jsonb; n jsonb;
BEGIN
 IF NOT coalesce(jsonb_typeof(doc)='object' AND doc->>'category'=cat
 AND doc->>'source_type'='TEST_GENERATOR' AND doc->>'data_truth'='TEST_ONLY'
 AND doc->'scenario_only'='true'::jsonb AND jsonb_typeof(doc->'fields')='array'
 AND jsonb_typeof(doc->'summary')='string' AND jsonb_typeof(doc->'label')='string'
 AND (doc->>'observed_at')::timestamptz=ts
 AND (doc->>'interval_seconds')::int=CASE cat WHEN 'soil' THEN 1800 WHEN 'feed' THEN 900
 WHEN 'image' THEN 1800 WHEN 'remote' THEN 21600 ELSE 300 END,false) THEN RETURN false; END IF;
 IF jsonb_array_length(doc->'fields') NOT BETWEEN 1 AND 12 THEN RETURN false; END IF;
 FOR f IN SELECT value FROM jsonb_array_elements(doc->'fields') LOOP
  IF NOT coalesce(jsonb_typeof(f->'label')='string' AND jsonb_typeof(f->'unit')='string'
   AND ((f->>'key' ~ ('^demo\.'||cat||'\.[a-z_]+$') AND jsonb_typeof(f->'value')='number' AND NOT f ? 'protocol_code')
    OR (f->>'key' = 'protocol.'||(f->>'protocol_code') AND jsonb_typeof(f->'protocol_code')='number'
     AND f->'value'='null'::jsonb)),false) THEN RETURN false; END IF;
 END LOOP;
 IF doc ? 'preview' THEN
  IF NOT coalesce(doc->'preview'->>'kind'=CASE cat WHEN 'image' THEN 'image_grid' WHEN 'remote' THEN 'remote_grid'
   WHEN 'sonar' THEN 'sonar_points' ELSE '' END AND jsonb_typeof(doc->'preview'->'values')='array',false)
   THEN RETURN false; END IF;
  IF jsonb_array_length(doc->'preview'->'values') NOT BETWEEN 1 AND 144 THEN RETURN false; END IF;
  FOR n IN SELECT value FROM jsonb_array_elements(doc->'preview'->'values') LOOP
   IF jsonb_typeof(n)<>'number' OR n::text::numeric NOT BETWEEN 0 AND 1 THEN RETURN false; END IF;
  END LOOP;
 END IF;
 RETURN true;
 EXCEPTION WHEN OTHERS THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION iot.valid_demo_capability(jsonb,text,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.valid_demo_capability(jsonb,text,timestamptz) TO huahai_runtime,huahai_admin_rpc_owner;
CREATE TABLE IF NOT EXISTS iot.demo_capability_snapshots(
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 category text NOT NULL CHECK(category IN ('soil','water','feed','air','climate','sonar','image','remote')),
 observed_at timestamptz NOT NULL,
 payload jsonb NOT NULL CHECK(iot.valid_demo_capability(payload,category,observed_at)),
 PRIMARY KEY(station_id,category)
);
ALTER TABLE iot.demo_capability_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.demo_capability_snapshots FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.demo_capability_snapshots FROM PUBLIC;
DROP POLICY IF EXISTS demo_runtime_scope ON iot.demo_capability_snapshots;
CREATE POLICY demo_runtime_scope ON iot.demo_capability_snapshots TO huahai_runtime
 USING(EXISTS(SELECT 1 FROM iot.stations st WHERE st.station_id=demo_capability_snapshots.station_id
 AND st.station_code IN ('yangjiang_station_01','huizhou_station_01','maoming_station_01')
 AND st.source_type='TEST_GENERATOR' AND st.data_truth='TEST_ONLY' AND NOT st.field_telemetry_verified))
 WITH CHECK(EXISTS(SELECT 1 FROM iot.stations st WHERE st.station_id=demo_capability_snapshots.station_id
 AND st.station_code IN ('yangjiang_station_01','huizhou_station_01','maoming_station_01')
 AND st.source_type='TEST_GENERATOR' AND st.data_truth='TEST_ONLY' AND NOT st.field_telemetry_verified));
DROP POLICY IF EXISTS demo_admin_scope ON iot.demo_capability_snapshots;
CREATE POLICY demo_admin_scope ON iot.demo_capability_snapshots FOR SELECT TO huahai_admin_rpc_owner,huahai_admin_data_rpc_owner
 USING(EXISTS(SELECT 1 FROM iot.stations st WHERE st.station_id=demo_capability_snapshots.station_id
 AND st.station_code IN ('yangjiang_station_01','huizhou_station_01','maoming_station_01')
 AND st.data_truth='TEST_ONLY' AND st.source_type='TEST_GENERATOR' AND NOT st.field_telemetry_verified
 AND iam.capability_allows(st.organization_id,st.station_id)));
GRANT SELECT,INSERT,UPDATE ON iot.demo_capability_snapshots TO huahai_runtime;
GRANT SELECT ON iot.demo_capability_snapshots TO huahai_admin_rpc_owner,huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION iot.demo_capabilities_for_station(target uuid)
RETURNS jsonb LANGUAGE SQL STABLE SECURITY INVOKER SET search_path=pg_catalog,iot AS $$
 SELECT coalesce(jsonb_agg(d.payload ORDER BY array_position(ARRAY['soil','water','feed','air','climate','sonar','image','remote'],d.category)),'[]'::jsonb)
 FROM iot.demo_capability_snapshots d JOIN iot.stations st USING(station_id)
 WHERE d.station_id=target AND st.station_code IN ('yangjiang_station_01','huizhou_station_01','maoming_station_01')
 AND st.source_type='TEST_GENERATOR' AND st.data_truth='TEST_ONLY' AND NOT st.field_telemetry_verified
$$;
REVOKE ALL ON FUNCTION iot.demo_capabilities_for_station(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.demo_capabilities_for_station(uuid) TO huahai_runtime,huahai_admin_rpc_owner,huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.station_json(row_value iot.stations)
RETURNS JSONB LANGUAGE SQL STABLE SET search_path = pg_catalog, iot AS $$
 SELECT jsonb_build_object(
    'station_id', row_value.station_id, 'organization_id', row_value.organization_id,
    'station_code', row_value.station_code, 'name', row_value.name,
    'station_type', row_value.station_type, 'subtype', row_value.subtype,
    'province', row_value.province, 'city', row_value.city, 'district', row_value.district,
    'latitude', row_value.latitude, 'longitude', row_value.longitude,
    'status', row_value.status, 'source_type', row_value.source_type,
    'data_truth', row_value.data_truth, 'truth_label', row_value.truth_label,
    'field_telemetry_verified', row_value.field_telemetry_verified,
    'gateway_count', (SELECT count(*) FROM iot.gateways WHERE station_id = row_value.station_id),
    'sensor_count', (SELECT count(*) FROM iot.sensors AS sensor
      JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
      WHERE gateway.station_id = row_value.station_id),
    'batch_count', (SELECT count(*) FROM iot.production_batches
      WHERE station_id = row_value.station_id),
    'version', row_value.version,
    'demo_capabilities', iot.demo_capabilities_for_station(row_value.station_id)
 )
$$;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('019_demo_capabilities',encode(public.digest('019_demo_capabilities:v1:2026-09-05','sha256'),'hex'),
 'APPLIED',now(),now(),'{"test_only":true,"stations":3,"categories":8,"production_protocol_unchanged":true}'::jsonb)
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at;
COMMIT;
