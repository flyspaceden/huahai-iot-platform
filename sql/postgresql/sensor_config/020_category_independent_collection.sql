-- Business category is descriptive, not collection admission. Preserve metric
-- versions, scope, provenance, quality, calibration approval and sensor identity.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$ DECLARE definition text; marker text; replacement text; item record; BEGIN
 definition:=pg_get_functiondef('iot.enforce_single_active_sensor_per_station_metric()'::regprocedure);
 marker:=$old$  IF permitted_station_types IS NULL
     OR cardinality(permitted_station_types) = 0
     OR NOT (target_station_type = ANY(permitted_station_types)) THEN
    RAISE EXCEPTION 'metric is not allowed for the gateway station type';
  END IF;$old$;
 replacement:=$new$  IF permitted_station_types IS NULL THEN
    RAISE EXCEPTION 'sensor metric must be registered';
  END IF;$new$;
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '020 sensor guard baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,replacement);

 FOR item IN SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname='admin_rpc' AND p.proname IN
   ('assert_calibration_request','create_calibration_change_request') LOOP
  definition:=pg_get_functiondef(item.oid);
  marker:=' AND station_value.station_type=ANY(metric.allowed_station_types)';
  IF position(marker IN definition)=0 THEN RAISE EXCEPTION '020 calibration baseline mismatch'; END IF;
  EXECUTE replace(definition,marker,'');
 END LOOP;

 -- 019 is a separate candidate. Also work on an existing installation that
 -- has not received it, but remove its old category gate when it is present.
 IF to_regprocedure('iot.sensor_configuration_metric_check(uuid,jsonb)') IS NOT NULL THEN
  definition:=pg_get_functiondef('iot.sensor_configuration_metric_check(uuid,jsonb)'::regprocedure);
  marker:=$old$   IF (site.station_type=ANY(metric.allowed_station_types)) IS DISTINCT FROM true THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFIG_METRIC_STATION_MISMATCH'; END IF;$old$;
  IF position(marker IN definition)>0 THEN
   EXECUTE replace(definition,marker,'');
  ELSIF position('allowed_station_types' IN definition)>0
    OR position('CONFIG_METRIC_UNIT_MISMATCH' IN definition)=0
    OR position('CONFIG_METRIC_UNAVAILABLE' IN definition)=0 THEN
   RAISE EXCEPTION '020 preflight baseline mismatch';
  END IF;
 END IF;
END $$;
COMMIT;
