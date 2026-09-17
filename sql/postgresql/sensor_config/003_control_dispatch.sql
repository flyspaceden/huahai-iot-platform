\set ON_ERROR_STOP on

-- Candidate only.  This migration is the durable control-plane slice for the
-- 001 sensor-configuration journal.  It does not publish MQTT and does not
-- enable the HTTP admin routes.  The runtime caller must use the dedicated
-- huahai_config_dispatch service role; admin LOGIN receives no table DML.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_configuration_versions') IS NULL
     OR to_regclass('iot.sensor_configuration_state') IS NULL THEN
    RAISE EXCEPTION '003 requires the 001 sensor configuration journal';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_config_dispatch') THEN
    CREATE ROLE huahai_config_dispatch NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_config_dispatch_owner') THEN
    CREATE ROLE huahai_config_dispatch_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_schema_owner') THEN
    CREATE ROLE huahai_schema_owner NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END
$$;

ALTER ROLE huahai_config_dispatch NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
ALTER ROLE huahai_config_dispatch_owner NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

CREATE SCHEMA IF NOT EXISTS service_rpc;
ALTER SCHEMA service_rpc OWNER TO huahai_schema_owner;
REVOKE ALL ON SCHEMA service_rpc FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_login') THEN
    REVOKE ALL ON SCHEMA service_rpc FROM huahai_admin_login;
  END IF;
END
$$;
GRANT USAGE ON SCHEMA service_rpc TO huahai_config_dispatch;

