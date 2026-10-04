-- Read existing admission rules before configuration publication. No registry,
-- station, identity, queue, or historical configuration is reclassified.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

CREATE FUNCTION iot.sensor_configuration_metric_check(target uuid, body jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,iam AS $$
DECLARE site iot.stations%ROWTYPE; device jsonb; channel jsonb; output jsonb;
DECLARE metric iot.metric_definitions%ROWTYPE;
BEGIN
 IF NOT iam.capability_allows_gateway(target) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT s.* INTO site FROM iot.gateways g JOIN iot.stations s USING(station_id)
  WHERE g.gateway_id=target FOR SHARE OF s;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF body IS NULL OR jsonb_typeof(body) IS DISTINCT FROM 'object'
  OR octet_length(body::text)>65536
  OR jsonb_typeof(body->'devices') IS DISTINCT FROM 'array' THEN
  RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 FOR device IN SELECT value FROM jsonb_array_elements(body->'devices') LOOP
  IF jsonb_typeof(device) IS DISTINCT FROM 'object'
   OR jsonb_typeof(device->'enabled') IS DISTINCT FROM 'boolean'
   OR jsonb_typeof(device->'channels') IS DISTINCT FROM 'array'
   OR jsonb_typeof(device->'template'->'outputs') IS DISTINCT FROM 'array' THEN
   RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
  IF device->'enabled'='false'::jsonb THEN CONTINUE; END IF;
  FOR channel IN SELECT value FROM jsonb_array_elements(device->'channels') LOOP
   IF jsonb_typeof(channel) IS DISTINCT FROM 'object'
    OR jsonb_typeof(channel->'enabled') IS DISTINCT FROM 'boolean' THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
   IF channel->'enabled'='false'::jsonb THEN CONTINUE; END IF;
   SELECT value INTO output FROM jsonb_array_elements(device->'template'->'outputs')
    WHERE value->>'channel_key'=channel->>'channel_key';
   IF output IS NULL OR jsonb_typeof(output->'metric_code') IS DISTINCT FROM 'number'
    OR output->>'metric_code' !~ '^[0-9]{5}$'
    OR jsonb_typeof(output->'unit') IS DISTINCT FROM 'string' THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
   SELECT * INTO metric FROM iot.metric_definitions
    WHERE code=(output->>'metric_code')::int FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:CONFIG_METRIC_UNAVAILABLE'; END IF;
   IF (site.station_type=ANY(metric.allowed_station_types)) IS DISTINCT FROM true THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFIG_METRIC_STATION_MISMATCH'; END IF;
   IF metric.unit IS DISTINCT FROM output->>'unit' THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFIG_METRIC_UNIT_MISMATCH'; END IF;
   -- Same narrow EC pilot as metric_admitted_for_frozen_sample(). Templates
   -- still require their existing immutable publication check; this function
   -- neither publishes templates nor upgrades quality/automatic control.
   IF metric.registry_status='ACTIVE'
    OR (metric.registry_status='TEST_ONLY' AND site.source_type='TEST_GENERATOR'
      AND site.data_truth='TEST_ONLY' AND NOT site.field_telemetry_verified)
    OR (metric.registry_status='PENDING_CONFIRMATION' AND metric.code=41204
      AND site.source_type='DEVICE' AND site.data_truth='FIELD_UNVERIFIED'
      AND NOT site.field_telemetry_verified) THEN CONTINUE; END IF;
   RAISE EXCEPTION 'HUAI_REASON:CONFIG_METRIC_UNAVAILABLE';
  END LOOP;
 END LOOP;
 RETURN true;
END $$;
ALTER FUNCTION iot.sensor_configuration_metric_check(uuid,jsonb)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION iot.sensor_configuration_metric_check(uuid,jsonb) FROM PUBLIC,huahai_admin_login;

CREATE FUNCTION admin_rpc.sensor_configuration_metric_preview(target uuid, body jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,iam AS $$
BEGIN
 PERFORM iam.require_capability('gateway.read');
 RETURN iot.sensor_configuration_metric_check(target,body);
END $$;
ALTER FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb) TO huahai_admin_login;

-- Keep the original function, audit, CAS, immutable history, and idempotency.
-- Replays return before this check. Old binaries cannot bypass the save check.
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid)'::regprocedure);
 marker:=' INSERT INTO iot.sensor_configuration_state(gateway_id) VALUES(target) ON CONFLICT DO NOTHING;';
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '019 configuration-save baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,
  E' PERFORM iot.sensor_configuration_metric_check(target,body);\n'||marker);
END $$;
COMMIT;
