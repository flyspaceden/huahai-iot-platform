-- Candidate only: dedicated operator-approved provisioning; not an HTTP API.
BEGIN;
ALTER TABLE iot.mqtt_identities ADD COLUMN approval_id uuid,
 ADD COLUMN last_sync_error text, ADD COLUMN synced_at timestamptz,
 ADD COLUMN desired_hash char(64);
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_mqtt_provisioner') THEN
  CREATE ROLE huahai_mqtt_provisioner NOLOGIN;
 END IF;
END $$;
GRANT USAGE ON SCHEMA iot TO huahai_mqtt_provisioner;
GRANT SELECT,INSERT,UPDATE ON iot.mqtt_identities TO huahai_mqtt_provisioner;
GRANT SELECT ON iot.gateways,iot.stations,iot.organizations TO huahai_mqtt_provisioner;
CREATE POLICY mqtt_provision_read ON iot.gateways FOR SELECT
 TO huahai_mqtt_provisioner USING(true);
CREATE POLICY mqtt_provision_read ON iot.stations FOR SELECT
 TO huahai_mqtt_provisioner USING(true);
CREATE POLICY mqtt_provision_read ON iot.organizations FOR SELECT
 TO huahai_mqtt_provisioner USING(true);
COMMIT;
