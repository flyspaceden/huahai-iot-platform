\set ON_ERROR_STOP on

-- Candidate only.  Reviewed application packages are registered by an
-- operator-only RPC from a private artifact directory.  Browser/admin routes
-- can select a release and create a deployment target, but cannot upload
-- Python, mint a release, or perform a second approval.
--
-- This migration reuses 003's sensor_control_state and its
-- service_rpc.sensor_control_require_identity(node) identity-lock helper.
-- APP_RELEASE offers have their own immutable records and download paths but
-- consume the same monotonic next_seq/current boot nonce as CONFIG offers.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '10min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_control_state') IS NULL
     OR to_regclass('iot.sensor_control_offers') IS NULL
     OR to_regprocedure('service_rpc.sensor_control_require_identity(text)') IS NULL THEN
    RAISE EXCEPTION '007_app_releases requires 003 control dispatch and identity lock';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_data_rpc_owner')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_login') THEN
    RAISE EXCEPTION '007_app_releases requires reviewed admin roles';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_release_operator') THEN
    CREATE ROLE huahai_release_operator NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
END
$$;

ALTER ROLE huahai_release_operator NOLOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

CREATE SCHEMA IF NOT EXISTS operator_rpc;
ALTER SCHEMA operator_rpc OWNER TO huahai_schema_owner;
REVOKE ALL ON SCHEMA operator_rpc FROM PUBLIC;

