-- Candidate only: no historical backfill, credentials, or Broker mutations.
BEGIN;
CREATE TABLE iot.mqtt_credential_migrations (
 request_id uuid PRIMARY KEY REFERENCES iot.mqtt_admin_requests(id),
 gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 node_id text NOT NULL,
 old_identity jsonb NOT NULL,
 target_identity jsonb NOT NULL,
 credential_sha256 text NOT NULL CHECK(credential_sha256 ~ '^[0-9a-f]{64}$'),
 hardware_sha256 text NOT NULL CHECK(hardware_sha256 ~ '^[0-9a-f]{64}$'),
 control_epoch bigint NOT NULL CHECK(control_epoch>0),
 challenge text NOT NULL CHECK(challenge ~ '^[0-9a-f]{64}$'),
 deadline timestamptz NOT NULL,
 phase text NOT NULL DEFAULT 'PREPARING' CHECK(phase IN
   ('PREPARING','WAITING_DEVICE','DEVICE_CONFIRMED','COMMITTED','COMPLETE','EXPIRED')),
 proof_sha256 text CHECK(proof_sha256 ~ '^[0-9a-f]{64}$'),
 device_confirmed_at timestamptz,
 next_retry_at timestamptz,
 last_error text,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX mqtt_one_credential_migration ON iot.mqtt_credential_migrations(gateway_id)
 WHERE phase NOT IN ('COMPLETE','EXPIRED');
CREATE TABLE iot.mqtt_credential_migration_events (
 event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 request_id uuid NOT NULL REFERENCES iot.mqtt_credential_migrations(request_id),
 phase text NOT NULL, occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON iot.mqtt_credential_migrations,iot.mqtt_credential_migration_events FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE ON iot.mqtt_credential_migrations TO huahai_mqtt_provisioner;
GRANT SELECT ON iot.mqtt_credential_migration_events TO huahai_mqtt_provisioner;
CREATE FUNCTION iot.mqtt_credential_migration_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN
 IF TG_OP='UPDATE' THEN
  IF (to_jsonb(NEW)-ARRAY['phase','proof_sha256','device_confirmed_at','updated_at','next_retry_at','last_error'])
    IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['phase','proof_sha256','device_confirmed_at','updated_at','next_retry_at','last_error'])
    OR NOT ((OLD.phase='PREPARING' AND NEW.phase IN ('PREPARING','WAITING_DEVICE','EXPIRED'))
      OR (OLD.phase='WAITING_DEVICE' AND NEW.phase IN ('WAITING_DEVICE','DEVICE_CONFIRMED','EXPIRED'))
      OR (OLD.phase='DEVICE_CONFIRMED' AND NEW.phase IN ('DEVICE_CONFIRMED','COMMITTED','EXPIRED'))
      OR (OLD.phase='COMMITTED' AND NEW.phase IN ('COMMITTED','COMPLETE'))
      OR (OLD.phase IN ('COMPLETE','EXPIRED') AND NEW IS NOT DISTINCT FROM OLD)) THEN
    RAISE EXCEPTION 'Credential migration binding/transition invalid';
  END IF;
  IF OLD.proof_sha256 IS NOT NULL AND (NEW.proof_sha256,NEW.device_confirmed_at)
    IS DISTINCT FROM (OLD.proof_sha256,OLD.device_confirmed_at) THEN
    RAISE EXCEPTION 'Credential proof is immutable';
  END IF;
 END IF;
 IF NEW.phase IN ('DEVICE_CONFIRMED','COMMITTED','COMPLETE')
   AND (NEW.proof_sha256 IS NULL OR NEW.device_confirmed_at IS NULL) THEN
   RAISE EXCEPTION 'Device proof required'; END IF;
 IF TG_OP='INSERT' OR NEW.phase IS DISTINCT FROM OLD.phase THEN
  INSERT INTO iot.mqtt_credential_migration_events(request_id,phase) VALUES(NEW.request_id,NEW.phase);
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_credential_migration_guard() FROM PUBLIC;
CREATE TRIGGER mqtt_credential_migration_guard AFTER INSERT OR UPDATE ON iot.mqtt_credential_migrations
 FOR EACH ROW EXECUTE FUNCTION iot.mqtt_credential_migration_guard();

-- Defense in depth: the former direct DEVICE ROTATE path cannot change a
-- working identity, even if invoked by an older provisioner binary.
CREATE FUNCTION iot.mqtt_require_device_rotation_proof() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
DECLARE initial_retry boolean:=false;
BEGIN
 IF NEW.node_id=OLD.node_id AND NEW.username=OLD.username AND NEW.client_id=OLD.client_id
   AND NEW.credential_version=OLD.credential_version+1
   AND to_regprocedure('iot.mqtt_initial_retry_authorized(uuid)') IS NOT NULL THEN
  EXECUTE 'SELECT iot.mqtt_initial_retry_authorized($1)' INTO initial_retry USING NEW.approval_id;
 END IF;
 IF OLD.source_policy='DEVICE'
  AND (NEW.approval_id,NEW.credential_version,NEW.username,NEW.client_id) IS DISTINCT FROM
      (OLD.approval_id,OLD.credential_version,OLD.username,OLD.client_id)
  AND EXISTS(SELECT 1 FROM iot.mqtt_admin_requests q WHERE q.id=NEW.approval_id AND q.action='ROTATE')
  AND NOT EXISTS(SELECT 1 FROM iot.mqtt_credential_migrations m
    WHERE m.request_id=NEW.approval_id AND m.gateway_id=NEW.gateway_id
      AND m.phase='DEVICE_CONFIRMED' AND m.proof_sha256 IS NOT NULL
      AND (m.target_identity->>'credential_version')::int=NEW.credential_version
      AND m.target_identity->>'username'=NEW.username
      AND m.target_identity->>'client_id'=NEW.client_id) AND NOT initial_retry THEN
  RAISE EXCEPTION 'Device credential migration proof required';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_require_device_rotation_proof() FROM PUBLIC;
CREATE TRIGGER mqtt_require_device_rotation_proof BEFORE UPDATE ON iot.mqtt_identities
 FOR EACH ROW EXECUTE FUNCTION iot.mqtt_require_device_rotation_proof();

-- The dispatcher receives no table DML, credentials, or identity write access.
CREATE FUNCTION iot.mqtt_credential_proof_candidate(target uuid) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT jsonb_build_object('request_id',m.request_id,'node_id',m.node_id,
   'hardware_sha256',m.hardware_sha256,'control_epoch',m.control_epoch,
   'challenge',m.challenge,'credential_sha256',m.credential_sha256,'phase',m.phase,
   'credential_version',(m.target_identity->>'credential_version')::int,
   'sequence',(m.target_identity->>'credential_version')::int)
 FROM iot.mqtt_credential_migrations m WHERE m.request_id=target
   AND m.phase IN ('WAITING_DEVICE','DEVICE_CONFIRMED','COMMITTED','COMPLETE')
$$;
CREATE FUNCTION iot.mqtt_record_credential_proof(target uuid, digest_value text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE item iot.mqtt_credential_migrations%ROWTYPE; gateway uuid;
BEGIN
 IF digest_value IS NULL OR digest_value !~ '^[0-9a-f]{64}$' THEN
   RAISE EXCEPTION 'Invalid credential proof'; END IF;
 SELECT gateway_id INTO gateway FROM iot.mqtt_credential_migrations WHERE request_id=target;
 IF NOT FOUND THEN RETURN 'NOT_ACCEPTING'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(gateway::text,73211));
 SELECT * INTO item FROM iot.mqtt_credential_migrations WHERE request_id=target FOR UPDATE;
 IF item.phase='WAITING_DEVICE' AND item.deadline>clock_timestamp() THEN
  UPDATE iot.mqtt_credential_migrations SET phase='DEVICE_CONFIRMED',proof_sha256=digest_value,
    device_confirmed_at=clock_timestamp(),updated_at=clock_timestamp() WHERE request_id=target;
  RETURN 'DEVICE_CONFIRMED';
 END IF;
 IF item.phase IN ('DEVICE_CONFIRMED','COMMITTED','COMPLETE') THEN RETURN item.phase; END IF;
 RETURN 'NOT_ACCEPTING';
END $$;
ALTER FUNCTION iot.mqtt_credential_proof_candidate(uuid) OWNER TO huahai_mqtt_provisioner;
ALTER FUNCTION iot.mqtt_record_credential_proof(uuid,text) OWNER TO huahai_mqtt_provisioner;
REVOKE ALL ON FUNCTION iot.mqtt_credential_proof_candidate(uuid),
 iot.mqtt_record_credential_proof(uuid,text) FROM PUBLIC;
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_config_dispatch') THEN
  GRANT USAGE ON SCHEMA iot TO huahai_config_dispatch;
  GRANT EXECUTE ON FUNCTION iot.mqtt_credential_proof_candidate(uuid),
   iot.mqtt_record_credential_proof(uuid,text) TO huahai_config_dispatch;
 END IF;
END $$;
ALTER TABLE iot.mqtt_credential_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.mqtt_credential_migrations FORCE ROW LEVEL SECURITY;
CREATE POLICY credential_migration_worker ON iot.mqtt_credential_migrations
 TO huahai_mqtt_provisioner USING(true) WITH CHECK(true);
CREATE POLICY credential_migration_scoped_read ON iot.mqtt_credential_migrations
 FOR SELECT TO huahai_admin_data_rpc_owner USING(EXISTS(
   SELECT 1 FROM iot.gateways g WHERE g.gateway_id=mqtt_credential_migrations.gateway_id
     AND iam.capability_allows_station(g.station_id)));
GRANT SELECT ON iot.mqtt_credential_migrations TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.mqtt_station(uuid) RENAME TO mqtt_station_m14;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station_m14(uuid) FROM huahai_admin_login;
CREATE FUNCTION admin_rpc.mqtt_station(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
DECLARE result jsonb; requests jsonb; identities jsonb;
BEGIN
 result:=admin_rpc.mqtt_station_m14(target);
 SELECT coalesce(jsonb_agg(item||jsonb_build_object('migration_phase',m.phase,
   'maintenance_required',q.last_error IN ('DEVICE_MIGRATION_REQUIRED','DEVICE_MIGRATION_UPGRADE_REQUIRED'))),'[]')
 INTO requests FROM jsonb_array_elements(result->'requests') item
 LEFT JOIN iot.mqtt_admin_requests q ON q.id=(item->>'id')::uuid
 LEFT JOIN iot.mqtt_credential_migrations m ON m.request_id=q.id;
 SELECT coalesce(jsonb_agg(item||jsonb_build_object('can_renew',coalesce(
   i.source_policy='DEVICE' AND i.status IN ('ACTIVE','REVOKED') AND i.sync_status='SYNCED'
   AND i.expires_at<=clock_timestamp() AND original.status='APPLIED'
   AND original.action IN ('ENROLL','ROTATE'),false))),'[]') INTO identities
 FROM jsonb_array_elements(result->'identities') item
 LEFT JOIN iot.mqtt_identities i ON i.gateway_id=(item->>'gateway_id')::uuid
 LEFT JOIN iot.mqtt_admin_requests original ON original.id=i.approval_id;
 RETURN result||jsonb_build_object('requests',requests,'identities',identities);
END $$;
ALTER FUNCTION admin_rpc.mqtt_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_station(uuid) TO huahai_admin_login;
-- Explicitly approved renewal may recover natural expiry, never an emergency
-- REVOKE. It still requires device proof before the new generation is active.
DO $$ DECLARE definition text; marker text; replacement text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure);
 marker:='identity.status=''REVOKED''';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '014 renewal baseline mismatch'; END IF;
 replacement:=$new$(identity.status='REVOKED' AND NOT (identity.source_policy='DEVICE'
   AND identity.expires_at<=clock_timestamp() AND EXISTS(SELECT 1 FROM iot.mqtt_admin_requests prior
     WHERE prior.id=identity.approval_id AND prior.status='APPLIED' AND prior.action IN ('ENROLL','ROTATE'))))$new$;
 EXECUTE replace(definition,marker,replacement);
END $$;
COMMIT;