CREATE TABLE IF NOT EXISTS iot.sensor_control_state (
  gateway_id UUID PRIMARY KEY REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL UNIQUE,
  control_epoch BIGINT NOT NULL CHECK (control_epoch BETWEEN 0 AND 9223372036854775807),
  current_boot_nonce VARCHAR(128) NOT NULL
    CHECK (current_boot_nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  boot_id VARCHAR(128) NOT NULL
    CHECK (boot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  next_seq BIGINT NOT NULL DEFAULT 1 CHECK (next_seq BETWEEN 1 AND 9223372036854775807),
  last_ack_seq BIGINT NOT NULL DEFAULT -1 CHECK (last_ack_seq BETWEEN -1 AND 9223372036854775807),
  last_hello_revision BIGINT CHECK (last_hello_revision IS NULL OR last_hello_revision >= 0),
  last_hello_hash CHAR(64)
    CHECK (last_hello_hash IS NULL OR last_hello_hash ~ '^[0-9a-f]{64}$'),
  last_hello_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iot.sensor_control_hello_events (
  hello_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL,
  control_epoch BIGINT NOT NULL CHECK (control_epoch BETWEEN 0 AND 9223372036854775807),
  boot_nonce VARCHAR(128) NOT NULL
    CHECK (boot_nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  boot_id VARCHAR(128) NOT NULL
    CHECK (boot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  reported_revision BIGINT CHECK (reported_revision IS NULL OR reported_revision >= 0),
  reported_hash CHAR(64)
    CHECK (reported_hash IS NULL OR reported_hash ~ '^[0-9a-f]{64}$'),
  capabilities JSONB NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(capabilities) = 'object' AND octet_length(capabilities::text) <= 4096),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK ((reported_revision IS NULL) = (reported_hash IS NULL))
);

CREATE TABLE IF NOT EXISTS iot.sensor_control_offers (
  offer_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL,
  control_epoch BIGINT NOT NULL CHECK (control_epoch BETWEEN 0 AND 9223372036854775807),
  seq BIGINT NOT NULL CHECK (seq BETWEEN 0 AND 9223372036854775807),
  nonce VARCHAR(128) NOT NULL
    CHECK (nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  kind VARCHAR(16) NOT NULL CHECK (kind = 'CONFIG'),
  revision BIGINT NOT NULL CHECK (revision > 0),
  payload_hash CHAR(64) NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  manifest TEXT NOT NULL CHECK (octet_length(manifest) <= 4096),
  manifest_hash CHAR(64) NOT NULL CHECK (manifest_hash ~ '^[0-9a-f]{64}$'),
  signature CHAR(64) NOT NULL CHECK (signature ~ '^[0-9a-f]{64}$'),
  publish_attempts INTEGER NOT NULL DEFAULT 0 CHECK (publish_attempts >= 0),
  last_publish_error VARCHAR(64)
    CHECK (last_publish_error IS NULL OR last_publish_error ~ '^[A-Z0-9_]{1,64}$'),
  published_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  -- A new hello nonce needs a newly signed immutable offer.  The v2 lookup
  -- below intentionally ignores nonce so old offered tuples remain useful for
  -- bounded late queues.
  UNIQUE (gateway_id, control_epoch, nonce, revision, payload_hash),
  UNIQUE (gateway_id, control_epoch, seq)
);

CREATE TABLE IF NOT EXISTS iot.sensor_control_download_grants (
  grant_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  offer_id UUID NOT NULL REFERENCES iot.sensor_control_offers(offer_id),
  token_hash CHAR(64) NOT NULL CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (offer_id, token_hash)
);

CREATE TABLE IF NOT EXISTS iot.sensor_control_acks (
  ack_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  offer_id UUID REFERENCES iot.sensor_control_offers(offer_id),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL,
  control_epoch BIGINT NOT NULL CHECK (control_epoch BETWEEN 0 AND 9223372036854775807),
  offer_seq BIGINT NOT NULL CHECK (offer_seq BETWEEN 0 AND 9223372036854775807),
  ack_seq BIGINT NOT NULL CHECK (ack_seq BETWEEN 0 AND 9223372036854775807),
  nonce VARCHAR(128) NOT NULL
    CHECK (nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  boot_id VARCHAR(128) NOT NULL
    CHECK (boot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  revision BIGINT NOT NULL CHECK (revision > 0),
  payload_hash CHAR(64) NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  status VARCHAR(32) NOT NULL CHECK (status IN (
    'RECEIVED','VALIDATED','APPLYING','APPLIED','APPLIED_WITH_WARNINGS',
    'REJECTED','FAILED','ROLLED_BACK')),
  error_code VARCHAR(128),
  accepted BOOLEAN NOT NULL,
  advanced BOOLEAN NOT NULL,
  reason_code VARCHAR(64) NOT NULL CHECK (reason_code ~ '^[A-Z0-9_]{1,64}$'),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (gateway_id, control_epoch, boot_id, ack_seq)
);

CREATE INDEX IF NOT EXISTS sensor_control_offers_lookup_idx
  ON iot.sensor_control_offers(gateway_id, control_epoch, revision, payload_hash);
CREATE INDEX IF NOT EXISTS sensor_control_offers_retry_idx
  ON iot.sensor_control_offers(published_at, offer_id)
  WHERE published_at IS NULL;
CREATE INDEX IF NOT EXISTS sensor_control_acks_lookup_idx
  ON iot.sensor_control_acks(gateway_id, control_epoch, offer_seq, ack_seq);

-- The owner is the only role that may see these tables.  The runtime role gets
-- EXECUTE on fixed RPCs below and no direct table privileges.
DO $$
DECLARE table_name TEXT;
BEGIN
  FOREACH table_name IN ARRAY ARRAY[
    'sensor_control_state', 'sensor_control_hello_events', 'sensor_control_offers',
    'sensor_control_download_grants', 'sensor_control_acks'
  ] LOOP
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY', table_name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY', table_name);
    EXECUTE format('DROP POLICY IF EXISTS sensor_control_owner ON iot.%I', table_name);
    EXECUTE format(
      'CREATE POLICY sensor_control_owner ON iot.%I '
      'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)',
      table_name
    );
  END LOOP;
END
$$;

GRANT USAGE ON SCHEMA iot, public TO huahai_config_dispatch_owner;
GRANT USAGE ON SCHEMA iam TO huahai_config_dispatch_owner;
GRANT EXECUTE ON FUNCTION iam.capability_allows(UUID,UUID),iam.capability_allows_station(UUID),
 iam.capability_allows_gateway(UUID),iam.capability_allows_sensor(UUID) TO huahai_config_dispatch_owner;
GRANT USAGE ON SCHEMA service_rpc TO huahai_config_dispatch_owner;
GRANT EXECUTE ON FUNCTION public.digest(TEXT, TEXT) TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT, UPDATE (
  current_boot_nonce, boot_id, next_seq, last_ack_seq, last_hello_revision,
  last_hello_hash, last_hello_at, updated_at
) ON iot.sensor_control_state TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT ON iot.sensor_control_hello_events TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT, UPDATE (publish_attempts, last_publish_error, published_at)
  ON iot.sensor_control_offers TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT ON iot.sensor_control_download_grants TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT ON iot.sensor_control_acks TO huahai_config_dispatch_owner;

-- The journal and gateway rows are read through the same dedicated function
-- owner.  This does not grant those capabilities to the runtime login.
DO $$
BEGIN
  EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_journal_state ON iot.sensor_configuration_state';
  EXECUTE 'CREATE POLICY sensor_control_owner_journal_state ON iot.sensor_configuration_state '
       'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)';
  EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_journal_versions ON iot.sensor_configuration_versions';
  EXECUTE 'CREATE POLICY sensor_control_owner_journal_versions ON iot.sensor_configuration_versions '
       'FOR SELECT TO huahai_config_dispatch_owner USING(true)';
  EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_gateways ON iot.gateways';
  EXECUTE 'CREATE POLICY sensor_control_owner_gateways ON iot.gateways '
       'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)';
END
$$;
GRANT SELECT ON iot.sensor_configuration_state, iot.sensor_configuration_versions, iot.gateways
  TO huahai_config_dispatch_owner;
-- PostgreSQL requires UPDATE privilege for a row-locking SELECT.  This
-- column-level grant is only a lock capability; the fixed RPCs never modify
-- gateway_id.
GRANT UPDATE (gateway_id) ON iot.gateways TO huahai_config_dispatch_owner;
GRANT UPDATE (reported_revision, reported_hash, sync_status, updated_at)
  ON iot.sensor_configuration_state TO huahai_config_dispatch_owner;

-- The fixed HTTPS path is served by a server-only adapter.  It can return a
-- raw immutable snapshot only when the short-lived token hash is valid, the
-- gateway identity is currently active/synced, and the corresponding tuple
-- was already signed/stored in sensor_control_offers.  Plaintext tokens never
-- enter PostgreSQL.
DO $$
BEGIN
  IF to_regclass('iot.mqtt_identities') IS NOT NULL THEN
    EXECUTE 'GRANT SELECT ON iot.mqtt_identities TO huahai_config_dispatch_owner';
    -- FOR SHARE needs an UPDATE privilege; this key-column grant is only the
    -- lock capability and does not authorize changing identity fields through
    -- the fixed RPCs.
    EXECUTE 'GRANT UPDATE (gateway_id) ON iot.mqtt_identities TO huahai_config_dispatch_owner';
    EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_mqtt_identity ON iot.mqtt_identities';
    EXECUTE 'CREATE POLICY sensor_control_owner_mqtt_identity ON iot.mqtt_identities '
         'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)';
  END IF;
  IF to_regclass('iot.mqtt_device_admissions') IS NOT NULL THEN
    EXECUTE 'GRANT SELECT ON iot.mqtt_device_admissions TO huahai_config_dispatch_owner';
    EXECUTE 'GRANT UPDATE (admission_id) ON iot.mqtt_device_admissions TO huahai_config_dispatch_owner';
    EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_mqtt_admission ON iot.mqtt_device_admissions';
    EXECUTE 'CREATE POLICY sensor_control_owner_mqtt_admission ON iot.mqtt_device_admissions '
         'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)';
  END IF;
  IF to_regclass('iot.stations') IS NOT NULL THEN
    EXECUTE 'GRANT SELECT ON iot.stations TO huahai_config_dispatch_owner';
    EXECUTE 'GRANT UPDATE (station_id) ON iot.stations TO huahai_config_dispatch_owner';
    EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_station ON iot.stations';
    EXECUTE 'CREATE POLICY sensor_control_owner_station ON iot.stations '
         'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)';
  END IF;
  IF to_regclass('iot.organizations') IS NOT NULL THEN
    EXECUTE 'GRANT SELECT ON iot.organizations TO huahai_config_dispatch_owner';
    EXECUTE 'GRANT UPDATE (organization_id) ON iot.organizations TO huahai_config_dispatch_owner';
    EXECUTE 'DROP POLICY IF EXISTS sensor_control_owner_organization ON iot.organizations';
    EXECUTE 'CREATE POLICY sensor_control_owner_organization ON iot.organizations '
         'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)';
  END IF;
END
$$;

-- Explicitly keep the admin data RPC owner away from device-reported fields;
-- only service_rpc.sensor_control_record_ack below can update them.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_data_rpc_owner') THEN
    REVOKE UPDATE (reported_revision, reported_hash) ON iot.sensor_configuration_state
      FROM huahai_admin_data_rpc_owner;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_rpc_owner') THEN
    REVOKE UPDATE (reported_revision, reported_hash) ON iot.sensor_configuration_state
      FROM huahai_admin_rpc_owner;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_login') THEN
    REVOKE UPDATE (reported_revision, reported_hash) ON iot.sensor_configuration_state
      FROM huahai_admin_login;
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION iot.sensor_control_event_immutable()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'sensor control hello/ack evidence is append-only';
END
$$;
ALTER FUNCTION iot.sensor_control_event_immutable() OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_control_event_immutable() FROM PUBLIC;
DROP TRIGGER IF EXISTS sensor_control_hello_no_update ON iot.sensor_control_hello_events;
CREATE TRIGGER sensor_control_hello_no_update
  BEFORE UPDATE OR DELETE ON iot.sensor_control_hello_events
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_control_event_immutable();
DROP TRIGGER IF EXISTS sensor_control_ack_no_update ON iot.sensor_control_acks;
CREATE TRIGGER sensor_control_ack_no_update
  BEFORE UPDATE OR DELETE ON iot.sensor_control_acks
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_control_event_immutable();

CREATE OR REPLACE FUNCTION iot.sensor_control_offer_immutable()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF TG_OP='DELETE' THEN
    RAISE EXCEPTION 'sensor control offer identity is immutable';
  END IF;
  IF NEW.offer_id IS DISTINCT FROM OLD.offer_id
     OR NEW.gateway_id IS DISTINCT FROM OLD.gateway_id
     OR NEW.node_id IS DISTINCT FROM OLD.node_id
     OR NEW.control_epoch IS DISTINCT FROM OLD.control_epoch
     OR NEW.seq IS DISTINCT FROM OLD.seq
     OR NEW.nonce IS DISTINCT FROM OLD.nonce
     OR NEW.kind IS DISTINCT FROM OLD.kind
     OR NEW.revision IS DISTINCT FROM OLD.revision
     OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash
     OR NEW.manifest IS DISTINCT FROM OLD.manifest
     OR NEW.manifest_hash IS DISTINCT FROM OLD.manifest_hash
     OR NEW.signature IS DISTINCT FROM OLD.signature
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'sensor control offer identity is immutable';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION iot.sensor_control_offer_immutable() OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_control_offer_immutable() FROM PUBLIC;
DROP TRIGGER IF EXISTS sensor_control_offer_identity_guard ON iot.sensor_control_offers;
CREATE TRIGGER sensor_control_offer_identity_guard
  BEFORE UPDATE OR DELETE ON iot.sensor_control_offers
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_control_offer_immutable();

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_require_identity(p_node TEXT)
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,service_rpc AS $$
DECLARE gateway UUID; policy TEXT; valid_admission UUID;
BEGIN
 SELECT g.gateway_id,i.source_policy INTO gateway,policy
 FROM iot.gateways g JOIN iot.mqtt_identities i USING(gateway_id)
 JOIN iot.stations s ON s.station_id=g.station_id
 JOIN iot.organizations o ON o.organization_id=s.organization_id
 WHERE g.node_id=p_node AND i.node_id=p_node AND g.auth_status='ACTIVE'
  AND i.status='ACTIVE' AND i.sync_status='SYNCED' AND i.expires_at>clock_timestamp()
  AND s.status='ACTIVE' AND o.status='ACTIVE'
  AND ((i.source_policy='TEST_ONLY' AND s.data_truth='TEST_ONLY'
     AND s.source_type='TEST_GENERATOR' AND NOT s.field_telemetry_verified)
   OR (i.source_policy='DEVICE' AND s.source_type='DEVICE'
     AND o.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
     AND ((s.data_truth='FIELD_UNVERIFIED' AND NOT s.field_telemetry_verified)
       OR (s.data_truth='FIELD_VERIFIED' AND s.field_telemetry_verified))))
 FOR UPDATE OF g FOR SHARE OF i,s,o;
 IF gateway IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED'; END IF;
 IF policy='DEVICE' THEN
  SELECT a.admission_id INTO valid_admission
   FROM iot.mqtt_device_admissions a JOIN iot.mqtt_identities i USING(gateway_id)
   JOIN iot.gateways g ON g.gateway_id=i.gateway_id JOIN iot.stations s ON s.station_id=g.station_id
   WHERE i.gateway_id=gateway AND a.node_id=p_node AND a.request_id=i.approval_id
    AND a.station_id=g.station_id AND a.organization_id=s.organization_id
    AND a.credential_version=i.credential_version AND a.expires_at=i.expires_at
    AND a.approved_at<=clock_timestamp() AND a.expires_at>clock_timestamp() AND a.revoked_at IS NULL
   FOR SHARE OF a;
  IF valid_admission IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED'; END IF;
 END IF;
 RETURN gateway;
END $$;
ALTER FUNCTION service_rpc.sensor_control_require_identity(TEXT) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION service_rpc.sensor_control_require_identity(TEXT) FROM PUBLIC,huahai_admin_login;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_register_hello(
  p_node TEXT, p_epoch BIGINT, p_nonce TEXT, p_boot_id TEXT,
  p_reported_revision BIGINT, p_reported_hash TEXT, p_capabilities JSONB
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE gateway UUID; state_row iot.sensor_control_state%ROWTYPE; reset_ack BOOLEAN;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR p_epoch IS NULL OR p_epoch < 0
     OR p_nonce IS NULL OR p_nonce !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR p_boot_id IS NULL OR p_boot_id !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR p_capabilities IS NULL OR jsonb_typeof(p_capabilities) <> 'object'
     OR octet_length(p_capabilities::text) > 4096
     OR p_reported_revision IS NOT NULL AND p_reported_revision < 0
     OR (p_reported_revision IS NULL) <> (p_reported_hash IS NULL)
     OR p_reported_hash IS NOT NULL AND p_reported_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:HELLO_INVALID';
  END IF;
  gateway:=service_rpc.sensor_control_require_identity(p_node);
  IF NOT EXISTS(SELECT 1 FROM iot.sensor_control_state WHERE gateway_id=gateway) AND p_epoch<>1 THEN
   RAISE EXCEPTION 'HUAI_REASON:CONTROL_EPOCH_MISMATCH'; END IF;
  INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id)
   VALUES(gateway,p_node,p_epoch,p_nonce,p_boot_id) ON CONFLICT(gateway_id) DO NOTHING;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=gateway FOR UPDATE;
  IF state_row.node_id<>p_node THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_NODE_MISMATCH'; END IF;
  IF state_row.control_epoch<>p_epoch THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_EPOCH_MISMATCH'; END IF;
  reset_ack := state_row.current_boot_nonce IS DISTINCT FROM p_nonce
    OR state_row.boot_id IS DISTINCT FROM p_boot_id;
  UPDATE iot.sensor_control_state SET current_boot_nonce=p_nonce,boot_id=p_boot_id,
    last_ack_seq=CASE WHEN reset_ack THEN -1 ELSE last_ack_seq END,
    last_hello_revision=p_reported_revision,last_hello_hash=p_reported_hash,
    last_hello_at=now(),updated_at=now() WHERE gateway_id=gateway;
  INSERT INTO iot.sensor_control_hello_events(
    gateway_id,node_id,control_epoch,boot_nonce,boot_id,reported_revision,reported_hash,capabilities)
   VALUES(gateway,p_node,p_epoch,p_nonce,p_boot_id,p_reported_revision,p_reported_hash,p_capabilities);
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=gateway;
  RETURN jsonb_build_object('gateway_id',state_row.gateway_id,'node_id',state_row.node_id,
    'control_epoch',state_row.control_epoch,'current_boot_nonce',state_row.current_boot_nonce,
    'boot_id',state_row.boot_id,'next_seq',state_row.next_seq,'last_ack_seq',state_row.last_ack_seq,
    -- Device hello is evidence of what the box claims, not an applied ACK.
    'reported_revision',(SELECT s.reported_revision FROM iot.sensor_configuration_state s
      WHERE s.gateway_id=state_row.gateway_id),
    'reported_hash',(SELECT s.reported_hash FROM iot.sensor_configuration_state s
      WHERE s.gateway_id=state_row.gateway_id));
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_latest_desired(p_node TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE result JSONB; digest_value TEXT;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_NODE_INVALID'; END IF;
  PERFORM service_rpc.sensor_control_require_identity(p_node);
  SELECT jsonb_build_object('gateway_id',g.gateway_id,'node_id',g.node_id,
      'revision',v.revision,'payload',v.canonical_payload,'payload_hash',v.payload_hash)
    INTO result
    FROM iot.gateways g JOIN iot.sensor_configuration_state s USING(gateway_id)
      JOIN iot.sensor_configuration_versions v
        ON v.gateway_id=g.gateway_id AND v.revision=s.desired_revision
    WHERE g.node_id=p_node AND s.desired_revision>0 AND v.node_id=g.node_id AND v.station_id=g.station_id;
  IF result IS NULL THEN RETURN NULL; END IF;
  digest_value:=encode(public.digest(result->>'payload','sha256'),'hex');
  IF octet_length(result->>'payload')>32768 OR digest_value<>(result->>'payload_hash') THEN
    RAISE EXCEPTION 'HUAI_REASON:DESIRED_SNAPSHOT_INVALID';
  END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_download(
  p_node TEXT, p_revision BIGINT, p_token_hash TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE gateway UUID; identity_ok BOOLEAN; identity_marker INTEGER; result JSONB;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    OR p_revision IS NULL OR p_revision<1
    OR p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:DOWNLOAD_GRANT_INVALID';
  END IF;
  gateway:=service_rpc.sensor_control_require_identity(p_node);
  IF gateway IS NULL OR to_regclass('iot.mqtt_identities') IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:DOWNLOAD_GRANT_INVALID';
  END IF;
  IF EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=gateway AND source_policy='TEST_ONLY') THEN
    EXECUTE 'SELECT 1 FROM iot.mqtt_identities i
      JOIN iot.gateways g2 ON g2.gateway_id=i.gateway_id
      JOIN iot.stations s ON s.station_id=g2.station_id
      JOIN iot.organizations o ON o.organization_id=s.organization_id
      WHERE i.gateway_id=$1 AND i.node_id=$2 AND g2.node_id=$2
        AND i.status=''ACTIVE'' AND i.sync_status=''SYNCED''
        AND i.expires_at>clock_timestamp() AND g2.auth_status=''ACTIVE''
        AND s.status=''ACTIVE'' AND o.status=''ACTIVE''
        AND i.source_policy=''TEST_ONLY'' AND s.data_truth=''TEST_ONLY''
        AND s.source_type=''TEST_GENERATOR'' AND NOT s.field_telemetry_verified
      FOR SHARE OF i,g2,s,o LIMIT 1'
      INTO identity_marker USING gateway,p_node;
  ELSE
    EXECUTE 'SELECT 1 FROM iot.mqtt_identities i
      JOIN iot.gateways g2 ON g2.gateway_id=i.gateway_id
      JOIN iot.stations s ON s.station_id=g2.station_id
      JOIN iot.organizations o ON o.organization_id=s.organization_id
      JOIN iot.mqtt_device_admissions a ON a.request_id=i.approval_id
        AND a.gateway_id=i.gateway_id AND a.node_id=i.node_id
        AND a.station_id=g2.station_id AND a.organization_id=o.organization_id
        AND a.credential_version=i.credential_version AND a.expires_at=i.expires_at
        AND a.revoked_at IS NULL AND a.approved_at<=clock_timestamp()
        AND a.expires_at>clock_timestamp()
      WHERE i.gateway_id=$1 AND i.node_id=$2 AND g2.node_id=$2
        AND i.status=''ACTIVE'' AND i.sync_status=''SYNCED''
        AND i.expires_at>clock_timestamp() AND g2.auth_status=''ACTIVE''
        AND s.status=''ACTIVE'' AND o.status=''ACTIVE''
        AND ((i.source_policy=''TEST_ONLY'' AND s.data_truth=''TEST_ONLY''
          AND s.source_type=''TEST_GENERATOR'' AND NOT s.field_telemetry_verified)
          OR (i.source_policy=''DEVICE'' AND s.source_type=''DEVICE''
            AND ((s.data_truth=''FIELD_UNVERIFIED'' AND NOT s.field_telemetry_verified)
              OR (s.data_truth=''FIELD_VERIFIED'' AND s.field_telemetry_verified))
            AND o.data_truth IN (''FIELD_UNVERIFIED'',''FIELD_VERIFIED'')))
      FOR SHARE OF i,g2,s,o,a LIMIT 1'
      INTO identity_marker USING gateway,p_node;
  END IF;
  identity_ok := identity_marker IS NOT NULL;
  IF NOT identity_ok THEN RAISE EXCEPTION 'HUAI_REASON:DOWNLOAD_GRANT_INVALID'; END IF;
  SELECT jsonb_build_object('gateway_id',offer.gateway_id,'node_id',offer.node_id,
      'revision',version.revision,'payload',version.canonical_payload,
      'payload_hash',version.payload_hash)
    INTO result
    FROM iot.sensor_control_download_grants grant_row
    JOIN iot.sensor_control_offers offer ON offer.offer_id=grant_row.offer_id
    JOIN iot.sensor_configuration_versions version
      ON version.gateway_id=offer.gateway_id AND version.revision=offer.revision
     AND version.payload_hash=offer.payload_hash
    WHERE grant_row.token_hash=p_token_hash AND grant_row.expires_at>clock_timestamp()
      AND offer.gateway_id=gateway AND offer.node_id=p_node AND offer.revision=p_revision
      AND encode(public.digest(version.canonical_payload,'sha256'),'hex')=version.payload_hash
    ORDER BY grant_row.created_at DESC LIMIT 1;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:DOWNLOAD_GRANT_INVALID'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_reserve_offer(
  p_node TEXT, p_epoch BIGINT, p_nonce TEXT, p_revision BIGINT, p_payload_hash TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE state_row iot.sensor_control_state%ROWTYPE; existing iot.sensor_control_offers%ROWTYPE;
BEGIN
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE node_id=p_node FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED'; END IF;
  IF state_row.control_epoch<>p_epoch OR state_row.current_boot_nonce<>p_nonce
    THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_SESSION_MISMATCH'; END IF;
  SELECT * INTO existing FROM iot.sensor_control_offers
   WHERE gateway_id=state_row.gateway_id AND control_epoch=p_epoch
     AND nonce=p_nonce AND revision=p_revision AND payload_hash=p_payload_hash;
  IF FOUND THEN
    RETURN jsonb_build_object('offer_id',existing.offer_id,'gateway_id',existing.gateway_id,
      'node_id',existing.node_id,'control_epoch',existing.control_epoch,'nonce',existing.nonce,
      'seq',existing.seq,'revision',existing.revision,'payload_hash',existing.payload_hash,
      'signature',existing.signature,'manifest',existing.manifest,'published_at',existing.published_at);
  END IF;
  RETURN jsonb_build_object('offer_id',NULL,'gateway_id',state_row.gateway_id,'node_id',state_row.node_id,
    'control_epoch',state_row.control_epoch,'nonce',state_row.current_boot_nonce,
    'seq',state_row.next_seq,'revision',p_revision,'payload_hash',p_payload_hash,
    'signature',NULL,'manifest',NULL,'published_at',NULL);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_store_offer(
  p_node TEXT, p_epoch BIGINT, p_nonce TEXT, p_seq BIGINT, p_revision BIGINT,
  p_payload_hash TEXT, p_manifest TEXT, p_signature TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE state_row iot.sensor_control_state%ROWTYPE; existing iot.sensor_control_offers%ROWTYPE;
DECLARE body JSONB; digest_value TEXT; gateway UUID; inserted iot.sensor_control_offers%ROWTYPE;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    OR p_epoch IS NULL OR p_epoch<0 OR p_nonce IS NULL
    OR p_nonce !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' OR p_seq IS NULL OR p_seq<0
    OR p_revision IS NULL OR p_revision<1 OR p_payload_hash IS NULL
    OR p_payload_hash !~ '^[0-9a-f]{64}$' OR p_manifest IS NULL
    OR octet_length(p_manifest)>4096 OR p_signature IS NULL
    OR p_signature !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:OFFER_INVALID';
  END IF;
  BEGIN body:=p_manifest::jsonb; EXCEPTION WHEN others THEN RAISE EXCEPTION 'HUAI_REASON:OFFER_INVALID'; END;
  IF jsonb_typeof(body)<>'object'
    OR body-ARRAY[
      'schema','node','epoch','nonce','seq','kind','revision',
      'payload_sha256','signature','download_path']<>'{}'::jsonb
    OR body->>'schema' IS DISTINCT FROM 'HH-CONTROL-MANIFEST-v1'
    OR body->>'node' IS DISTINCT FROM p_node
    OR body->>'epoch' IS DISTINCT FROM p_epoch::text
    OR body->>'nonce' IS DISTINCT FROM p_nonce
    OR body->>'seq' IS DISTINCT FROM p_seq::text
    OR body->>'kind' IS DISTINCT FROM 'CONFIG'
    OR body->>'revision' IS DISTINCT FROM p_revision::text
    OR body->>'payload_sha256' IS DISTINCT FROM p_payload_hash
    OR body->>'signature' IS DISTINCT FROM p_signature
    OR body->>'download_path' IS DISTINCT FROM
      '/api/iot/control/v1/devices/'||p_node||'/configuration/'||p_revision::text||'/payload' THEN
    RAISE EXCEPTION 'HUAI_REASON:OFFER_INVALID';
  END IF;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE node_id=p_node FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED'; END IF;
  IF state_row.control_epoch<>p_epoch OR state_row.current_boot_nonce<>p_nonce
    THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_SESSION_MISMATCH'; END IF;
  SELECT * INTO existing FROM iot.sensor_control_offers
   WHERE gateway_id=state_row.gateway_id AND control_epoch=p_epoch
     AND nonce=p_nonce AND revision=p_revision AND payload_hash=p_payload_hash FOR UPDATE;
  IF FOUND THEN
    IF existing.manifest<>p_manifest OR existing.signature<>p_signature
      THEN RAISE EXCEPTION 'HUAI_REASON:OFFER_IMMUTABLE_CONFLICT'; END IF;
    RETURN jsonb_build_object('offer_id',existing.offer_id,'gateway_id',existing.gateway_id,
      'node_id',existing.node_id,'control_epoch',existing.control_epoch,'nonce',existing.nonce,
      'seq',existing.seq,'revision',existing.revision,'payload_hash',existing.payload_hash,
      'signature',existing.signature,'manifest',existing.manifest,'published_at',existing.published_at);
  END IF;
  IF p_seq<>state_row.next_seq THEN RAISE EXCEPTION 'HUAI_REASON:OFFER_SEQUENCE_CONFLICT'; END IF;
  INSERT INTO iot.sensor_control_offers(
    gateway_id,node_id,control_epoch,seq,nonce,kind,revision,payload_hash,manifest,manifest_hash,signature)
   VALUES(state_row.gateway_id,p_node,p_epoch,p_seq,p_nonce,'CONFIG',p_revision,p_payload_hash,
     p_manifest,encode(public.digest(p_manifest,'sha256'),'hex'),p_signature)
   RETURNING * INTO inserted;
  UPDATE iot.sensor_control_state SET next_seq=next_seq+1,updated_at=now()
   WHERE gateway_id=state_row.gateway_id;
  RETURN jsonb_build_object('offer_id',inserted.offer_id,'gateway_id',inserted.gateway_id,
    'node_id',inserted.node_id,'control_epoch',inserted.control_epoch,'nonce',inserted.nonce,
    'seq',inserted.seq,'revision',inserted.revision,'payload_hash',inserted.payload_hash,
    'signature',inserted.signature,'manifest',inserted.manifest,'published_at',inserted.published_at);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_store_download_grant(
  p_offer_id UUID, p_token_hash TEXT, p_expires_at TIMESTAMPTZ
) RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
BEGIN
  IF p_offer_id IS NULL OR p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$'
    OR p_expires_at IS NULL OR p_expires_at<=now() OR p_expires_at>now()+interval '15 minutes'
    OR NOT EXISTS (SELECT 1 FROM iot.sensor_control_offers WHERE offer_id=p_offer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:DOWNLOAD_GRANT_INVALID';
  END IF;
  INSERT INTO iot.sensor_control_download_grants(offer_id,token_hash,expires_at)
    VALUES(p_offer_id,p_token_hash,p_expires_at) ON CONFLICT(offer_id,token_hash) DO NOTHING;
  RETURN TRUE;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_mark_offer_published(p_offer_id UUID)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
BEGIN
  UPDATE iot.sensor_control_offers SET publish_attempts=publish_attempts+1,
    published_at=now(),last_publish_error=NULL WHERE offer_id=p_offer_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:OFFER_NOT_FOUND'; END IF;
  RETURN TRUE;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_mark_offer_failed(p_offer_id UUID, p_reason TEXT)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
BEGIN
  IF p_reason IS NULL OR p_reason !~ '^[A-Z0-9_]{1,64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:OFFER_FAILURE_INVALID';
  END IF;
  UPDATE iot.sensor_control_offers SET publish_attempts=publish_attempts+1,
    last_publish_error=p_reason WHERE offer_id=p_offer_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:OFFER_NOT_FOUND'; END IF;
  RETURN TRUE;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_record_ack(
  p_node TEXT, p_epoch BIGINT, p_offer_seq BIGINT, p_ack_seq BIGINT, p_nonce TEXT,
  p_boot_id TEXT, p_revision BIGINT, p_payload_hash TEXT, p_status TEXT, p_error_code TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE state_row iot.sensor_control_state%ROWTYPE; offer_row iot.sensor_control_offers%ROWTYPE;
DECLARE prior iot.sensor_control_acks%ROWTYPE; gateway UUID; accepted BOOLEAN:=false;
DECLARE advanced BOOLEAN:=false; reason TEXT:='ACK_REJECTED'; offer_id_value UUID;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    OR p_epoch IS NULL OR p_epoch<0 OR p_offer_seq IS NULL OR p_offer_seq<0
    OR p_ack_seq IS NULL OR p_ack_seq<0 OR p_nonce IS NULL
    OR p_nonce !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' OR p_boot_id IS NULL
    OR p_boot_id !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' OR p_revision IS NULL OR p_revision<1
    OR p_payload_hash IS NULL OR p_payload_hash !~ '^[0-9a-f]{64}$'
    OR p_status IS NULL OR p_status NOT IN (
      'RECEIVED','VALIDATED','APPLYING','APPLIED','APPLIED_WITH_WARNINGS',
      'REJECTED','FAILED','ROLLED_BACK')
    OR p_error_code IS NOT NULL AND (p_error_code !~ '^[A-Z0-9_.:-]{1,128}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:ACK_INVALID';
  END IF;
  gateway:=service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO prior FROM iot.sensor_control_acks
   WHERE gateway_id=gateway AND control_epoch=p_epoch AND boot_id=p_boot_id AND ack_seq=p_ack_seq;
  IF FOUND THEN
    IF prior.offer_seq<>p_offer_seq OR prior.nonce<>p_nonce OR prior.revision<>p_revision
       OR prior.payload_hash<>p_payload_hash OR prior.status<>p_status
       OR prior.error_code IS DISTINCT FROM p_error_code THEN
      RETURN jsonb_build_object('accepted',false,'advanced',false,'reason_code','ACK_ID_CONFLICT','duplicate',false);
    END IF;
    RETURN jsonb_build_object('accepted',prior.accepted,'advanced',prior.advanced,
      'reason_code',prior.reason_code,'duplicate',true);
  END IF;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=gateway FOR UPDATE;
  IF NOT FOUND OR state_row.node_id<>p_node THEN
    reason:='CONTROL_NODE_MISMATCH';
  ELSIF state_row.control_epoch<>p_epoch THEN
    reason:='CONTROL_EPOCH_MISMATCH';
  ELSIF state_row.current_boot_nonce<>p_nonce OR state_row.boot_id<>p_boot_id THEN
    reason:='NONCE_MISMATCH';
  ELSE
    SELECT * INTO offer_row FROM iot.sensor_control_offers
      WHERE gateway_id=gateway AND control_epoch=p_epoch AND seq=p_offer_seq FOR SHARE;
    IF NOT FOUND THEN
      reason:='OFFER_NOT_FOUND';
    ELSE
      offer_id_value:=offer_row.offer_id;
      IF offer_row.nonce<>p_nonce THEN
        reason:='NONCE_MISMATCH';
      ELSIF offer_row.revision<>p_revision OR offer_row.payload_hash<>p_payload_hash THEN
        reason:='ACK_PAYLOAD_MISMATCH';
      ELSIF p_ack_seq<=state_row.last_ack_seq THEN
        reason:='ACK_SEQ_REPLAY';
      ELSE
        accepted:=true;
        reason:='ACK_ACCEPTED';
        UPDATE iot.sensor_control_state SET last_ack_seq=p_ack_seq,updated_at=now()
          WHERE gateway_id=gateway;
        IF p_status IN ('APPLIED','APPLIED_WITH_WARNINGS') AND EXISTS (
          SELECT 1 FROM iot.sensor_configuration_state s
          JOIN iot.sensor_configuration_versions v
            ON v.gateway_id=s.gateway_id AND v.revision=s.desired_revision
          WHERE s.gateway_id=gateway AND s.desired_revision=p_revision
            AND v.payload_hash=p_payload_hash
        ) THEN
          UPDATE iot.sensor_configuration_state SET reported_revision=p_revision,
            reported_hash=p_payload_hash,sync_status='APPLIED',updated_at=now()
            WHERE gateway_id=gateway AND desired_revision=p_revision;
          advanced:=true;
        ELSIF p_status IN ('APPLIED','APPLIED_WITH_WARNINGS') THEN
          reason:='ACK_TARGET_NOT_CURRENT';
        ELSIF p_status IN ('REJECTED','FAILED','ROLLED_BACK') THEN
          UPDATE iot.sensor_configuration_state SET sync_status='FAILED',updated_at=now()
          WHERE gateway_id=gateway AND desired_revision=p_revision
            AND reported_revision IS DISTINCT FROM p_revision;
        END IF;
      END IF;
    END IF;
  END IF;
  INSERT INTO iot.sensor_control_acks(
    offer_id,gateway_id,node_id,control_epoch,offer_seq,ack_seq,nonce,boot_id,revision,
    payload_hash,status,error_code,accepted,advanced,reason_code)
   VALUES(offer_id_value,gateway,p_node,p_epoch,p_offer_seq,p_ack_seq,p_nonce,p_boot_id,
     p_revision,p_payload_hash,p_status,p_error_code,accepted,advanced,reason);
  RETURN jsonb_build_object('accepted',accepted,'advanced',advanced,
    'reason_code',reason,'duplicate',false);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_control_offered_configuration(
  p_gateway_id UUID, p_epoch BIGINT, p_revision BIGINT, p_payload_hash TEXT
) RETURNS JSONB LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
  SELECT jsonb_build_object('gateway_id',offer.gateway_id,'node_id',offer.node_id,
    'control_epoch',offer.control_epoch,'seq',offer.seq,'revision',offer.revision,
    'payload_hash',offer.payload_hash)
  FROM iot.sensor_control_offers offer
  WHERE offer.gateway_id=p_gateway_id AND offer.control_epoch=p_epoch
    AND offer.revision=p_revision AND offer.payload_hash=p_payload_hash
  LIMIT 1
$$;

-- This read-only seam is called by v2 ingest while its caller holds the
-- authenticated device-identity lock.  It proves the tuple was actually
-- signed/stored as an offer, not merely present in the 001 draft journal.
CREATE OR REPLACE FUNCTION service_rpc.sensor_control_authorize_offer(
  p_gateway_id UUID, p_epoch BIGINT, p_revision BIGINT, p_payload_hash TEXT
) RETURNS BOOLEAN LANGUAGE SQL SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
  SELECT EXISTS (
    SELECT 1 FROM iot.sensor_control_offers offer
    WHERE offer.gateway_id=p_gateway_id AND offer.control_epoch=p_epoch
      AND offer.revision=p_revision AND offer.payload_hash=p_payload_hash
  )
$$;

DO $$
DECLARE name TEXT;
BEGIN
  FOREACH name IN ARRAY ARRAY[
    'sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
    'sensor_control_latest_desired(text)',
    'sensor_control_download(text,bigint,text)',
    'sensor_control_reserve_offer(text,bigint,text,bigint,text)',
    'sensor_control_store_offer(text,bigint,text,bigint,bigint,text,text,text)',
    'sensor_control_store_download_grant(uuid,text,timestamptz)',
    'sensor_control_mark_offer_published(uuid)',
    'sensor_control_mark_offer_failed(uuid,text)',
    'sensor_control_record_ack(text,bigint,bigint,bigint,text,text,bigint,text,text,text)',
    'sensor_control_offered_configuration(uuid,bigint,bigint,text)',
    'sensor_control_authorize_offer(uuid,bigint,bigint,text)'
  ] LOOP
    EXECUTE format('ALTER FUNCTION service_rpc.%s OWNER TO huahai_config_dispatch_owner', name);
    EXECUTE format('REVOKE ALL ON FUNCTION service_rpc.%s FROM PUBLIC', name);
  END LOOP;
END
$$;

DO $$
DECLARE name TEXT;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_login') THEN
    FOREACH name IN ARRAY ARRAY[
      'sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
      'sensor_control_latest_desired(text)',
      'sensor_control_download(text,bigint,text)',
      'sensor_control_reserve_offer(text,bigint,text,bigint,text)',
      'sensor_control_store_offer(text,bigint,text,bigint,bigint,text,text,text)',
      'sensor_control_store_download_grant(uuid,text,timestamptz)',
      'sensor_control_mark_offer_published(uuid)',
      'sensor_control_mark_offer_failed(uuid,text)',
      'sensor_control_record_ack(text,bigint,bigint,bigint,text,text,bigint,text,text,text)',
      'sensor_control_offered_configuration(uuid,bigint,bigint,text)',
      'sensor_control_authorize_offer(uuid,bigint,bigint,text)'
    ] LOOP
      EXECUTE format('REVOKE ALL ON FUNCTION service_rpc.%s FROM huahai_admin_login', name);
    END LOOP;
  END IF;
END
$$;

GRANT EXECUTE ON FUNCTION
  service_rpc.sensor_control_register_hello(TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,JSONB),
  service_rpc.sensor_control_latest_desired(TEXT),
  service_rpc.sensor_control_download(TEXT,BIGINT,TEXT),
  service_rpc.sensor_control_reserve_offer(TEXT,BIGINT,TEXT,BIGINT,TEXT),
  service_rpc.sensor_control_store_offer(TEXT,BIGINT,TEXT,BIGINT,BIGINT,TEXT,TEXT,TEXT),
  service_rpc.sensor_control_store_download_grant(UUID,TEXT,TIMESTAMPTZ),
  service_rpc.sensor_control_mark_offer_published(UUID),
  service_rpc.sensor_control_mark_offer_failed(UUID,TEXT),
  service_rpc.sensor_control_record_ack(TEXT,BIGINT,BIGINT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT),
  service_rpc.sensor_control_offered_configuration(UUID,BIGINT,BIGINT,TEXT),
  service_rpc.sensor_control_authorize_offer(UUID,BIGINT,BIGINT,TEXT)
  TO huahai_config_dispatch;

-- Ingest gets only the tuple-proof seam; it cannot allocate seq, persist hello,
-- publish offers, or update reported state.  Roles are conditional because
-- the MQTT/ingest migrations may be installed in separate deployment stages.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_ingest') THEN
    GRANT USAGE ON SCHEMA service_rpc TO huahai_ingest;
    GRANT EXECUTE ON FUNCTION service_rpc.sensor_control_authorize_offer(UUID,BIGINT,BIGINT,TEXT)
      TO huahai_ingest;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_mqtt') THEN
    GRANT USAGE ON SCHEMA service_rpc TO huahai_mqtt;
    GRANT EXECUTE ON FUNCTION service_rpc.sensor_control_authorize_offer(UUID,BIGINT,BIGINT,TEXT)
      TO huahai_mqtt;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_worker') THEN
    GRANT USAGE ON SCHEMA service_rpc TO huahai_worker;
    GRANT EXECUTE ON FUNCTION service_rpc.sensor_control_authorize_offer(UUID,BIGINT,BIGINT,TEXT)
      TO huahai_worker;
  END IF;
END
$$;

-- A service connection must be provisioned separately; this migration emits
-- neither a password nor a credential.  The journal's existing admin RPCs are
-- intentionally not altered or enabled here.
COMMIT;