CREATE TABLE IF NOT EXISTS iot.sensor_app_releases (
  release_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  version VARCHAR(32) NOT NULL UNIQUE
    CHECK (version ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'),
  manifest_raw TEXT NOT NULL CHECK (octet_length(manifest_raw) BETWEEN 1 AND 16384),
  package_sha256 CHAR(64) NOT NULL CHECK (package_sha256 ~ '^[0-9a-f]{64}$'),
  test_evidence_sha256 CHAR(64) NOT NULL CHECK (test_evidence_sha256 ~ '^[0-9a-f]{64}$'),
  target_hardware VARCHAR(128) NOT NULL,
  vendor_firmware_min VARCHAR(32) NOT NULL,
  vendor_firmware_max VARCHAR(32) NOT NULL,
  config_schema_min VARCHAR(128) NOT NULL,
  config_schema_max VARCHAR(128) NOT NULL,
  min_launcher_version VARCHAR(32) NOT NULL,
  registered_by VARCHAR(32) NOT NULL DEFAULT 'OPERATOR_CLI'
    CHECK (registered_by = 'OPERATOR_CLI'),
  registered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iot.sensor_app_release_files (
  release_id UUID NOT NULL REFERENCES iot.sensor_app_releases(release_id),
  path VARCHAR(160) NOT NULL CHECK (
    path ~ '^[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*\.py$'
    AND position('..' IN path)=0
    AND split_part(path,'/',array_length(string_to_array(path,'/'),1)) NOT IN
      ('main.py','boot.py','factory.py','credentials.py','device_config.py',
       'queue.py','mqtt_queue.py','telemetry_queue.py','telemetry-queue.json')
  ),
  size INTEGER NOT NULL CHECK (size BETWEEN 0 AND 65536),
  sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  body BYTEA NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (release_id,path),
  CHECK (octet_length(body)=size)
);

CREATE TABLE IF NOT EXISTS iot.sensor_app_gateway_capabilities (
  gateway_id UUID PRIMARY KEY REFERENCES iot.gateways(gateway_id),
  hardware VARCHAR(128) NOT NULL,
  vendor_firmware VARCHAR(32) NOT NULL,
  config_schema VARCHAR(128) NOT NULL,
  launcher_version VARCHAR(32) NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iot.sensor_app_gateway_state (
  gateway_id UUID PRIMARY KEY REFERENCES iot.gateways(gateway_id),
  deployment_version BIGINT NOT NULL DEFAULT 0 CHECK (deployment_version>=0),
  desired_deployment_id UUID,
  desired_release_id UUID,
  active_release_id UUID,
  previous_release_id UUID,
  status VARCHAR(32) NOT NULL DEFAULT 'EMPTY' CHECK (status IN (
    'EMPTY','PENDING_RELEASE','OFFERED','RECEIVED','VALIDATED','DOWNLOADING',
    'VERIFIED','REBOOT_PENDING','TRIAL_BOOT','HEALTHY','DOWNLOAD_FAILED',
    'VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED')),
  local_health VARCHAR(16) NOT NULL DEFAULT 'UNKNOWN'
    CHECK (local_health IN ('UNKNOWN','HEALTHY','FAILED')),
  cloud_confirmation BOOLEAN,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iot.sensor_app_deployments (
  deployment_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  release_id UUID NOT NULL REFERENCES iot.sensor_app_releases(release_id),
  rollback_of UUID REFERENCES iot.sensor_app_deployments(deployment_id),
  status VARCHAR(32) NOT NULL DEFAULT 'PENDING_RELEASE' CHECK (status IN (
    'PENDING_RELEASE','OFFERED','RECEIVED','VALIDATED','DOWNLOADING','VERIFIED',
    'REBOOT_PENDING','TRIAL_BOOT','HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED',
    'BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED')),
  destination_slot CHAR(1) CHECK (destination_slot IS NULL OR destination_slot IN ('A','B')),
  local_health VARCHAR(16) NOT NULL DEFAULT 'UNKNOWN'
    CHECK (local_health IN ('UNKNOWN','HEALTHY','FAILED')),
  cloud_confirmation BOOLEAN,
  last_error VARCHAR(128),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS iot.sensor_app_deployment_writes (
  actor_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  key_hash CHAR(64) NOT NULL CHECK (key_hash ~ '^[0-9a-f]{64}$'),
  request_hash CHAR(64) NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  result JSONB NOT NULL CHECK (jsonb_typeof(result)='object'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (actor_id,key_hash)
);

CREATE TABLE IF NOT EXISTS iot.sensor_app_offers (
  offer_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  deployment_id UUID NOT NULL REFERENCES iot.sensor_app_deployments(deployment_id),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL,
  control_epoch BIGINT NOT NULL CHECK (control_epoch>=0),
  seq BIGINT NOT NULL CHECK (seq>=0),
  nonce VARCHAR(128) NOT NULL CHECK (nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  release_id UUID NOT NULL REFERENCES iot.sensor_app_releases(release_id),
  version VARCHAR(32) NOT NULL,
  package_hash CHAR(64) NOT NULL CHECK (package_hash ~ '^[0-9a-f]{64}$'),
  offer_manifest TEXT NOT NULL CHECK (octet_length(offer_manifest)<=4096),
  offer_hash CHAR(64) NOT NULL CHECK (offer_hash ~ '^[0-9a-f]{64}$'),
  signature CHAR(64) NOT NULL CHECK (signature ~ '^[0-9a-f]{64}$'),
  publish_attempts INTEGER NOT NULL DEFAULT 0 CHECK (publish_attempts>=0),
  last_publish_error VARCHAR(64),
  published_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT sensor_app_offers_deployment_nonce_uq
    UNIQUE (deployment_id,control_epoch,nonce,release_id,package_hash),
  UNIQUE (gateway_id,control_epoch,seq)
);

-- A rollback is a new deployment and may intentionally target the same
-- immutable package again during one boot session.  Keep idempotency scoped to
-- that deployment while retaining the gateway/epoch/seq uniqueness guard.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='iot.sensor_app_offers'::regclass
      AND conname='sensor_app_offers_gateway_id_control_epoch_nonce_release_id_key'
  ) AND NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='iot.sensor_app_offers'::regclass
      AND conname='sensor_app_offers_deployment_nonce_uq'
  ) THEN
    ALTER TABLE iot.sensor_app_offers
      DROP CONSTRAINT sensor_app_offers_gateway_id_control_epoch_nonce_release_id_key;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='iot.sensor_app_offers'::regclass
      AND conname='sensor_app_offers_deployment_nonce_uq'
  ) THEN
    ALTER TABLE iot.sensor_app_offers ADD CONSTRAINT
      sensor_app_offers_deployment_nonce_uq
      UNIQUE (deployment_id,control_epoch,nonce,release_id,package_hash);
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS iot.sensor_app_download_grants (
  grant_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  offer_id UUID NOT NULL REFERENCES iot.sensor_app_offers(offer_id),
  token_hash CHAR(64) NOT NULL CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (offer_id,token_hash),
  CHECK (revoked_at IS NULL OR revoked_at>=created_at)
);
ALTER TABLE iot.sensor_app_download_grants
  ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS iot.sensor_app_acks (
  ack_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  offer_id UUID REFERENCES iot.sensor_app_offers(offer_id),
  deployment_id UUID REFERENCES iot.sensor_app_deployments(deployment_id),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL,
  control_epoch BIGINT NOT NULL CHECK (control_epoch>=0),
  offer_seq BIGINT NOT NULL CHECK (offer_seq>=0),
  ack_seq BIGINT NOT NULL CHECK (ack_seq>=0),
  nonce VARCHAR(128) NOT NULL CHECK (nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  boot_id VARCHAR(128) NOT NULL CHECK (boot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  version VARCHAR(32) NOT NULL,
  package_hash CHAR(64) NOT NULL CHECK (package_hash ~ '^[0-9a-f]{64}$'),
  destination_slot CHAR(1) NOT NULL CHECK (destination_slot IN ('A','B')),
  status VARCHAR(32) NOT NULL CHECK (status IN (
    'RECEIVED','DOWNLOADING','VERIFIED','REBOOT_PENDING','TRIAL_BOOT','HEALTHY',
    'DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED')),
  local_health VARCHAR(16) NOT NULL CHECK (local_health IN ('UNKNOWN','HEALTHY','FAILED')),
  cloud_confirmation BOOLEAN,
  error_code VARCHAR(128),
  accepted BOOLEAN NOT NULL,
  advanced BOOLEAN NOT NULL,
  reason_code VARCHAR(64) NOT NULL CHECK (reason_code ~ '^[A-Z0-9_]{1,64}$'),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (gateway_id,control_epoch,boot_id,ack_seq)
);

CREATE INDEX IF NOT EXISTS sensor_app_pending_idx
  ON iot.sensor_app_deployments(gateway_id,status,updated_at);
CREATE INDEX IF NOT EXISTS sensor_app_offer_lookup_idx
  ON iot.sensor_app_offers(gateway_id,control_epoch,seq,release_id,package_hash);
CREATE INDEX IF NOT EXISTS sensor_app_grant_lookup_idx
  ON iot.sensor_app_download_grants(token_hash,expires_at);

-- New tables are visible only through their fixed function owners.  Admin
-- functions receive scoped capability checks; the dispatch service receives
-- its own narrow RPCs and no browser role can call operator registration.
DO $$
DECLARE name TEXT;
BEGIN
  FOREACH name IN ARRAY ARRAY[
    'sensor_app_releases','sensor_app_release_files','sensor_app_gateway_capabilities',
    'sensor_app_gateway_state','sensor_app_deployments','sensor_app_deployment_writes',
    'sensor_app_offers','sensor_app_download_grants','sensor_app_acks'
  ] LOOP
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY',name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY',name);
    EXECUTE format('DROP POLICY IF EXISTS sensor_app_dispatch_owner ON iot.%I',name);
    EXECUTE format('CREATE POLICY sensor_app_dispatch_owner ON iot.%I TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)',name);
    EXECUTE format('DROP POLICY IF EXISTS sensor_app_admin_owner ON iot.%I',name);
    IF name IN ('sensor_app_releases','sensor_app_release_files') THEN
      EXECUTE format('CREATE POLICY sensor_app_admin_owner ON iot.%I TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(true)',name);
    ELSIF name='sensor_app_download_grants' THEN
      EXECUTE format('CREATE POLICY sensor_app_admin_owner ON iot.%I TO huahai_admin_data_rpc_owner USING(false) WITH CHECK(false)',name);
    ELSE
      EXECUTE format('CREATE POLICY sensor_app_admin_owner ON iot.%I TO huahai_admin_data_rpc_owner USING(iam.capability_allows_gateway(gateway_id)) WITH CHECK(iam.capability_allows_gateway(gateway_id))',name);
    END IF;
  END LOOP;
END
$$;
GRANT USAGE ON SCHEMA iot,public TO huahai_config_dispatch_owner;
GRANT USAGE ON SCHEMA operator_rpc TO huahai_release_operator;
GRANT EXECUTE ON FUNCTION public.digest(TEXT,TEXT) TO huahai_config_dispatch_owner;
GRANT SELECT,INSERT ON iot.sensor_app_releases TO huahai_config_dispatch_owner;
GRANT SELECT,INSERT ON iot.sensor_app_release_files TO huahai_config_dispatch_owner;
-- PostgreSQL requires an UPDATE privilege on at least one column for a
-- locking SELECT.  These key-column grants are lock capability only; the
-- immutable triggers below reject updates/deletes of release evidence.
GRANT UPDATE (release_id) ON iot.sensor_app_releases TO huahai_config_dispatch_owner;
GRANT UPDATE (deployment_id) ON iot.sensor_app_deployments TO huahai_config_dispatch_owner;
GRANT UPDATE (gateway_id) ON iot.sensor_app_gateway_state TO huahai_config_dispatch_owner;
GRANT UPDATE (gateway_id) ON iot.sensor_app_gateway_capabilities TO huahai_config_dispatch_owner;
GRANT SELECT ON iot.sensor_app_gateway_capabilities,iot.sensor_app_gateway_state,iot.sensor_app_deployments,
  iot.sensor_app_offers,iot.sensor_app_download_grants,iot.sensor_app_acks TO huahai_config_dispatch_owner;
GRANT INSERT ON iot.sensor_app_download_grants TO huahai_config_dispatch_owner;
GRANT UPDATE (publish_attempts,last_publish_error,published_at)
  ON iot.sensor_app_offers TO huahai_config_dispatch_owner;
GRANT INSERT ON iot.sensor_app_offers,iot.sensor_app_acks TO huahai_config_dispatch_owner;
GRANT UPDATE (next_seq) ON iot.sensor_control_state TO huahai_config_dispatch_owner;
GRANT UPDATE (status,destination_slot,local_health,cloud_confirmation,last_error,updated_at)
  ON iot.sensor_app_deployments TO huahai_config_dispatch_owner;
GRANT UPDATE (deployment_version,desired_deployment_id,desired_release_id,active_release_id,
  previous_release_id,status,local_health,cloud_confirmation,updated_at)
  ON iot.sensor_app_gateway_state TO huahai_config_dispatch_owner;
GRANT SELECT ON iot.sensor_app_releases,iot.sensor_app_release_files,iot.sensor_app_gateway_capabilities
  TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.sensor_app_gateway_state TO huahai_admin_data_rpc_owner;
GRANT SELECT,INSERT ON iot.sensor_app_deployments,iot.sensor_app_deployment_writes TO huahai_admin_data_rpc_owner;
GRANT INSERT ON iot.sensor_app_gateway_state TO huahai_admin_data_rpc_owner;
GRANT UPDATE (release_id) ON iot.sensor_app_releases TO huahai_admin_data_rpc_owner;
GRANT UPDATE (deployment_id) ON iot.sensor_app_deployments TO huahai_admin_data_rpc_owner;
GRANT UPDATE (gateway_id) ON iot.sensor_app_gateway_capabilities TO huahai_admin_data_rpc_owner;
GRANT UPDATE (gateway_id) ON iot.sensor_app_gateway_state TO huahai_admin_data_rpc_owner;
GRANT UPDATE (key_hash) ON iot.sensor_app_deployment_writes TO huahai_admin_data_rpc_owner;
GRANT UPDATE (deployment_version,desired_deployment_id,desired_release_id,status,local_health,cloud_confirmation,updated_at)
  ON iot.sensor_app_gateway_state TO huahai_admin_data_rpc_owner;

-- Compatibility versions are dotted decimal strings.  Keep the comparison
-- inside the trusted database function so an admin request cannot select a
-- package merely because its hardware label happens to match.
CREATE OR REPLACE FUNCTION iot.sensor_app_version_key(p_value TEXT)
RETURNS BIGINT[] LANGUAGE SQL IMMUTABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
  SELECT ARRAY[
    split_part(p_value,'.',1)::bigint,
    COALESCE(NULLIF(split_part(p_value,'.',2),''),'0')::bigint,
    COALESCE(NULLIF(split_part(p_value,'.',3),''),'0')::bigint,
    COALESCE(NULLIF(split_part(p_value,'.',4),''),'0')::bigint
  ]
$$;
ALTER FUNCTION iot.sensor_app_version_key(TEXT) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_app_version_key(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.sensor_app_version_key(TEXT)
  TO huahai_config_dispatch_owner,huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION iot.sensor_app_release_immutable()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'application release registry is immutable';
END
$$;
ALTER FUNCTION iot.sensor_app_release_immutable() OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_app_release_immutable() FROM PUBLIC;
DROP TRIGGER IF EXISTS sensor_app_release_no_update_delete ON iot.sensor_app_releases;
CREATE TRIGGER sensor_app_release_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_app_releases
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_app_release_immutable();
DROP TRIGGER IF EXISTS sensor_app_release_file_no_update_delete ON iot.sensor_app_release_files;
CREATE TRIGGER sensor_app_release_file_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_app_release_files
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_app_release_immutable();
DROP TRIGGER IF EXISTS sensor_app_deployment_write_no_update_delete ON iot.sensor_app_deployment_writes;
CREATE TRIGGER sensor_app_deployment_write_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_app_deployment_writes
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_app_release_immutable();

-- -------------------------------------------------------------------------
-- Operator-only registry registration from a fixed private artifact bundle.
-- -------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION operator_rpc.sensor_app_release_register(
  p_manifest TEXT, p_package_hash TEXT, p_evidence_hash TEXT, p_files TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,operator_rpc,iot AS $$
DECLARE body JSONB; files JSONB; item JSONB; expected JSONB; release_row iot.sensor_app_releases%ROWTYPE;
DECLARE file_body BYTEA; measured BIGINT:=0; file_count INTEGER:=0; distinct_count INTEGER:=0;
DECLARE manifest_count INTEGER; supplied_count INTEGER; total_size BIGINT;
DECLARE item_size INTEGER; expected_size INTEGER; firmware_min_key BIGINT[];
DECLARE firmware_max_key BIGINT[]; launcher_key BIGINT[];
DECLARE existing iot.sensor_app_releases%ROWTYPE;
BEGIN
  IF p_manifest IS NULL OR octet_length(p_manifest)<1 OR octet_length(p_manifest)>16384
     OR p_package_hash IS NULL OR p_package_hash !~ '^[0-9a-f]{64}$'
     OR p_evidence_hash IS NULL OR p_evidence_hash !~ '^[0-9a-f]{64}$'
     OR p_files IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  BEGIN
    body:=p_manifest::jsonb; files:=p_files::jsonb;
    IF jsonb_typeof(body)<>'object' OR jsonb_typeof(files)<>'array'
       OR jsonb_typeof(body->'files')<>'array' THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
    END IF;
    manifest_count:=jsonb_array_length(body->'files');
    supplied_count:=jsonb_array_length(files);
    total_size:=(body->>'total_size')::bigint;
    IF manifest_count<1 OR manifest_count>32 OR supplied_count<>manifest_count
       OR total_size<1 OR total_size>131072 THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
    END IF;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
  END;
  IF body-ARRAY[
      'schema','version','files','total_size','target_hardware','vendor_firmware_min',
     'vendor_firmware_max','config_schema_min','config_schema_max','min_launcher_version']<>'{}'::jsonb
     OR body->>'schema' IS DISTINCT FROM 'HH-APP-PACKAGE-v1'
     OR jsonb_typeof(body->'version')<>'string'
     OR body->>'version' IS NULL OR body->>'version' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
     OR jsonb_typeof(body->'total_size')<>'number'
     OR body->>'total_size' !~ '^[1-9][0-9]{0,5}$'
     OR body->>'target_hardware' IS NULL OR body->>'target_hardware' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR jsonb_typeof(body->'vendor_firmware_min')<>'string'
     OR body->>'vendor_firmware_min' IS NULL OR body->>'vendor_firmware_min' !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR jsonb_typeof(body->'vendor_firmware_max')<>'string'
     OR body->>'vendor_firmware_max' IS NULL OR body->>'vendor_firmware_max' !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR jsonb_typeof(body->'config_schema_min')<>'string'
     OR body->>'config_schema_min' IS NULL OR body->>'config_schema_min' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR jsonb_typeof(body->'config_schema_max')<>'string'
     OR body->>'config_schema_max' IS NULL OR body->>'config_schema_max' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR jsonb_typeof(body->'min_launcher_version')<>'string'
     OR body->>'min_launcher_version' IS NULL OR body->>'min_launcher_version' !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR body->>'config_schema_min'<>body->>'config_schema_max'
     OR encode(public.digest(p_manifest,'sha256'),'hex')<>p_package_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
  END IF;
  BEGIN
    firmware_min_key:=iot.sensor_app_version_key(body->>'vendor_firmware_min');
    firmware_max_key:=iot.sensor_app_version_key(body->>'vendor_firmware_max');
    launcher_key:=iot.sensor_app_version_key(body->>'min_launcher_version');
    IF firmware_min_key>firmware_max_key THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
    END IF;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
  END;
  SELECT count(DISTINCT value->>'path') INTO distinct_count
    FROM jsonb_array_elements(body->'files');
  IF distinct_count<>manifest_count THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  -- Validate both the immutable manifest entries and the operator-supplied
  -- bytes.  A file hash supplied separately must match the manifest entry;
  -- otherwise the box would receive a registered package that can never pass
  -- its launcher hash check.
  FOR expected IN SELECT value FROM jsonb_array_elements(body->'files') LOOP
    IF jsonb_typeof(expected)<>'object' OR expected-ARRAY['path','size','sha256']<>'{}'::jsonb
       OR jsonb_typeof(expected->'path')<>'string' OR jsonb_typeof(expected->'size')<>'number'
       OR jsonb_typeof(expected->'sha256')<>'string'
       OR expected->>'path' !~ '^[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*\.py$'
       OR position('..' IN expected->>'path')>0
       OR expected->>'path' ~ '(^|/)(main|boot|factory|credentials|device_config|queue|mqtt_queue|telemetry_queue|telemetry-queue)\.py$'
       OR expected->>'size' !~ '^(0|[1-9][0-9]{0,5})$'
       OR expected->>'sha256' !~ '^[0-9a-f]{64}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID';
    END IF;
    BEGIN expected_size:=(expected->>'size')::integer;
      EXCEPTION WHEN others THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END;
    IF expected_size<0 OR expected_size>65536 THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  END LOOP;
  FOR item IN SELECT value FROM jsonb_array_elements(files) LOOP
    IF jsonb_typeof(item)<>'object' OR item-ARRAY['path','size','sha256','body_b64']<>'{}'::jsonb
       OR jsonb_typeof(item->'path')<>'string' OR jsonb_typeof(item->'size')<>'number'
       OR jsonb_typeof(item->'sha256')<>'string' OR jsonb_typeof(item->'body_b64')<>'string'
       OR item->>'path' !~ '^[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*\.py$'
       OR position('..' IN item->>'path')>0
       OR item->>'path' ~ '(^|/)(main|boot|factory|credentials|device_config|queue|mqtt_queue|telemetry_queue|telemetry-queue)\.py$'
       OR item->>'size' !~ '^(0|[1-9][0-9]{0,5})$'
       OR item->>'sha256' !~ '^[0-9a-f]{64}$'
       OR item->>'body_b64' IS NULL OR item->>'body_b64' !~ '^[A-Za-z0-9+/]*={0,2}$'
       OR length(item->>'body_b64')%4<>0 THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
    BEGIN
      item_size:=(item->>'size')::integer;
      SELECT value INTO expected FROM jsonb_array_elements(body->'files')
        WHERE value->>'path'=item->>'path' LIMIT 1;
      file_body:=decode(item->>'body_b64','base64');
    EXCEPTION WHEN others THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END;
    IF expected IS NULL OR expected->>'size' IS DISTINCT FROM item->>'size'
       OR expected->>'sha256' IS DISTINCT FROM item->>'sha256'
       OR octet_length(file_body)<>item_size
       OR encode(public.digest(file_body,'sha256'),'hex')<>(item->>'sha256') THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
    measured:=measured+octet_length(file_body); file_count:=file_count+1;
  END LOOP;
  SELECT count(DISTINCT value->>'path') INTO distinct_count
    FROM jsonb_array_elements(files);
  IF measured<>total_size OR file_count<>manifest_count OR distinct_count<>file_count THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  SELECT * INTO existing FROM iot.sensor_app_releases WHERE version=body->>'version';
  IF FOUND THEN
    IF existing.package_sha256<>p_package_hash OR existing.test_evidence_sha256<>p_evidence_hash
       OR existing.manifest_raw<>p_manifest THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_VERSION_CONFLICT'; END IF;
    RETURN jsonb_build_object('release_id',existing.release_id,'version',existing.version,
      'manifest_raw',existing.manifest_raw,'package_sha256',existing.package_sha256,
      'test_evidence_sha256',existing.test_evidence_sha256,'registered_at',existing.registered_at,
      'replayed',true);
  END IF;
  INSERT INTO iot.sensor_app_releases(version,manifest_raw,package_sha256,test_evidence_sha256,
    target_hardware,vendor_firmware_min,vendor_firmware_max,config_schema_min,config_schema_max,min_launcher_version)
  VALUES(body->>'version',p_manifest,p_package_hash,p_evidence_hash,body->>'target_hardware',
    body->>'vendor_firmware_min',body->>'vendor_firmware_max',body->>'config_schema_min',
    body->>'config_schema_max',body->>'min_launcher_version') RETURNING * INTO release_row;
  FOR item IN SELECT value FROM jsonb_array_elements(files) LOOP
    file_body:=decode(item->>'body_b64','base64');
    INSERT INTO iot.sensor_app_release_files(release_id,path,size,sha256,body)
      VALUES(release_row.release_id,item->>'path',(item->>'size')::integer,item->>'sha256',file_body);
  END LOOP;
  RETURN jsonb_build_object('release_id',release_row.release_id,'version',release_row.version,
    'manifest_raw',release_row.manifest_raw,'package_sha256',release_row.package_sha256,
    'test_evidence_sha256',release_row.test_evidence_sha256,'registered_at',release_row.registered_at,
    'replayed',false);
END
$$;
ALTER FUNCTION operator_rpc.sensor_app_release_register(TEXT,TEXT,TEXT,TEXT)
  OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION operator_rpc.sensor_app_release_register(TEXT,TEXT,TEXT,TEXT) FROM PUBLIC;

-- -------------------------------------------------------------------------
-- Admin release listing, deployment selection and rollback.
-- -------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_release_list()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
BEGIN
  PERFORM iam.require_capability('sensor.read');
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object(
    'release_id',r.release_id,'version',r.version,'package_sha256',r.package_sha256,
    'test_evidence_sha256',r.test_evidence_sha256,'target_hardware',r.target_hardware,
    'vendor_firmware_min',r.vendor_firmware_min,'vendor_firmware_max',r.vendor_firmware_max,
    'config_schema_min',r.config_schema_min,'config_schema_max',r.config_schema_max,
    'min_launcher_version',r.min_launcher_version,'registered_at',r.registered_at)
    ORDER BY r.version DESC) FROM iot.sensor_app_releases r),'[]'::jsonb);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_release_get(p_version TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE result JSONB;
BEGIN
  PERFORM iam.require_capability('sensor.read');
  SELECT jsonb_build_object('release_id',r.release_id,'version',r.version,'manifest_raw',r.manifest_raw,
    'package_sha256',r.package_sha256,'test_evidence_sha256',r.test_evidence_sha256,
    'target_hardware',r.target_hardware,'vendor_firmware_min',r.vendor_firmware_min,
    'vendor_firmware_max',r.vendor_firmware_max,'config_schema_min',r.config_schema_min,
    'config_schema_max',r.config_schema_max,'min_launcher_version',r.min_launcher_version,
    'registered_at',r.registered_at) INTO result FROM iot.sensor_app_releases r WHERE r.version=p_version;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_deployment_scope(p_deployment UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE result JSONB;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  SELECT jsonb_build_object('gateway_id',d.gateway_id,'station_id',g.station_id,
    'organization_id',s.organization_id) INTO result
  FROM iot.sensor_app_deployments d JOIN iot.gateways g USING(gateway_id)
    JOIN iot.stations s USING(station_id) WHERE d.deployment_id=p_deployment;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF NOT iam.capability_allows((result->>'organization_id')::uuid,(result->>'station_id')::uuid) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_deployment_get(p_deployment UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE result JSONB;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  SELECT jsonb_build_object('deployment_id',d.deployment_id,'gateway_id',d.gateway_id,
    'release_id',d.release_id,'version',r.version,'status',d.status,'rollback_of',d.rollback_of,
    'destination_slot',d.destination_slot,'local_health',d.local_health,
    'cloud_confirmation',d.cloud_confirmation,'last_error',d.last_error,
    'device_applied',(d.status='HEALTHY' AND d.local_health='HEALTHY'),
    'cloud_confirmed',coalesce(d.cloud_confirmation,false),
    'created_at',d.created_at,'updated_at',d.updated_at) INTO result
  FROM iot.sensor_app_deployments d JOIN iot.sensor_app_releases r USING(release_id)
  WHERE d.deployment_id=p_deployment;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF NOT iam.capability_allows_gateway((result->>'gateway_id')::uuid) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_deployment_create(
  p_gateway UUID, p_version TEXT, p_expected BIGINT, p_key_hash TEXT,
  p_request_hash TEXT, p_trace UUID
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; gateway_row iot.gateways%ROWTYPE; station_row iot.stations%ROWTYPE;
DECLARE release_row iot.sensor_app_releases%ROWTYPE; cap iot.sensor_app_gateway_capabilities%ROWTYPE;
DECLARE state_row iot.sensor_app_gateway_state%ROWTYPE; deployment_row iot.sensor_app_deployments%ROWTYPE;
DECLARE cached JSONB; result JSONB;
BEGIN
  actor:=iam.require_capability('gateway.update');
  IF p_gateway IS NULL OR p_version IS NULL OR p_expected IS NULL OR p_expected<0
     OR p_key_hash IS NULL OR p_key_hash !~ '^[0-9a-f]{64}$'
     OR p_request_hash IS NULL OR p_request_hash !~ '^[0-9a-f]{64}$' OR p_trace IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  SELECT * INTO gateway_row FROM iot.gateways WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows_gateway(p_gateway) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT * INTO station_row FROM iot.stations WHERE station_id=gateway_row.station_id FOR SHARE;
  SELECT * INTO release_row FROM iot.sensor_app_releases WHERE version=p_version FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT * INTO cap FROM iot.sensor_app_gateway_capabilities WHERE gateway_id=p_gateway FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_CAPABILITY_UNAVAILABLE'; END IF;
  IF cap.hardware<>release_row.target_hardware OR cap.config_schema<>release_row.config_schema_min
     OR release_row.config_schema_min<>release_row.config_schema_max
     OR cap.vendor_firmware !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR cap.launcher_version !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR release_row.vendor_firmware_min !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR release_row.vendor_firmware_max !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR release_row.min_launcher_version !~ '^[0-9]+(\.[0-9]+){0,3}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE'; END IF;
  BEGIN
    IF iot.sensor_app_version_key(cap.vendor_firmware)<iot.sensor_app_version_key(release_row.vendor_firmware_min)
       OR iot.sensor_app_version_key(cap.vendor_firmware)>iot.sensor_app_version_key(release_row.vendor_firmware_max)
       OR iot.sensor_app_version_key(cap.launcher_version)<iot.sensor_app_version_key(release_row.min_launcher_version) THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE';
    END IF;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE';
  END;
  IF NOT EXISTS (SELECT 1 FROM iot.sensor_app_deployment_writes w
    WHERE w.actor_id=actor AND w.key_hash=p_key_hash) THEN
    NULL;
  ELSE
    SELECT w.result INTO cached FROM iot.sensor_app_deployment_writes AS w
      WHERE w.actor_id=actor AND w.key_hash=p_key_hash FOR UPDATE;
    IF (SELECT request_hash FROM iot.sensor_app_deployment_writes w
      WHERE w.actor_id=actor AND w.key_hash=p_key_hash)<>p_request_hash THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
    RETURN cached||'{"replayed":true}'::jsonb;
  END IF;
  INSERT INTO iot.sensor_app_gateway_state(gateway_id) VALUES(p_gateway) ON CONFLICT DO NOTHING;
  SELECT * INTO state_row FROM iot.sensor_app_gateway_state WHERE gateway_id=p_gateway FOR UPDATE;
  IF state_row.deployment_version<>p_expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF state_row.status NOT IN ('EMPTY','HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED') THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_CONFLICT'; END IF;
  INSERT INTO iot.sensor_app_deployments(gateway_id,release_id,status)
    VALUES(p_gateway,release_row.release_id,'PENDING_RELEASE') RETURNING * INTO deployment_row;
  UPDATE iot.sensor_app_gateway_state SET deployment_version=deployment_version+1,
    desired_deployment_id=deployment_row.deployment_id,desired_release_id=release_row.release_id,
    status='PENDING_RELEASE',local_health='UNKNOWN',cloud_confirmation=NULL,updated_at=now()
    WHERE gateway_id=p_gateway;
  result:=jsonb_build_object('deployment_id',deployment_row.deployment_id,'gateway_id',p_gateway,
    'release_id',release_row.release_id,'version',release_row.version,'status','PENDING_RELEASE',
    'device_applied',false,'cloud_confirmed',false);
  INSERT INTO iot.sensor_app_deployment_writes(actor_id,key_hash,request_hash,gateway_id,result)
    VALUES(actor,p_key_hash,p_request_hash,p_gateway,result);
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.app_release.create',
    'idempotency_key_hash',p_key_hash,'audit_event',jsonb_build_object('trace_id',p_trace,
      'occurred_at',clock_timestamp(),'organization_id',station_row.organization_id,
      'station_id',station_row.station_id,'reason_code','APP_RELEASE_DEPLOYMENT_CREATED')),
    'gateway',p_gateway::text,NULL,result);
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_deployment_rollback(
  p_deployment UUID, p_expected BIGINT, p_key_hash TEXT, p_request_hash TEXT, p_trace UUID
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; source iot.sensor_app_deployments%ROWTYPE; state_row iot.sensor_app_gateway_state%ROWTYPE;
DECLARE previous iot.sensor_app_releases%ROWTYPE; deployment_row iot.sensor_app_deployments%ROWTYPE;
DECLARE cached JSONB; result JSONB;
BEGIN
  actor:=iam.require_capability('gateway.update');
  IF p_deployment IS NULL OR p_expected IS NULL OR p_expected<0
     OR p_key_hash IS NULL OR p_key_hash !~ '^[0-9a-f]{64}$'
     OR p_request_hash IS NULL OR p_request_hash !~ '^[0-9a-f]{64}$' OR p_trace IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  SELECT * INTO source FROM iot.sensor_app_deployments WHERE deployment_id=p_deployment FOR SHARE;
  IF NOT FOUND OR NOT iam.capability_allows_gateway(source.gateway_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF EXISTS (SELECT 1 FROM iot.sensor_app_deployment_writes w
    WHERE w.actor_id=actor AND w.key_hash=p_key_hash) THEN
    SELECT w.result INTO cached FROM iot.sensor_app_deployment_writes AS w
      WHERE w.actor_id=actor AND w.key_hash=p_key_hash FOR UPDATE;
    IF (SELECT request_hash FROM iot.sensor_app_deployment_writes w
      WHERE w.actor_id=actor AND w.key_hash=p_key_hash)<>p_request_hash THEN
      RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
    RETURN cached||'{"replayed":true}'::jsonb;
  END IF;
  INSERT INTO iot.sensor_app_gateway_state(gateway_id) VALUES(source.gateway_id) ON CONFLICT DO NOTHING;
  SELECT * INTO state_row FROM iot.sensor_app_gateway_state WHERE gateway_id=source.gateway_id FOR UPDATE;
  IF state_row.deployment_version<>p_expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF state_row.desired_deployment_id IS DISTINCT FROM p_deployment THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_CONFLICT';
  END IF;
  IF state_row.status NOT IN ('HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED') THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_CONFLICT'; END IF;
  IF state_row.previous_release_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:NO_PREVIOUS_HEALTHY_RELEASE'; END IF;
  SELECT * INTO previous FROM iot.sensor_app_releases WHERE release_id=state_row.previous_release_id FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:NO_PREVIOUS_HEALTHY_RELEASE'; END IF;
  INSERT INTO iot.sensor_app_deployments(gateway_id,release_id,rollback_of,status)
    VALUES(source.gateway_id,previous.release_id,p_deployment,'PENDING_RELEASE') RETURNING * INTO deployment_row;
  UPDATE iot.sensor_app_gateway_state SET deployment_version=deployment_version+1,
    desired_deployment_id=deployment_row.deployment_id,desired_release_id=previous.release_id,
    status='PENDING_RELEASE',local_health='UNKNOWN',cloud_confirmation=NULL,updated_at=now()
    WHERE gateway_id=source.gateway_id;
  result:=jsonb_build_object('deployment_id',deployment_row.deployment_id,'gateway_id',source.gateway_id,
    'release_id',previous.release_id,'version',previous.version,'status','PENDING_RELEASE',
    'rollback_of',p_deployment,'device_applied',false,'cloud_confirmed',false);
  INSERT INTO iot.sensor_app_deployment_writes(actor_id,key_hash,request_hash,gateway_id,result)
    VALUES(actor,p_key_hash,p_request_hash,source.gateway_id,result);
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.app_release.rollback',
    'idempotency_key_hash',p_key_hash,'audit_event',jsonb_build_object('trace_id',p_trace,
      'occurred_at',clock_timestamp(),'organization_id',(SELECT organization_id FROM iot.stations
        WHERE station_id=(SELECT station_id FROM iot.gateways WHERE gateway_id=source.gateway_id)),
      'station_id',(SELECT station_id FROM iot.gateways WHERE gateway_id=source.gateway_id),
      'reason_code','APP_RELEASE_ROLLBACK_CREATED')),
    'gateway',source.gateway_id::text,NULL,result);
  RETURN result;
END
$$;

-- -------------------------------------------------------------------------
-- Device APP_RELEASE offer, grant, ACK and fixed-path download RPCs.
-- -------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION service_rpc.sensor_app_pending_release(p_node TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE result JSONB;
BEGIN
  PERFORM service_rpc.sensor_control_require_identity(p_node);
  SELECT jsonb_build_object('deployment_id',d.deployment_id,'gateway_id',d.gateway_id,
    'node_id',g.node_id,'release_id',r.release_id,'version',r.version,
    'manifest_raw',r.manifest_raw,'package_sha256',r.package_sha256,
    'test_evidence_sha256',r.test_evidence_sha256,'registered_at',r.registered_at,
    'hardware',c.hardware,'vendor_firmware',c.vendor_firmware,'config_schema',c.config_schema,
    'launcher_version',c.launcher_version)
    INTO result FROM iot.sensor_app_gateway_state s
    JOIN iot.sensor_app_deployments d ON d.deployment_id=s.desired_deployment_id
    JOIN iot.sensor_app_releases r ON r.release_id=d.release_id
    JOIN iot.gateways g ON g.gateway_id=d.gateway_id
    JOIN iot.sensor_app_gateway_capabilities c ON c.gateway_id=d.gateway_id
    WHERE g.node_id=p_node AND d.status IN ('PENDING_RELEASE','OFFERED','RECEIVED',
      'DOWNLOADING','VERIFIED','REBOOT_PENDING','TRIAL_BOOT');
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_reserve_offer(
  p_deployment UUID,p_gateway UUID,p_node TEXT,p_epoch BIGINT,p_nonce TEXT,
  p_release UUID,p_version TEXT,p_package_hash TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE state_row iot.sensor_control_state%ROWTYPE; app_state iot.sensor_app_gateway_state%ROWTYPE;
DECLARE deployment_row iot.sensor_app_deployments%ROWTYPE;
DECLARE release_row iot.sensor_app_releases%ROWTYPE; existing iot.sensor_app_offers%ROWTYPE;
DECLARE identity_gateway UUID;
BEGIN
  IF p_deployment IS NULL OR p_gateway IS NULL OR p_release IS NULL
    OR p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    OR p_epoch IS NULL OR p_epoch<0 OR p_nonce IS NULL
    OR p_nonce !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
    OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
    OR p_package_hash IS NULL OR p_package_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_INVALID';
  END IF;
  identity_gateway:=service_rpc.sensor_control_require_identity(p_node);
  IF identity_gateway IS DISTINCT FROM p_gateway THEN
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED';
  END IF;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND OR state_row.node_id<>p_node THEN
    RAISE EXCEPTION 'HUAI_REASON:CONTROL_NODE_MISMATCH';
  END IF;
  SELECT * INTO app_state FROM iot.sensor_app_gateway_state WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND OR app_state.desired_deployment_id IS DISTINCT FROM p_deployment
    OR app_state.desired_release_id IS DISTINCT FROM p_release THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_INVALID';
  END IF;
  SELECT * INTO deployment_row FROM iot.sensor_app_deployments WHERE deployment_id=p_deployment FOR SHARE;
  IF NOT FOUND OR deployment_row.gateway_id<>p_gateway OR deployment_row.release_id<>p_release
    OR deployment_row.status NOT IN ('PENDING_RELEASE','OFFERED','RECEIVED','DOWNLOADING','VERIFIED','REBOOT_PENDING','TRIAL_BOOT') THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_INVALID'; END IF;
  SELECT * INTO release_row FROM iot.sensor_app_releases WHERE release_id=p_release FOR SHARE;
  IF NOT FOUND OR release_row.version<>p_version OR release_row.package_sha256<>p_package_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_INVALID'; END IF;
  IF state_row.control_epoch<>p_epoch OR state_row.current_boot_nonce<>p_nonce
    THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_SESSION_MISMATCH'; END IF;
  SELECT * INTO existing FROM iot.sensor_app_offers WHERE deployment_id=p_deployment
    AND control_epoch=p_epoch AND nonce=p_nonce AND release_id=p_release AND package_hash=p_package_hash;
  IF FOUND THEN
    RETURN jsonb_build_object('deployment_id',existing.deployment_id,'gateway_id',existing.gateway_id,
      'node_id',existing.node_id,'control_epoch',existing.control_epoch,'nonce',existing.nonce,
      'seq',existing.seq,'release_id',existing.release_id,'version',existing.version,
      'package_hash',existing.package_hash,'offer_id',existing.offer_id,
      'offer_manifest',existing.offer_manifest,'signature',existing.signature,
      'manifest_path','/api/iot/control/v1/devices/'||existing.node_id||'/app-releases/'||existing.version||'/manifest');
  END IF;
  RETURN jsonb_build_object('deployment_id',p_deployment,'gateway_id',p_gateway,'node_id',p_node,
    'control_epoch',p_epoch,'nonce',p_nonce,'seq',state_row.next_seq,'release_id',p_release,
    'version',p_version,'package_hash',p_package_hash,'offer_id',NULL,'offer_manifest',NULL);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_store_offer(
  p_deployment UUID,p_gateway UUID,p_node TEXT,p_epoch BIGINT,p_nonce TEXT,p_seq BIGINT,
  p_release UUID,p_version TEXT,p_package_hash TEXT,p_manifest TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE state_row iot.sensor_control_state%ROWTYPE; release_row iot.sensor_app_releases%ROWTYPE;
DECLARE deployment_row iot.sensor_app_deployments%ROWTYPE;
DECLARE app_state iot.sensor_app_gateway_state%ROWTYPE;
DECLARE body JSONB; existing iot.sensor_app_offers%ROWTYPE; inserted iot.sensor_app_offers%ROWTYPE;
DECLARE identity_gateway UUID;
BEGIN
  IF p_deployment IS NULL OR p_gateway IS NULL OR p_release IS NULL
    OR p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    OR p_epoch IS NULL OR p_epoch<0 OR p_nonce IS NULL
    OR p_nonce !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
    OR p_seq IS NULL OR p_seq<0 OR p_version IS NULL
    OR p_version !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
    OR p_package_hash IS NULL OR p_package_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID';
  END IF;
  identity_gateway:=service_rpc.sensor_control_require_identity(p_node);
  IF identity_gateway IS DISTINCT FROM p_gateway THEN
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED';
  END IF;
  IF p_manifest IS NULL OR octet_length(p_manifest)<1 OR octet_length(p_manifest)>4096 THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END IF;
  BEGIN body:=p_manifest::jsonb; EXCEPTION WHEN others THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END;
  IF jsonb_typeof(body)<>'object' OR body-ARRAY[
      'schema','node','epoch','nonce','seq','kind','version','package_sha256','signature','manifest_path']<>'{}'::jsonb
     OR body->>'schema' IS DISTINCT FROM 'HH-APP-RELEASE-OFFER-v1'
     OR body->>'node' IS DISTINCT FROM p_node OR body->>'epoch' IS DISTINCT FROM p_epoch::text
     OR body->>'nonce' IS DISTINCT FROM p_nonce OR body->>'seq' IS DISTINCT FROM p_seq::text
     OR body->>'kind' IS DISTINCT FROM 'APP_RELEASE' OR body->>'version' IS DISTINCT FROM p_version
     OR body->>'package_sha256' IS DISTINCT FROM p_package_hash
     OR body->>'manifest_path' IS DISTINCT FROM '/api/iot/control/v1/devices/'||p_node||'/app-releases/'||p_version||'/manifest'
     OR body->>'signature' IS NULL OR body->>'signature' !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END IF;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END IF;
  SELECT * INTO app_state FROM iot.sensor_app_gateway_state WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND OR app_state.desired_deployment_id IS DISTINCT FROM p_deployment
    OR app_state.desired_release_id IS DISTINCT FROM p_release THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID';
  END IF;
  SELECT * INTO deployment_row FROM iot.sensor_app_deployments WHERE deployment_id=p_deployment FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END IF;
  SELECT * INTO release_row FROM iot.sensor_app_releases WHERE release_id=p_release AND version=p_version FOR SHARE;
  IF NOT FOUND OR state_row.control_epoch<>p_epoch OR state_row.current_boot_nonce<>p_nonce
    OR state_row.node_id<>p_node OR deployment_row.gateway_id<>p_gateway
    OR deployment_row.release_id<>p_release OR deployment_row.status NOT IN ('PENDING_RELEASE','OFFERED','RECEIVED','DOWNLOADING','VERIFIED','REBOOT_PENDING','TRIAL_BOOT')
    OR release_row.package_sha256<>p_package_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END IF;
  SELECT * INTO existing FROM iot.sensor_app_offers WHERE deployment_id=p_deployment
    AND control_epoch=p_epoch AND nonce=p_nonce AND release_id=p_release AND package_hash=p_package_hash FOR UPDATE;
  IF FOUND THEN
    IF existing.offer_manifest<>p_manifest THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_CONFLICT'; END IF;
    RETURN jsonb_build_object('deployment_id',existing.deployment_id,'gateway_id',existing.gateway_id,
      'node_id',existing.node_id,'control_epoch',existing.control_epoch,'nonce',existing.nonce,
      'seq',existing.seq,'release_id',existing.release_id,'version',existing.version,
      'package_hash',existing.package_hash,'offer_id',existing.offer_id,
      'offer_manifest',existing.offer_manifest,'signature',existing.signature,
      'manifest_path','/api/iot/control/v1/devices/'||existing.node_id||'/app-releases/'||existing.version||'/manifest');
  END IF;
  IF p_seq<>state_row.next_seq THEN RAISE EXCEPTION 'HUAI_REASON:OFFER_SEQUENCE_CONFLICT'; END IF;
  IF EXISTS (SELECT 1 FROM iot.sensor_app_offers
    WHERE gateway_id=p_gateway AND control_epoch=p_epoch AND seq=p_seq) THEN
    RAISE EXCEPTION 'HUAI_REASON:OFFER_SEQUENCE_CONFLICT';
  END IF;
  INSERT INTO iot.sensor_app_offers(deployment_id,gateway_id,node_id,control_epoch,seq,nonce,release_id,
    version,package_hash,offer_manifest,offer_hash,signature)
  VALUES(p_deployment,p_gateway,p_node,p_epoch,p_seq,p_nonce,p_release,p_version,p_package_hash,
    p_manifest,encode(public.digest(p_manifest,'sha256'),'hex'),body->>'signature') RETURNING * INTO inserted;
  UPDATE iot.sensor_control_state SET next_seq=next_seq+1 WHERE gateway_id=p_gateway;
  UPDATE iot.sensor_app_deployments SET status='OFFERED',updated_at=now()
    WHERE deployment_id=p_deployment AND status='PENDING_RELEASE';
  RETURN jsonb_build_object('deployment_id',inserted.deployment_id,'gateway_id',inserted.gateway_id,
    'node_id',inserted.node_id,'control_epoch',inserted.control_epoch,'nonce',inserted.nonce,
    'seq',inserted.seq,'release_id',inserted.release_id,'version',inserted.version,
    'package_hash',inserted.package_hash,'offer_id',inserted.offer_id,
    'offer_manifest',inserted.offer_manifest,'signature',inserted.signature,
    'manifest_path','/api/iot/control/v1/devices/'||inserted.node_id||'/app-releases/'||inserted.version||'/manifest');
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_store_grant(
  p_offer UUID,p_token_hash TEXT,p_expires TIMESTAMPTZ
) RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
BEGIN
  IF p_offer IS NULL OR p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$'
     OR p_expires IS NULL OR p_expires<=clock_timestamp()
     OR p_expires>clock_timestamp()+interval '15 minutes'
     OR NOT EXISTS(SELECT 1 FROM iot.sensor_app_offers WHERE offer_id=p_offer) THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DOWNLOAD_INVALID'; END IF;
  INSERT INTO iot.sensor_app_download_grants(offer_id,token_hash,expires_at)
    VALUES(p_offer,p_token_hash,p_expires) ON CONFLICT(offer_id,token_hash) DO NOTHING;
  RETURN TRUE;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_mark_offer_published(p_offer UUID)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
BEGIN
  UPDATE iot.sensor_app_offers SET publish_attempts=publish_attempts+1,
    published_at=clock_timestamp(),last_publish_error=NULL WHERE offer_id=p_offer
  ;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN TRUE;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_mark_offer_failed(p_offer UUID,p_reason TEXT)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
BEGIN
  IF p_reason IS NULL OR p_reason !~ '^[A-Z0-9_]{1,64}$' THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_OFFER_INVALID'; END IF;
  UPDATE iot.sensor_app_offers SET publish_attempts=publish_attempts+1,last_publish_error=p_reason WHERE offer_id=p_offer;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN TRUE;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_record_ack(
  p_node TEXT,p_epoch BIGINT,p_offer_seq BIGINT,p_ack_seq BIGINT,p_nonce TEXT,p_boot_id TEXT,
  p_version TEXT,p_package_hash TEXT,p_slot CHAR,p_status TEXT,p_local_health TEXT,
  p_cloud_confirmation BOOLEAN,p_error_code TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE identity_gateway UUID; control iot.sensor_control_state%ROWTYPE; offer iot.sensor_app_offers%ROWTYPE;
DECLARE prior iot.sensor_app_acks%ROWTYPE; deployment iot.sensor_app_deployments%ROWTYPE;
DECLARE offer_id_value UUID; deployment_id_value UUID;
DECLARE state_row iot.sensor_app_gateway_state%ROWTYPE; accepted BOOLEAN:=false; advanced BOOLEAN:=false;
DECLARE reason TEXT:='APP_RELEASE_ACK_REJECTED';
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
    OR p_epoch IS NULL OR p_epoch<0 OR p_offer_seq IS NULL OR p_offer_seq<0 OR p_ack_seq IS NULL OR p_ack_seq<0
    OR p_nonce IS NULL OR p_nonce !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
    OR p_boot_id IS NULL OR p_boot_id !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
    OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
    OR p_package_hash IS NULL OR p_package_hash !~ '^[0-9a-f]{64}$'
    OR p_slot IS NULL OR p_slot NOT IN ('A','B') OR p_status IS NULL OR p_status NOT IN (
      'RECEIVED','DOWNLOADING','VERIFIED','REBOOT_PENDING','TRIAL_BOOT','HEALTHY',
      'DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED')
    OR p_local_health IS NULL OR p_local_health NOT IN ('UNKNOWN','HEALTHY','FAILED')
    OR p_status='HEALTHY' AND p_local_health<>'HEALTHY'
    OR p_error_code IS NOT NULL AND p_error_code !~ '^[A-Za-z0-9_.:-]{1,128}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_ACK_INVALID'; END IF;
  identity_gateway:=service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO control FROM iot.sensor_control_state WHERE gateway_id=identity_gateway FOR UPDATE;
  IF NOT FOUND THEN
    reason:='CONTROL_STATE_NOT_FOUND';
  END IF;
  SELECT * INTO prior FROM iot.sensor_app_acks WHERE gateway_id=identity_gateway AND control_epoch=p_epoch
    AND boot_id=p_boot_id AND ack_seq=p_ack_seq;
  IF FOUND THEN
    IF prior.offer_seq<>p_offer_seq OR prior.nonce<>p_nonce OR prior.version<>p_version
      OR prior.package_hash<>p_package_hash OR prior.destination_slot<>p_slot
      OR prior.status<>p_status OR prior.local_health<>p_local_health
      OR prior.cloud_confirmation IS DISTINCT FROM p_cloud_confirmation
      OR prior.error_code IS DISTINCT FROM p_error_code THEN
      RAISE EXCEPTION 'HUAI_REASON:ACK_ID_CONFLICT'; END IF;
    RETURN jsonb_build_object('accepted',prior.accepted,'advanced',prior.advanced,
      'reason_code',prior.reason_code,'duplicate',true);
  END IF;
  IF control.gateway_id IS NULL THEN
    NULL;
  ELSIF control.control_epoch<>p_epoch OR control.current_boot_nonce<>p_nonce OR control.boot_id<>p_boot_id THEN
    reason:='NONCE_MISMATCH';
  ELSE
    SELECT * INTO offer FROM iot.sensor_app_offers WHERE gateway_id=identity_gateway
      AND control_epoch=p_epoch AND seq=p_offer_seq FOR SHARE;
    IF NOT FOUND THEN reason:='OFFER_NOT_FOUND';
    ELSE
      IF offer.nonce<>p_nonce THEN reason:='NONCE_MISMATCH';
      ELSIF offer.version<>p_version OR offer.package_hash<>p_package_hash THEN reason:='ACK_PAYLOAD_MISMATCH';
      ELSIF p_ack_seq<=control.last_ack_seq THEN reason:='ACK_SEQ_REPLAY';
      ELSE
        accepted:=true; reason:='ACK_ACCEPTED';
        UPDATE iot.sensor_control_state SET last_ack_seq=p_ack_seq WHERE gateway_id=identity_gateway;
        offer_id_value:=offer.offer_id;
        deployment_id_value:=offer.deployment_id;
        SELECT * INTO deployment FROM iot.sensor_app_deployments WHERE deployment_id=offer.deployment_id FOR UPDATE;
        IF NOT FOUND OR deployment.deployment_id IS NULL THEN
          reason:='ACK_TARGET_NOT_CURRENT';
        ELSE
          SELECT * INTO state_row FROM iot.sensor_app_gateway_state WHERE gateway_id=identity_gateway FOR UPDATE;
        END IF;
        IF deployment.deployment_id IS NULL THEN
          NULL;
        ELSIF state_row.gateway_id IS NULL THEN
          reason:='ACK_TARGET_NOT_CURRENT';
        ELSIF state_row.desired_deployment_id<>offer.deployment_id THEN
          reason:='ACK_TARGET_NOT_CURRENT';
        ELSIF deployment.status IN ('HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED')
          AND p_status<>deployment.status THEN
          reason:='ACK_STATUS_CONFLICT';
        ELSE
          UPDATE iot.sensor_app_deployments SET status=p_status,destination_slot=p_slot,
            local_health=p_local_health,cloud_confirmation=p_cloud_confirmation,
            last_error=p_error_code,updated_at=now() WHERE deployment_id=offer.deployment_id;
          UPDATE iot.sensor_app_gateway_state SET status=p_status,local_health=p_local_health,
            cloud_confirmation=p_cloud_confirmation,updated_at=now() WHERE gateway_id=identity_gateway;
          IF p_status='HEALTHY' THEN
            UPDATE iot.sensor_app_gateway_state SET previous_release_id=
                CASE WHEN active_release_id IS DISTINCT FROM offer.release_id THEN active_release_id ELSE previous_release_id END,
              active_release_id=offer.release_id,desired_release_id=offer.release_id,
              status='HEALTHY',updated_at=now() WHERE gateway_id=identity_gateway;
            advanced:=true;
          ELSIF p_status IN ('DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED') THEN
            advanced:=true;
          ELSE
            advanced:=true;
          END IF;
        END IF;
      END IF;
    END IF;
  END IF;
  INSERT INTO iot.sensor_app_acks(offer_id,deployment_id,gateway_id,node_id,control_epoch,offer_seq,ack_seq,
    nonce,boot_id,version,package_hash,destination_slot,status,local_health,cloud_confirmation,error_code,
    accepted,advanced,reason_code)
  VALUES(offer_id_value, deployment_id_value,
    identity_gateway,p_node,p_epoch,p_offer_seq,p_ack_seq,p_nonce,p_boot_id,p_version,p_package_hash,
    p_slot,p_status,p_local_health,p_cloud_confirmation,p_error_code,accepted,advanced,reason);
  RETURN jsonb_build_object('accepted',accepted,'advanced',advanced,'reason_code',reason,'duplicate',false);
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_release_manifest(
  p_node TEXT,p_version TEXT,p_token_hash TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE gateway UUID; result JSONB;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
     OR p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DOWNLOAD_INVALID';
  END IF;
  gateway:=service_rpc.sensor_control_require_identity(p_node);
  SELECT jsonb_build_object('release_id',r.release_id,'version',r.version,'manifest_raw',r.manifest_raw,
    'package_sha256',r.package_sha256,'test_evidence_sha256',r.test_evidence_sha256,
    'registered_at',r.registered_at) INTO result
  FROM iot.sensor_app_download_grants grant_row
  JOIN iot.sensor_app_offers offer ON offer.offer_id=grant_row.offer_id
  JOIN iot.sensor_app_releases r ON r.release_id=offer.release_id
  WHERE offer.gateway_id=gateway AND offer.node_id=p_node AND r.version=p_version
    AND offer.package_hash=r.package_sha256
    AND grant_row.token_hash=p_token_hash AND grant_row.expires_at>clock_timestamp()
    AND grant_row.revoked_at IS NULL
    AND encode(public.digest(r.manifest_raw,'sha256'),'hex')=r.package_sha256;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DOWNLOAD_INVALID'; END IF;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_app_release_file(
  p_node TEXT,p_version TEXT,p_path TEXT,p_token_hash TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE gateway UUID; result JSONB;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
     OR p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DOWNLOAD_INVALID';
  END IF;
  gateway:=service_rpc.sensor_control_require_identity(p_node);
  IF p_path IS NULL OR octet_length(p_path)>160
    OR p_path !~ '^[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*\.py$'
    OR position('..' IN p_path)>0
    OR p_path ~ '(^|/)(main|boot|factory|credentials|device_config|queue|mqtt_queue|telemetry_queue|telemetry-queue)\.py$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DOWNLOAD_INVALID'; END IF;
  SELECT jsonb_build_object('path',f.path,'size',f.size,'sha256',f.sha256,
      'body_b64',replace(replace(encode(f.body,'base64'),E'\n',''),E'\r','')) INTO result
  FROM iot.sensor_app_download_grants grant_row
  JOIN iot.sensor_app_offers offer ON offer.offer_id=grant_row.offer_id
  JOIN iot.sensor_app_releases r ON r.release_id=offer.release_id
  JOIN iot.sensor_app_release_files f ON f.release_id=r.release_id AND f.path=p_path
  WHERE offer.gateway_id=gateway AND offer.node_id=p_node AND r.version=p_version
    AND offer.package_hash=r.package_sha256
    AND grant_row.token_hash=p_token_hash AND grant_row.expires_at>clock_timestamp()
    AND grant_row.revoked_at IS NULL
    AND encode(public.digest(r.manifest_raw,'sha256'),'hex')=r.package_sha256
    AND EXISTS (
      SELECT 1 FROM jsonb_array_elements(r.manifest_raw::jsonb->'files') entry
      WHERE entry->>'path'=f.path AND entry->>'size'=f.size::text AND entry->>'sha256'=f.sha256
    );
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DOWNLOAD_INVALID'; END IF;
  RETURN result;
END
$$;

DO $$
DECLARE name TEXT;
BEGIN
  FOREACH name IN ARRAY ARRAY[
    'sensor_app_pending_release(text)',
    'sensor_app_reserve_offer(uuid,uuid,text,bigint,text,uuid,text,text)',
    'sensor_app_store_offer(uuid,uuid,text,bigint,text,bigint,uuid,text,text,text)',
    'sensor_app_store_grant(uuid,text,timestamptz)',
    'sensor_app_mark_offer_published(uuid)',
    'sensor_app_mark_offer_failed(uuid,text)',
    'sensor_app_record_ack(text,bigint,bigint,bigint,text,text,text,text,bpchar,text,text,bool,text)',
    'sensor_app_release_manifest(text,text,text)',
    'sensor_app_release_file(text,text,text,text)'
  ] LOOP
    EXECUTE format('ALTER FUNCTION service_rpc.%s OWNER TO huahai_config_dispatch_owner',name);
    EXECUTE format('REVOKE ALL ON FUNCTION service_rpc.%s FROM PUBLIC',name);
  END LOOP;
  FOREACH name IN ARRAY ARRAY[
    'sensor_app_release_list()',
    'sensor_app_release_get(text)',
    'sensor_app_deployment_scope(uuid)',
    'sensor_app_deployment_get(uuid)',
    'sensor_app_deployment_create(uuid,text,bigint,text,text,uuid)',
    'sensor_app_deployment_rollback(uuid,bigint,text,text,uuid)'
  ] LOOP
    EXECUTE format('ALTER FUNCTION admin_rpc.%s OWNER TO huahai_admin_data_rpc_owner',name);
    EXECUTE format('REVOKE ALL ON FUNCTION admin_rpc.%s FROM PUBLIC,huahai_admin_login',name);
  END LOOP;
END
$$;

GRANT EXECUTE ON FUNCTION operator_rpc.sensor_app_release_register(TEXT,TEXT,TEXT,TEXT)
  TO huahai_release_operator;
GRANT EXECUTE ON FUNCTION service_rpc.sensor_app_pending_release(TEXT),
  service_rpc.sensor_app_reserve_offer(UUID,UUID,TEXT,BIGINT,TEXT,UUID,TEXT,TEXT),
  service_rpc.sensor_app_store_offer(UUID,UUID,TEXT,BIGINT,TEXT,BIGINT,UUID,TEXT,TEXT,TEXT),
  service_rpc.sensor_app_store_grant(UUID,TEXT,TIMESTAMPTZ),
  service_rpc.sensor_app_mark_offer_published(UUID),
  service_rpc.sensor_app_mark_offer_failed(UUID,TEXT),
  service_rpc.sensor_app_record_ack(TEXT,BIGINT,BIGINT,BIGINT,TEXT,TEXT,TEXT,TEXT,CHAR,TEXT,TEXT,BOOLEAN,TEXT),
  service_rpc.sensor_app_release_manifest(TEXT,TEXT,TEXT),
  service_rpc.sensor_app_release_file(TEXT,TEXT,TEXT,TEXT)
  TO huahai_config_dispatch;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_app_release_list(),
  admin_rpc.sensor_app_release_get(TEXT),admin_rpc.sensor_app_deployment_scope(UUID),
  admin_rpc.sensor_app_deployment_get(UUID),
  admin_rpc.sensor_app_deployment_create(UUID,TEXT,BIGINT,TEXT,TEXT,UUID),
  admin_rpc.sensor_app_deployment_rollback(UUID,BIGINT,TEXT,TEXT,UUID)
  TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_gateway_get(p_gateway UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
BEGIN
 PERFORM iam.require_capability('gateway.read');
 IF NOT iam.capability_allows_gateway(p_gateway) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN (SELECT jsonb_build_object('gateway_id',g.gateway_id,
  'deployment_version',coalesce(s.deployment_version,0),'deployment_id',s.desired_deployment_id,
  'status',coalesce(s.status,'EMPTY'),'active_version',active.version,'previous_version',previous.version,
  'desired_version',desired.version,'local_health',coalesce(s.local_health,'UNKNOWN'),
  'cloud_confirmation',s.cloud_confirmation,'capability_ready',cap.gateway_id IS NOT NULL,
  'hardware',cap.hardware,'vendor_firmware',cap.vendor_firmware,'launcher_version',cap.launcher_version)
  FROM iot.gateways g LEFT JOIN iot.sensor_app_gateway_state s USING(gateway_id)
  LEFT JOIN iot.sensor_app_gateway_capabilities cap USING(gateway_id)
  LEFT JOIN iot.sensor_app_releases active ON active.release_id=s.active_release_id
  LEFT JOIN iot.sensor_app_releases previous ON previous.release_id=s.previous_release_id
  LEFT JOIN iot.sensor_app_releases desired ON desired.release_id=s.desired_release_id
  WHERE g.gateway_id=p_gateway);
END $$;
ALTER FUNCTION admin_rpc.sensor_app_gateway_get(UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_app_gateway_get(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_app_gateway_get(UUID) TO huahai_admin_login;
COMMIT;
