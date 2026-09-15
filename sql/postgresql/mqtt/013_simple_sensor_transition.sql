-- Complete the authenticated RPC side of 011's calibration/activation split.
BEGIN;
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.transition_sensor(text,bigint,text,timestamp with time zone,jsonb)'::regprocedure);
 marker:=$old$IF target_status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.sensor_calibrations AS calibration$old$;
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '013 sensor RPC baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,$new$IF target_status = 'ACTIVE' AND NOT iot.simple_device_management_enabled() AND NOT EXISTS (
    SELECT 1 FROM iot.sensor_calibrations AS calibration$new$);
END $$;
COMMIT;
