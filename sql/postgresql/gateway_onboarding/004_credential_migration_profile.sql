-- After MQTT 014 and the existing sensor/onboarding chain. No field backfill.
BEGIN;
GRANT SELECT ON iot.sensor_control_hello_events,iot.sensor_control_state TO huahai_gateway_onboarding_worker;
CREATE POLICY credential_profile_read ON iot.sensor_control_hello_events
 TO huahai_gateway_onboarding_worker USING(true);
CREATE POLICY credential_profile_read ON iot.sensor_control_state
 TO huahai_gateway_onboarding_worker USING(true);
CREATE FUNCTION service_rpc.credential_migration_profile(target uuid) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT jsonb_build_object('hardware_sha256',s.hardware_hash,'control_epoch',h.control_epoch)
 FROM iot.mqtt_admin_requests q JOIN iot.gateway_onboardings s ON s.gateway_id=q.gateway_id
 JOIN iot.sensor_control_state h ON h.gateway_id=q.gateway_id
 JOIN iot.mqtt_identities identity ON identity.gateway_id=q.gateway_id
 JOIN LATERAL(SELECT capabilities FROM iot.sensor_control_hello_events e
   WHERE e.gateway_id=q.gateway_id ORDER BY e.received_at DESC LIMIT 1) hello ON true
 WHERE q.id=target AND s.phase='READY' AND s.hardware_hash ~ '^[0-9a-f]{64}$'
   AND s.control_epoch=h.control_epoch AND (h.last_hello_at>clock_timestamp()-interval '2 minutes'
     OR identity.expires_at<=clock_timestamp())
   AND hello.capabilities->>'credential_migration'='HH-CREDENTIAL-MIGRATION-v1'
   AND hello.capabilities->>'local_health'='HEALTHY'
   AND hello.capabilities->>'credential_root'='HH-CREDENTIAL-ROOT-v1'
 ORDER BY s.ready_at DESC LIMIT 1
$$;
ALTER FUNCTION service_rpc.credential_migration_profile(uuid) OWNER TO huahai_gateway_onboarding_worker;
REVOKE ALL ON FUNCTION service_rpc.credential_migration_profile(uuid) FROM PUBLIC;
GRANT USAGE ON SCHEMA service_rpc TO huahai_mqtt_provisioner;
GRANT EXECUTE ON FUNCTION service_rpc.credential_migration_profile(uuid) TO huahai_mqtt_provisioner;
GRANT USAGE ON SCHEMA iot TO huahai_config_dispatch;
GRANT EXECUTE ON FUNCTION iot.mqtt_credential_proof_candidate(uuid),
 iot.mqtt_record_credential_proof(uuid,text) TO huahai_config_dispatch;
-- A cancelled FIRST install can repeat its private installer. This exception
-- can never apply to a gateway that has ever reached READY or explicit REVOKE.
CREATE FUNCTION iot.mqtt_initial_retry_authorized(target uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT EXISTS(SELECT 1 FROM iot.mqtt_admin_requests q
 JOIN iot.gateway_onboardings s ON s.mqtt_request_id=q.id
 JOIN iot.gateway_onboardings prior ON prior.id=s.previous_session_id
 JOIN iot.mqtt_admin_requests original ON original.id=s.previous_approval_id
 JOIN iot.mqtt_identities i ON i.gateway_id=q.gateway_id
 WHERE q.id=target AND q.source_policy='DEVICE' AND q.action='ROTATE'
   AND q.status IN ('APPROVED','APPLYING') AND iot.mqtt_request_review_valid(q.id)
   AND q.approved_expires_at>clock_timestamp()
   AND s.phase='PROVISIONING' AND s.actor_id=q.actor_id AND prior.actor_id=s.actor_id
   AND s.gateway_id=prior.gateway_id AND s.gateway_id=q.gateway_id
   AND s.station_id=prior.station_id AND s.station_id=q.station_id
   AND prior.phase IN ('CANCELLED','EXPIRED') AND prior.ready_at IS NULL
   AND original.action IN ('ENROLL','ROTATE') AND original.status='APPLIED'
   AND s.hardware_hash=prior.hardware_hash AND s.hardware_hash ~ '^[0-9a-f]{64}$'
   AND s.probe->>'uid'=prior.probe->>'uid'
   AND s.previous_credential_version=q.expected_version
   AND ((i.credential_version=q.expected_version AND i.approval_id=s.previous_approval_id)
     OR (q.status='APPLYING' AND i.credential_version=q.expected_version+1 AND i.approval_id=q.id))
   AND NOT EXISTS(SELECT 1 FROM iot.gateway_onboardings ready
      WHERE ready.gateway_id=q.gateway_id AND ready.ready_at IS NOT NULL))
$$;
ALTER FUNCTION iot.mqtt_initial_retry_authorized(uuid) OWNER TO huahai_mqtt_provisioner;
REVOKE ALL ON FUNCTION iot.mqtt_initial_retry_authorized(uuid) FROM PUBLIC;
COMMIT;
