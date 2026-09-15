-- Additive rollout switch. Installing this migration does not enable it.
BEGIN;
CREATE TABLE iot.simple_device_management (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 enabled boolean NOT NULL DEFAULT false,
 changed_at timestamptz NOT NULL DEFAULT now(),
 reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 1 AND 1024)
);
INSERT INTO iot.simple_device_management(singleton,enabled,reason)
 VALUES(true,false,'Deployment pending: authenticated direct management approved by user');
REVOKE ALL ON iot.simple_device_management FROM PUBLIC;

CREATE FUNCTION iot.simple_device_management_enabled() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT coalesce((SELECT enabled FROM iot.simple_device_management WHERE singleton),false)
$$;
REVOKE ALL ON FUNCTION iot.simple_device_management_enabled() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.simple_device_management_enabled()
 TO huahai_admin_rpc_owner,huahai_admin_data_rpc_owner,huahai_mqtt,huahai_mqtt_provisioner;

-- Keep state transitions, revoked-state checks and all field constraints.
-- Only remove calibration as a prerequisite in explicitly enabled mode.
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('iot.enforce_sensor_state()'::regprocedure);
 marker:='IF NEW.status=''ACTIVE'' AND NOT (';
 IF position(marker IN definition)=0 THEN
   RAISE EXCEPTION '011 sensor state baseline mismatch';
 END IF;
 EXECUTE replace(definition,marker,
   'IF NEW.status=''ACTIVE'' AND NOT iot.simple_device_management_enabled() AND NOT (');
END $$;
COMMIT;
