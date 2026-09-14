-- Execute reviewed DEVICE identities without reclassifying historical tests.
BEGIN;
ALTER TABLE iot.mqtt_identities DROP CONSTRAINT mqtt_identities_source_policy_check;
ALTER TABLE iot.mqtt_identities ADD CONSTRAINT mqtt_identities_source_policy_check
 CHECK(source_policy IN ('TEST_ONLY','DEVICE'));
CREATE FUNCTION iot.mqtt_identity_source_immutable() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
 IF NEW.source_policy IS DISTINCT FROM OLD.source_policy THEN
  RAISE EXCEPTION 'MQTT identity source policy is immutable';
 END IF; RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_identity_source_immutable() FROM PUBLIC;
CREATE TRIGGER mqtt_identity_source_immutable BEFORE UPDATE ON iot.mqtt_identities
 FOR EACH ROW EXECUTE FUNCTION iot.mqtt_identity_source_immutable();

CREATE FUNCTION iot.mqtt_node_source(node text) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT CASE
 WHEN i.source_policy='TEST_ONLY' AND s.data_truth='TEST_ONLY'
   AND s.source_type='TEST_GENERATOR' AND NOT s.field_telemetry_verified THEN 'TEST_GENERATOR'
 WHEN i.source_policy='DEVICE' AND s.source_type='DEVICE'
   AND ((s.data_truth='FIELD_UNVERIFIED' AND NOT s.field_telemetry_verified)
     OR (s.data_truth='FIELD_VERIFIED' AND s.field_telemetry_verified))
   AND o.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
   AND EXISTS(SELECT 1 FROM iot.mqtt_device_admissions a
     WHERE a.gateway_id=i.gateway_id AND a.request_id=i.approval_id
     AND a.node_id=i.node_id AND a.credential_version=i.credential_version
     AND a.station_id=s.station_id AND a.organization_id=o.organization_id
     AND a.expires_at=i.expires_at AND a.revoked_at IS NULL
     AND a.approved_at<=clock_timestamp() AND a.expires_at>clock_timestamp()) THEN 'DEVICE'
 END
 FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
 JOIN iot.stations s USING(station_id) JOIN iot.organizations o USING(organization_id)
 WHERE i.node_id=node AND g.node_id=node AND i.status='ACTIVE' AND i.sync_status='SYNCED'
 AND i.expires_at>clock_timestamp() AND i.format_version='HH-MQTT-v1'
 AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND o.status='ACTIVE'
$$;
REVOKE ALL ON FUNCTION iot.mqtt_node_source(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_node_source(text) TO huahai_mqtt;
DROP POLICY mqtt_inbox_insert ON iot.ingest_messages;
CREATE POLICY mqtt_inbox_insert ON iot.ingest_messages FOR INSERT TO huahai_mqtt
 WITH CHECK(source_type=iot.mqtt_node_source(node_id));

CREATE FUNCTION iot.mqtt_finalize_device_admission(target uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE q iot.mqtt_admin_requests%ROWTYPE;
BEGIN
 SELECT * INTO q FROM iot.mqtt_admin_requests WHERE id=target FOR SHARE;
 IF NOT FOUND OR q.source_policy<>'DEVICE' OR q.status<>'APPLIED' THEN
  RAISE EXCEPTION 'DEVICE request not applied';
 END IF;
 IF q.action='REVOKE' THEN RETURN; END IF;
 INSERT INTO iot.mqtt_device_admissions(request_id,gateway_id,station_id,organization_id,
   node_id,credential_version,approved_at,expires_at)
 SELECT q.id,i.gateway_id,g.station_id,s.organization_id,i.node_id,i.credential_version,
   q.reviewed_at,q.approved_expires_at
 FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
 JOIN iot.stations s USING(station_id)
 WHERE i.gateway_id=q.gateway_id AND i.approval_id=q.id
 ON CONFLICT(request_id) DO NOTHING;
 IF NOT EXISTS(SELECT 1 FROM iot.mqtt_device_admissions WHERE request_id=q.id) THEN
  RAISE EXCEPTION 'DEVICE admission not created';
 END IF;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_finalize_device_admission(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_finalize_device_admission(uuid) TO huahai_mqtt_provisioner;

DO $$ DECLARE definition text; fragment text; BEGIN
 definition:=pg_get_functiondef('iot.mqtt_check_rate_limit(text)'::regprocedure);
 fragment:=$old$AND i.source_policy='TEST_ONLY' AND i.format_version='HH-MQTT-v1'
 AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND o.status='ACTIVE'
 AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR'
 AND NOT s.field_telemetry_verified$old$;
 IF position(fragment IN definition)=0 THEN RAISE EXCEPTION '009 rate limit baseline mismatch'; END IF;
 EXECUTE replace(definition,fragment,'AND iot.mqtt_node_source(i.node_id) IS NOT NULL');
END $$;
COMMIT;
