-- Additive preparation only: does not enable DEVICE identities or broaden RLS.
-- No application role may mint admissions. A reviewed enrollment RPC is required.
BEGIN;
CREATE TABLE iot.mqtt_device_admissions (
 admission_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 request_id uuid NOT NULL UNIQUE REFERENCES iot.mqtt_admin_requests(id),
 gateway_id uuid NOT NULL REFERENCES iot.mqtt_identities(gateway_id),
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
 node_id varchar(128) NOT NULL CHECK(node_id ~ '^[A-Za-z0-9_-]{1,128}$'),
 credential_version integer NOT NULL CHECK(credential_version>0),
 approved_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
 revoked_at timestamptz,
 UNIQUE(gateway_id,credential_version),
 CHECK(revoked_at IS NULL OR revoked_at>=approved_at)
);
REVOKE ALL ON iot.mqtt_device_admissions FROM PUBLIC,huahai_admin_login,
 huahai_mqtt,huahai_mqtt_provisioner,huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.mqtt_device_admissions TO huahai_mqtt,huahai_mqtt_provisioner;
-- SELECT FOR SHARE needs a column UPDATE privilege, but the trigger forbids
-- direct mutations by the ingest role; privileges do not authorize revocation.
GRANT UPDATE(admission_id) ON iot.mqtt_device_admissions TO huahai_mqtt;

CREATE FUNCTION iot.mqtt_admission_evidence_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
DECLARE evidence iot.mqtt_admin_requests%ROWTYPE;
BEGIN
 IF TG_OP='UPDATE' THEN
  IF pg_has_role(current_user,'huahai_mqtt','member') THEN
   RAISE EXCEPTION 'MQTT admission is read only for ingest';
  END IF;
  IF (to_jsonb(NEW)-'revoked_at') IS DISTINCT FROM (to_jsonb(OLD)-'revoked_at')
     OR OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL THEN
   RAISE EXCEPTION 'MQTT admission evidence is immutable';
  END IF;
  RETURN NEW;
 END IF;
 SELECT * INTO evidence FROM iot.mqtt_admin_requests WHERE id=NEW.request_id FOR SHARE;
 IF NOT FOUND OR evidence.source_policy<>'DEVICE' OR evidence.status<>'APPLIED'
    OR evidence.action NOT IN ('ENROLL','ROTATE')
    OR evidence.gateway_id<>NEW.gateway_id OR evidence.station_id<>NEW.station_id
    OR evidence.expected_version+1<>NEW.credential_version
    OR evidence.reviewed_at IS DISTINCT FROM NEW.approved_at
    OR evidence.approved_expires_at IS DISTINCT FROM NEW.expires_at
    OR evidence.reviewer_id IS NULL OR evidence.reviewer_id=evidence.actor_id
    OR NEW.approved_at>clock_timestamp() OR NEW.expires_at<=clock_timestamp() THEN
  RAISE EXCEPTION 'MQTT device approval evidence mismatch';
 END IF;
 PERFORM 1 FROM iot.mqtt_identities i
 JOIN iot.gateways g USING(gateway_id) JOIN iot.stations s USING(station_id)
 JOIN iot.organizations o USING(organization_id)
 WHERE i.gateway_id=NEW.gateway_id AND i.source_policy='DEVICE'
   AND i.approval_id=NEW.request_id AND i.credential_version=NEW.credential_version
   AND i.node_id=NEW.node_id AND g.node_id=NEW.node_id
   AND g.station_id=NEW.station_id AND s.organization_id=NEW.organization_id
   AND i.expires_at=NEW.expires_at AND i.status='ACTIVE' AND i.sync_status='SYNCED'
   AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND o.status='ACTIVE'
   AND s.source_type='DEVICE' AND s.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
   AND o.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
 FOR SHARE OF i,g,s,o;
 IF NOT FOUND THEN RAISE EXCEPTION 'MQTT device binding mismatch'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_admission_evidence_guard() FROM PUBLIC;
CREATE TRIGGER mqtt_admission_evidence_guard BEFORE INSERT OR UPDATE
 ON iot.mqtt_device_admissions FOR EACH ROW EXECUTE FUNCTION iot.mqtt_admission_evidence_guard();
COMMIT;
