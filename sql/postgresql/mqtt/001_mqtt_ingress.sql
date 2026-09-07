-- Candidate only. Apply explicitly after the deployed 004-020 migration chain.
BEGIN;
CREATE TABLE iot.mqtt_identities (
 gateway_id uuid PRIMARY KEY REFERENCES iot.gateways(gateway_id),
 node_id varchar(128) NOT NULL UNIQUE,
 username text NOT NULL UNIQUE, client_id text NOT NULL UNIQUE,
 credential_version integer NOT NULL CHECK (credential_version > 0),
 status text NOT NULL CHECK (status IN ('PENDING','ACTIVE','REVOKED')),
 sync_status text NOT NULL CHECK (sync_status IN ('PENDING','SYNCED','FAILED')),
 source_policy text NOT NULL DEFAULT 'TEST_ONLY' CHECK (source_policy = 'TEST_ONLY'),
 format_version text NOT NULL DEFAULT 'HH-MQTT-v1' CHECK (format_version = 'HH-MQTT-v1'),
 expires_at timestamptz NOT NULL,
 CHECK (node_id ~ '^[A-Za-z0-9_-]{1,128}$')
);
CREATE TABLE iot.mqtt_bindings (
 inbox_id uuid PRIMARY KEY REFERENCES iot.ingest_messages(message_id),
 observation_key char(64) NOT NULL UNIQUE,
 gateway_id uuid NOT NULL, organization_id uuid NOT NULL, sensor_id uuid NOT NULL,
 credential_version integer NOT NULL,
 tags jsonb NOT NULL, metric_snapshot jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE iot.mqtt_received (
 receive_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 gateway_id uuid NOT NULL REFERENCES iot.mqtt_identities(gateway_id),
 message_id varchar(128) NOT NULL,
 payload_hash char(64) NOT NULL,
 topic text NOT NULL,
 raw_json jsonb NOT NULL,
 inbox_id uuid NOT NULL REFERENCES iot.mqtt_bindings(inbox_id),
 received_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(gateway_id,message_id)
);
CREATE TABLE iot.mqtt_receipts (
 outbox_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 receive_id uuid REFERENCES iot.mqtt_received(receive_id),
 rejection_key char(64) UNIQUE,
 rejection_gateway_id uuid REFERENCES iot.mqtt_identities(gateway_id),
 status text NOT NULL CHECK (status IN ('QUEUED','STORED','REJECTED')),
 topic text NOT NULL, payload jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz,
 UNIQUE(receive_id,status),
 CHECK ((receive_id IS NOT NULL AND rejection_key IS NULL AND rejection_gateway_id IS NULL) OR
        (receive_id IS NULL AND rejection_key IS NOT NULL AND rejection_gateway_id IS NOT NULL
         AND status='REJECTED'))
);
CREATE INDEX mqtt_receipts_pending ON iot.mqtt_receipts(created_at) WHERE sent_at IS NULL;
CREATE TABLE iot.mqtt_rejections (
 rejection_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 topic_hash char(64) NOT NULL, payload_hash char(64) NOT NULL,
 payload_size integer NOT NULL, reason_code varchar(64) NOT NULL,
 received_at timestamptz NOT NULL DEFAULT now()
);
-- This trigger runs within the existing worker's lease-guarded transaction.
-- Revoke PUBLIC execute; security definer avoids broad worker write grants.
CREATE FUNCTION iot.mqtt_inbox_terminal_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, iot AS $$
DECLARE terminal text;
BEGIN
 IF NEW.status IS NOT DISTINCT FROM OLD.status THEN RETURN NEW; END IF;
 terminal := CASE WHEN NEW.status='PROCESSED' THEN 'STORED'
                  WHEN NEW.status IN ('DEAD','REJECTED') THEN 'REJECTED' END;
 IF terminal IS NULL THEN RETURN NEW; END IF;
 INSERT INTO iot.mqtt_receipts(receive_id,status,topic,payload)
 SELECT r.receive_id,terminal,regexp_replace(r.topic,'/telemetry$','/receipts'),
 jsonb_build_object('message_id',r.message_id,'status',terminal,'trace_id',NEW.trace_id)
 FROM iot.mqtt_received r WHERE r.inbox_id=NEW.message_id
 ON CONFLICT(receive_id,status) DO NOTHING;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_inbox_terminal_receipt() FROM PUBLIC;
CREATE TRIGGER mqtt_inbox_terminal_receipt AFTER UPDATE OF status ON iot.ingest_messages
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_inbox_terminal_receipt();
-- Fail closed if any old worker still consumes the shared inbox without frozen tags.
CREATE FUNCTION iot.mqtt_require_snapshot_worker() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, iot AS $$
BEGIN
 IF NEW.status='PROCESSING' AND EXISTS (
     SELECT 1 FROM iot.mqtt_bindings WHERE inbox_id=NEW.message_id)
   AND current_setting('huahai.mqtt_worker',true) IS DISTINCT FROM 'on' THEN
   RAISE EXCEPTION 'MQTT inbox requires snapshot-aware worker';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_require_snapshot_worker() FROM PUBLIC;
CREATE TRIGGER mqtt_require_snapshot_worker BEFORE UPDATE OF status ON iot.ingest_messages
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_require_snapshot_worker();
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_mqtt') THEN
  CREATE ROLE huahai_mqtt NOLOGIN;
 END IF;
END $$;
GRANT USAGE ON SCHEMA iot TO huahai_mqtt;
GRANT USAGE ON SCHEMA iam TO huahai_mqtt;
GRANT EXECUTE ON FUNCTION iam.capability_allows(uuid,uuid),
 iam.capability_allows_station(uuid),iam.capability_allows_gateway(uuid),
 iam.capability_allows_sensor(uuid) TO huahai_mqtt;
GRANT SELECT ON iot.mqtt_identities,iot.gateways,iot.stations,iot.organizations,
 iot.sensors,iot.metric_definitions,iot.production_batches,iot.sensor_calibrations TO huahai_mqtt;
-- Row locks require UPDATE privileges. Dedicated service has no credentials UI.
GRANT UPDATE(gateway_id) ON iot.mqtt_identities,iot.gateways TO huahai_mqtt;
GRANT UPDATE(station_id) ON iot.stations TO huahai_mqtt;
GRANT UPDATE(organization_id) ON iot.organizations TO huahai_mqtt;
GRANT UPDATE(sensor_id) ON iot.sensors TO huahai_mqtt;
GRANT UPDATE(calibration_id) ON iot.sensor_calibrations TO huahai_mqtt;
GRANT UPDATE(code) ON iot.metric_definitions TO huahai_mqtt;
GRANT UPDATE(batch_id) ON iot.production_batches TO huahai_mqtt;
GRANT SELECT,INSERT ON iot.ingest_messages TO huahai_mqtt;
GRANT UPDATE(message_id) ON iot.ingest_messages TO huahai_mqtt;
GRANT SELECT,INSERT ON iot.mqtt_bindings,iot.mqtt_received,iot.mqtt_rejections TO huahai_mqtt;
GRANT SELECT,INSERT,UPDATE ON iot.mqtt_receipts TO huahai_mqtt;
GRANT SELECT ON iot.mqtt_bindings TO huahai_worker;
-- Independent RLS reader policies; no membership in privileged runtime/admin roles.
CREATE POLICY mqtt_read ON iot.organizations FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_read ON iot.stations FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_read ON iot.gateways FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_read ON iot.sensors FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_read ON iot.production_batches FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_read ON iot.sensor_calibrations FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_lock ON iot.organizations FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_lock ON iot.stations FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_lock ON iot.gateways FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_lock ON iot.sensors FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_lock ON iot.production_batches FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_lock ON iot.sensor_calibrations FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_inbox_read ON iot.ingest_messages FOR SELECT TO huahai_mqtt USING(true);
CREATE POLICY mqtt_inbox_lock ON iot.ingest_messages FOR UPDATE TO huahai_mqtt USING(true) WITH CHECK(false);
CREATE POLICY mqtt_inbox_insert ON iot.ingest_messages FOR INSERT TO huahai_mqtt
WITH CHECK(source_type='TEST_GENERATOR' AND EXISTS (
 SELECT 1 FROM iot.mqtt_identities i WHERE i.node_id=ingest_messages.node_id
 AND i.status='ACTIVE' AND i.sync_status='SYNCED' AND i.expires_at>now()));
-- UPDATE column grants above exist solely for SELECT ... FOR SHARE. The role
-- must never execute actual metadata/inbox mutation through those grants.
CREATE FUNCTION iot.mqtt_deny_direct_update() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF pg_has_role(current_user,'huahai_mqtt','member') AND NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolsuper) THEN
   RAISE EXCEPTION 'MQTT role may lock but cannot mutate existing metadata';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_deny_direct_update() FROM PUBLIC;
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.mqtt_identities
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.gateways
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.stations
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.organizations
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.sensors
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.sensor_calibrations
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.metric_definitions
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE ON iot.production_batches
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
CREATE TRIGGER mqtt_no_update BEFORE UPDATE OF message_id ON iot.ingest_messages
FOR EACH ROW EXECUTE FUNCTION iot.mqtt_deny_direct_update();
COMMIT;
-- Rollback application behavior without deleting accepted facts:
-- stop mqtt ingest first, drain queued MQTT messages using snapshot-aware worker;
-- DROP TRIGGER mqtt_inbox_terminal_receipt ON iot.ingest_messages;
-- DROP TRIGGER mqtt_require_snapshot_worker ON iot.ingest_messages;
-- REVOKE huahai_mqtt FROM <dedicated_service_login>; retain tables for audit.
