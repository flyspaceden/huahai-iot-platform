\set ON_ERROR_STOP on

-- Candidate only.  This migration records the operator-confirmed application
-- already installed in slot A before the first remote release is enabled.  It
-- never uploads code, creates credentials, publishes MQTT, or changes the
-- browser deployment APIs from 007.
--
-- The write path is an operator-only SECURITY DEFINER RPC.  It re-checks the
-- current DEVICE identity/admission, station/organization source, current V2
-- hello and runtime report, explicit operator profile, and immutable 007
-- release under row locks.  The service RPC is read-only and is intended for
-- a dispatcher to establish a rollback base.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_app_releases') IS NULL
     OR to_regclass('iot.sensor_app_release_files') IS NULL
     OR to_regclass('iot.sensor_app_gateway_capabilities') IS NULL
     OR to_regclass('iot.sensor_app_gateway_state') IS NULL
     OR to_regclass('iot.sensor_app_deployments') IS NULL
     OR to_regclass('iot.sensor_runtime_report_events') IS NULL
     OR to_regclass('iot.sensor_runtime_report_channels') IS NULL
     OR to_regclass('iot.mqtt_identities') IS NULL
     OR to_regclass('iot.mqtt_device_admissions') IS NULL
     OR to_regclass('iot.mqtt_admin_requests') IS NULL
     OR to_regprocedure('service_rpc.sensor_control_require_identity(text)') IS NULL THEN
    RAISE EXCEPTION '011_app_commissioning requires 003 and 007 plus DEVICE identity evidence';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_config_dispatch_owner')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_release_operator')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_data_rpc_owner')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='huahai_admin_login') THEN
    RAISE EXCEPTION '011_app_commissioning requires reviewed RPC roles';
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS iot.sensor_app_gateway_baselines (
  baseline_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL UNIQUE REFERENCES iot.gateways(gateway_id),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  node_id VARCHAR(64) NOT NULL CHECK (node_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  baseline_slot CHAR(1) NOT NULL DEFAULT 'A' CHECK (baseline_slot='A'),
  release_id UUID NOT NULL REFERENCES iot.sensor_app_releases(release_id),
  version VARCHAR(32) NOT NULL CHECK (version ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'),
  package_sha256 CHAR(64) NOT NULL CHECK (package_sha256 ~ '^[0-9a-f]{64}$'),
  hardware VARCHAR(128) NOT NULL CHECK (hardware ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  vendor_firmware VARCHAR(32) NOT NULL CHECK (vendor_firmware ~ '^[0-9]+(\.[0-9]+){0,3}$'),
  config_schema VARCHAR(128) NOT NULL CHECK (config_schema ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  launcher_version VARCHAR(32) NOT NULL CHECK (launcher_version ~ '^[0-9]+(\.[0-9]+){0,3}$'),
  max_devices INTEGER NOT NULL CHECK (max_devices BETWEEN 1 AND 16),
  max_channels INTEGER NOT NULL CHECK (max_channels BETWEEN 1 AND 64),
  runtime_capabilities_sha256 CHAR(64) NOT NULL CHECK (runtime_capabilities_sha256 ~ '^[0-9a-f]{64}$'),
  source_policy VARCHAR(16) NOT NULL DEFAULT 'DEVICE' CHECK (source_policy='DEVICE'),
  credential_version INTEGER NOT NULL CHECK (credential_version>0),
  approval_id UUID NOT NULL REFERENCES iot.mqtt_admin_requests(id),
  confirmation_sha256 CHAR(64) NOT NULL CHECK (confirmation_sha256 ~ '^[0-9a-f]{64}$'),
  commissioned_by VARCHAR(32) NOT NULL DEFAULT 'OPERATOR_CLI'
    CHECK (commissioned_by='OPERATOR_CLI'),
  commissioned_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

ALTER TABLE iot.sensor_app_gateway_baselines ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_app_gateway_baselines FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS sensor_app_baseline_dispatch_owner ON iot.sensor_app_gateway_baselines;
CREATE POLICY sensor_app_baseline_dispatch_owner ON iot.sensor_app_gateway_baselines
  TO huahai_config_dispatch_owner USING(true) WITH CHECK(true);
DROP POLICY IF EXISTS sensor_app_baseline_admin_owner ON iot.sensor_app_gateway_baselines;
CREATE POLICY sensor_app_baseline_admin_owner ON iot.sensor_app_gateway_baselines
  TO huahai_admin_data_rpc_owner
  USING(iam.capability_allows_gateway(gateway_id))
  WITH CHECK(iam.capability_allows_gateway(gateway_id));

GRANT USAGE ON SCHEMA iot,public TO huahai_config_dispatch_owner,huahai_admin_data_rpc_owner;
GRANT USAGE ON SCHEMA iam TO huahai_config_dispatch_owner,huahai_admin_data_rpc_owner;
GRANT USAGE ON SCHEMA operator_rpc TO huahai_config_dispatch_owner;
GRANT SELECT,INSERT ON iot.sensor_app_gateway_baselines TO huahai_config_dispatch_owner;
GRANT INSERT ON iot.sensor_app_gateway_capabilities TO huahai_config_dispatch_owner;
GRANT INSERT ON iot.sensor_app_gateway_state TO huahai_config_dispatch_owner;
GRANT UPDATE (baseline_id) ON iot.sensor_app_gateway_baselines TO huahai_config_dispatch_owner;
GRANT SELECT ON iot.sensor_app_gateway_baselines TO huahai_admin_data_rpc_owner;
GRANT UPDATE (baseline_id) ON iot.sensor_app_gateway_baselines TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION iam.capability_allows_gateway(UUID) TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION public.digest(TEXT,TEXT) TO huahai_config_dispatch_owner;

CREATE OR REPLACE FUNCTION iot.sensor_app_gateway_baseline_immutable()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'sensor application commissioning baseline is immutable';
END
$$;
ALTER FUNCTION iot.sensor_app_gateway_baseline_immutable() OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_app_gateway_baseline_immutable() FROM PUBLIC;
DROP TRIGGER IF EXISTS sensor_app_gateway_baseline_no_update_delete
  ON iot.sensor_app_gateway_baselines;
CREATE TRIGGER sensor_app_gateway_baseline_no_update_delete
  BEFORE UPDATE OR DELETE ON iot.sensor_app_gateway_baselines
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_app_gateway_baseline_immutable();

CREATE OR REPLACE FUNCTION iot.sensor_app_commission_confirmation(
  p_gateway UUID, p_station UUID, p_organization UUID, p_node TEXT,
  p_source_policy TEXT, p_credential_version INTEGER, p_approval UUID,
  p_slot CHAR, p_version TEXT, p_package_sha256 TEXT, p_hardware TEXT,
  p_vendor_firmware TEXT, p_config_schema TEXT, p_launcher_version TEXT,
  p_max_devices INTEGER, p_max_channels INTEGER
) RETURNS TEXT LANGUAGE SQL IMMUTABLE SECURITY DEFINER
SET search_path=pg_catalog AS $$
  SELECT concat_ws(E'\n',
    'HUAI-SENSOR-APP-COMMISSION-v1',
    'gateway='||p_gateway::text,
    'station='||p_station::text,
    'organization='||p_organization::text,
    'node='||p_node,
    'source_policy='||p_source_policy,
    'credential_version='||p_credential_version::text,
    'approval_id='||p_approval::text,
    'baseline_slot='||p_slot::text,
    'version='||p_version,
    'package_sha256='||p_package_sha256,
    'hardware='||p_hardware,
    'vendor_firmware='||p_vendor_firmware,
    'config_schema='||p_config_schema,
    'launcher_version='||p_launcher_version,
    'max_devices='||p_max_devices::text,
    'max_channels='||p_max_channels::text,
    'local_health=HEALTHY',
    'health_evidence=RUNTIME_REPORT'
  )
$$;
ALTER FUNCTION iot.sensor_app_commission_confirmation(UUID,UUID,UUID,TEXT,TEXT,INTEGER,UUID,CHAR,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER)
  OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_app_commission_confirmation(UUID,UUID,UUID,TEXT,TEXT,INTEGER,UUID,CHAR,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.sensor_app_commission_confirmation(UUID,UUID,UUID,TEXT,TEXT,INTEGER,UUID,CHAR,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER)
  TO huahai_config_dispatch_owner;

-- A prior four-argument preview existed in the first candidate.  Remove it so
-- an old caller cannot bypass the explicit operator profile below.
DROP FUNCTION IF EXISTS operator_rpc.sensor_app_gateway_commission_preview(UUID,TEXT,TEXT,TEXT);

-- Read-only preflight returns the exact non-secret fields an operator must
-- confirm.  It deliberately omits manifest/file bytes, credentials, and keys.
CREATE OR REPLACE FUNCTION operator_rpc.sensor_app_gateway_commission_preview(
  p_gateway UUID, p_node TEXT, p_version TEXT, p_package_sha256 TEXT,
  p_hardware TEXT, p_vendor_firmware TEXT, p_config_schema TEXT,
  p_launcher_version TEXT, p_max_devices INTEGER, p_max_channels INTEGER
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,operator_rpc,service_rpc,iot AS $$
DECLARE identity_gateway UUID; gateway_row iot.gateways%ROWTYPE;
DECLARE station_row iot.stations%ROWTYPE; organization_row iot.organizations%ROWTYPE;
DECLARE identity_row iot.mqtt_identities%ROWTYPE;
DECLARE capability_row iot.sensor_app_gateway_capabilities%ROWTYPE;
DECLARE release_row iot.sensor_app_releases%ROWTYPE;
DECLARE control_row iot.sensor_control_state%ROWTYPE; runtime_caps JSONB;
DECLARE admission_id UUID; confirmation TEXT; runtime_caps_hash TEXT;
DECLARE max_devices INTEGER; max_channels INTEGER;
DECLARE health_report_id UUID; health_report_at TIMESTAMPTZ; health_report_seq BIGINT;
DECLARE capability_found BOOLEAN;
BEGIN
  IF p_gateway IS NULL OR p_node IS NULL
     OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$'
     OR p_package_sha256 IS NULL OR p_package_sha256 !~ '^[0-9a-f]{64}$'
     OR p_hardware IS NULL OR p_hardware !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR p_vendor_firmware IS NULL OR p_vendor_firmware !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR p_config_schema IS NULL OR p_config_schema !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR p_launcher_version IS NULL OR p_launcher_version !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR p_max_devices IS NULL OR p_max_devices NOT BETWEEN 1 AND 16
     OR p_max_channels IS NULL OR p_max_channels NOT BETWEEN 1 AND 64 THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_INPUT_INVALID';
  END IF;

  -- This helper locks the current gateway/identity/station/organization and
  -- the matching DEVICE admission before the following exact-field reads.
  identity_gateway:=service_rpc.sensor_control_require_identity(p_node);
  IF identity_gateway IS DISTINCT FROM p_gateway THEN
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED';
  END IF;
  SELECT * INTO gateway_row FROM iot.gateways
    WHERE gateway_id=p_gateway AND node_id=p_node FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED'; END IF;
  SELECT * INTO station_row FROM iot.stations
    WHERE station_id=gateway_row.station_id FOR UPDATE;
  SELECT * INTO organization_row FROM iot.organizations
    WHERE organization_id=station_row.organization_id FOR UPDATE;
  SELECT * INTO identity_row FROM iot.mqtt_identities
    WHERE gateway_id=p_gateway AND node_id=p_node FOR UPDATE;
  IF NOT FOUND OR identity_row.source_policy<>'DEVICE'
     OR identity_row.status<>'ACTIVE' OR identity_row.sync_status<>'SYNCED'
     OR identity_row.expires_at<=clock_timestamp()
     OR identity_row.approval_id IS NULL
     OR gateway_row.auth_status<>'ACTIVE' OR station_row.status<>'ACTIVE'
     OR organization_row.status<>'ACTIVE'
     OR station_row.source_type<>'DEVICE'
     OR station_row.data_truth NOT IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
     OR organization_row.data_truth NOT IN ('FIELD_UNVERIFIED','FIELD_VERIFIED') THEN
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED';
  END IF;
  SELECT a.admission_id INTO admission_id FROM iot.mqtt_device_admissions a
   WHERE a.gateway_id=p_gateway AND a.request_id=identity_row.approval_id
     AND a.station_id=station_row.station_id
     AND a.organization_id=organization_row.organization_id
     AND a.node_id=p_node AND a.credential_version=identity_row.credential_version
     AND a.approved_at<=clock_timestamp() AND a.expires_at>clock_timestamp()
     AND a.revoked_at IS NULL;
  IF admission_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED'; END IF;

  -- Commissioning must bind the operator confirmation to the current V2
  -- hello, not to a claimed capability supplied by the CLI.  The hello is
  -- selected for the currently registered boot nonce/ID and carries the
  -- active application package identity plus the bounded runtime capacity.
  SELECT * INTO control_row FROM iot.sensor_control_state
    WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND OR control_row.node_id<>p_node THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_HELLO_UNAVAILABLE';
  END IF;
  SELECT h.capabilities INTO runtime_caps
    FROM iot.sensor_control_hello_events h
   WHERE h.gateway_id=p_gateway AND h.node_id=p_node
     AND h.control_epoch=control_row.control_epoch
     AND h.boot_nonce=control_row.current_boot_nonce
     AND h.boot_id=control_row.boot_id
     AND h.received_at>=clock_timestamp()-interval '5 minutes'
   ORDER BY h.received_at DESC,h.hello_id DESC LIMIT 1;
  IF runtime_caps IS NULL OR jsonb_typeof(runtime_caps)<>'object'
     OR runtime_caps->>'app_version' IS DISTINCT FROM p_version
     OR runtime_caps->>'app_package_sha256' IS DISTINCT FROM p_package_sha256
     OR runtime_caps->>'local_health' IS DISTINCT FROM 'HEALTHY'
     OR jsonb_typeof(runtime_caps->'max_devices')<>'number'
     OR jsonb_typeof(runtime_caps->'max_channels')<>'number'
     OR runtime_caps->>'max_devices' !~ '^[1-9][0-9]*$'
     OR runtime_caps->>'max_channels' !~ '^[1-9][0-9]*$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_RUNTIME_CAPABILITY_UNAVAILABLE';
  END IF;
  BEGIN
    max_devices:=(runtime_caps->>'max_devices')::integer;
    max_channels:=(runtime_caps->>'max_channels')::integer;
    IF max_devices<1 OR max_devices>16 OR max_channels<1 OR max_channels>64 THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_RUNTIME_CAPABILITY_UNAVAILABLE';
    END IF;
  EXCEPTION WHEN others THEN
    IF SQLERRM LIKE 'HUAI_REASON:%' THEN RAISE; END IF;
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_RUNTIME_CAPABILITY_UNAVAILABLE';
  END;
  -- Device claims are an upper bound only.  Persist the explicitly confirmed
  -- operator limits, which may be lower than the hello claim.
  IF p_max_devices>max_devices OR p_max_channels>max_channels THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_RUNTIME_CAPABILITY_UNAVAILABLE';
  END IF;
  runtime_caps:=jsonb_build_object(
    'app_package_sha256',p_package_sha256,'app_version',p_version,
    'max_channels',p_max_channels,'max_devices',p_max_devices);
  runtime_caps_hash:=encode(public.digest(runtime_caps::text,'sha256'),'hex');

  -- A fresh report is separate runtime evidence, never an APP_RELEASE ACK.
  -- Channel probe failures are not application health: local_health is taken
  -- only from the explicit promoted-slot hello capability above.  Empty
  -- channel batches are allowed for a newly commissioned box.
  SELECT e.report_id,e.received_at,e.report_seq
    INTO health_report_id,health_report_at,health_report_seq
    FROM iot.sensor_runtime_report_events e
   WHERE e.gateway_id=p_gateway AND e.node_id=p_node
     AND e.control_epoch=control_row.control_epoch
     AND e.nonce=control_row.current_boot_nonce
     AND e.boot_id=control_row.boot_id
     AND e.app_version=p_version
     AND e.clock_valid
     AND e.received_at>=clock_timestamp()-interval '5 minutes'
     AND e.channel_count=(
       SELECT count(*)::smallint FROM iot.sensor_runtime_report_channels c0
        WHERE c0.report_id=e.report_id
     )
   ORDER BY e.received_at DESC,e.report_id DESC
   LIMIT 1;
  IF health_report_id IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_HEALTH_UNAVAILABLE';
  END IF;

  SELECT * INTO capability_row FROM iot.sensor_app_gateway_capabilities
    WHERE gateway_id=p_gateway FOR UPDATE;
  capability_found:=FOUND;
  SELECT * INTO release_row FROM iot.sensor_app_releases
    WHERE version=p_version FOR UPDATE;
  IF NOT FOUND OR release_row.package_sha256<>p_package_sha256 THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_REGISTERED';
  END IF;
  -- Existing capability rows are immutable evidence for this profile.  A
  -- first commissioning may establish the row, but only from these explicit
  -- operator fields; no row means no preflight failure by itself.
  IF capability_found AND (
       capability_row.hardware<>p_hardware
       OR capability_row.vendor_firmware<>p_vendor_firmware
       OR capability_row.config_schema<>p_config_schema
       OR capability_row.launcher_version<>p_launcher_version) THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_PROFILE_MISMATCH';
  END IF;
  IF p_hardware<>release_row.target_hardware
     OR p_config_schema<>release_row.config_schema_min
     OR release_row.config_schema_min<>release_row.config_schema_max
     OR release_row.vendor_firmware_min !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR release_row.vendor_firmware_max !~ '^[0-9]+(\.[0-9]+){0,3}$'
     OR release_row.min_launcher_version !~ '^[0-9]+(\.[0-9]+){0,3}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE';
  END IF;
  BEGIN
    IF iot.sensor_app_version_key(p_vendor_firmware)<iot.sensor_app_version_key(release_row.vendor_firmware_min)
       OR iot.sensor_app_version_key(p_vendor_firmware)>iot.sensor_app_version_key(release_row.vendor_firmware_max)
       OR iot.sensor_app_version_key(p_launcher_version)<iot.sensor_app_version_key(release_row.min_launcher_version) THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE';
    END IF;
  EXCEPTION WHEN others THEN
    IF SQLERRM LIKE 'HUAI_REASON:%' THEN RAISE; END IF;
    RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE';
  END;
  confirmation:=iot.sensor_app_commission_confirmation(
    p_gateway,station_row.station_id,organization_row.organization_id,p_node,
    identity_row.source_policy,identity_row.credential_version,identity_row.approval_id,
    'A',release_row.version,release_row.package_sha256,p_hardware,
    p_vendor_firmware,p_config_schema,p_launcher_version,
    p_max_devices,p_max_channels);
  RETURN jsonb_build_object(
    'gateway_id',p_gateway,'station_id',station_row.station_id,
    'organization_id',organization_row.organization_id,'node_id',p_node,
    'source_policy',identity_row.source_policy,'credential_version',identity_row.credential_version,
    'approval_id',identity_row.approval_id,'baseline_slot','A',
    'release_id',release_row.release_id,'version',release_row.version,
    'package_sha256',release_row.package_sha256,'hardware',p_hardware,
    'vendor_firmware',p_vendor_firmware,
    'config_schema',p_config_schema,
    'launcher_version',p_launcher_version,
    'max_devices',p_max_devices,'max_channels',p_max_channels,
    'runtime_capabilities_sha256',runtime_caps_hash,
    'local_health','HEALTHY','health_evidence','RUNTIME_REPORT',
    'health_report_id',health_report_id,'health_report_seq',health_report_seq,
    'health_report_received_at',health_report_at,
    'confirmation',confirmation,
    'confirmation_sha256',encode(public.digest(confirmation,'sha256'),'hex'),
    'status','READY'
  );
END
$$;

CREATE OR REPLACE FUNCTION operator_rpc.sensor_app_gateway_commission_baseline(
  p_gateway UUID, p_node TEXT, p_version TEXT, p_package_sha256 TEXT,
  p_hardware TEXT, p_vendor_firmware TEXT, p_config_schema TEXT,
  p_launcher_version TEXT, p_max_devices INTEGER, p_max_channels INTEGER,
  p_confirmation TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,operator_rpc,service_rpc,iot AS $$
DECLARE preview JSONB; existing iot.sensor_app_gateway_baselines%ROWTYPE;
DECLARE state_row iot.sensor_app_gateway_state%ROWTYPE; baseline UUID;
DECLARE confirmation_hash TEXT;
DECLARE capability_row iot.sensor_app_gateway_capabilities%ROWTYPE;
DECLARE state_found BOOLEAN;
BEGIN
  IF p_confirmation IS NULL OR octet_length(p_confirmation)<1
     OR octet_length(p_confirmation)>2048 THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_CONFIRMATION_INVALID';
  END IF;
  preview:=operator_rpc.sensor_app_gateway_commission_preview(
    p_gateway,p_node,p_version,p_package_sha256,p_hardware,p_vendor_firmware,
    p_config_schema,p_launcher_version,p_max_devices,p_max_channels);
  IF p_hardware IS DISTINCT FROM preview->>'hardware'
     OR p_vendor_firmware IS DISTINCT FROM preview->>'vendor_firmware'
     OR p_config_schema IS DISTINCT FROM preview->>'config_schema'
     OR p_launcher_version IS DISTINCT FROM preview->>'launcher_version'
     OR p_max_devices IS DISTINCT FROM (preview->>'max_devices')::integer
     OR p_max_channels IS DISTINCT FROM (preview->>'max_channels')::integer
     OR p_confirmation IS DISTINCT FROM preview->>'confirmation' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_CONFIRMATION_MISMATCH';
  END IF;
  confirmation_hash:=encode(public.digest(p_confirmation,'sha256'),'hex');

  SELECT * INTO existing FROM iot.sensor_app_gateway_baselines
    WHERE gateway_id=p_gateway FOR UPDATE;
  IF FOUND THEN
    IF existing.station_id<>(preview->>'station_id')::uuid
       OR existing.organization_id<>(preview->>'organization_id')::uuid
       OR existing.node_id<>preview->>'node_id'
       OR existing.release_id<>(preview->>'release_id')::uuid
       OR existing.version<>preview->>'version'
       OR existing.package_sha256<>preview->>'package_sha256'
       OR existing.hardware<>preview->>'hardware'
       OR existing.vendor_firmware<>preview->>'vendor_firmware'
       OR existing.config_schema<>preview->>'config_schema'
       OR existing.launcher_version<>preview->>'launcher_version'
       OR existing.max_devices<>(preview->>'max_devices')::integer
       OR existing.max_channels<>(preview->>'max_channels')::integer
       OR existing.runtime_capabilities_sha256<>preview->>'runtime_capabilities_sha256'
       OR existing.credential_version<>(preview->>'credential_version')::integer
       OR existing.approval_id<>(preview->>'approval_id')::uuid
       OR existing.confirmation_sha256<>confirmation_hash THEN
      RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_BASELINE_CONFLICT';
    END IF;
    RETURN preview || jsonb_build_object(
      'baseline_id',existing.baseline_id,'status','COMMISSIONED','replayed',true);
  END IF;

  IF EXISTS (SELECT 1 FROM iot.sensor_app_deployments WHERE gateway_id=p_gateway) THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_DEPLOYMENT_EXISTS';
  END IF;
  SELECT * INTO state_row FROM iot.sensor_app_gateway_state
    WHERE gateway_id=p_gateway FOR UPDATE;
  state_found:=FOUND;
  IF state_found AND (
       state_row.status<>'EMPTY'
       OR state_row.active_release_id IS NOT NULL
       OR state_row.previous_release_id IS NOT NULL
       OR state_row.desired_deployment_id IS NOT NULL
       OR state_row.desired_release_id IS NOT NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_GATEWAY_STATE_CONFLICT';
  END IF;
  IF state_found AND state_row.deployment_version<>0 THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_GATEWAY_STATE_CONFLICT';
  END IF;
  IF NOT state_found THEN
    INSERT INTO iot.sensor_app_gateway_state(gateway_id)
      VALUES(p_gateway)
      ON CONFLICT (gateway_id) DO NOTHING;
    SELECT * INTO state_row FROM iot.sensor_app_gateway_state
      WHERE gateway_id=p_gateway FOR UPDATE;
  END IF;
  -- The capability registry is established by the same explicit operator
  -- action when this is the first commissioning.  A pre-existing row must be
  -- identical; it is never silently overwritten.
  INSERT INTO iot.sensor_app_gateway_capabilities(
    gateway_id,hardware,vendor_firmware,config_schema,launcher_version)
  VALUES(
    p_gateway,preview->>'hardware',preview->>'vendor_firmware',
    preview->>'config_schema',preview->>'launcher_version')
  ON CONFLICT (gateway_id) DO NOTHING;
  SELECT * INTO capability_row FROM iot.sensor_app_gateway_capabilities
    WHERE gateway_id=p_gateway FOR UPDATE;
  IF NOT FOUND OR capability_row.hardware<>preview->>'hardware'
     OR capability_row.vendor_firmware<>preview->>'vendor_firmware'
     OR capability_row.config_schema<>preview->>'config_schema'
     OR capability_row.launcher_version<>preview->>'launcher_version' THEN
    RAISE EXCEPTION 'HUAI_REASON:APP_COMMISSION_PROFILE_MISMATCH';
  END IF;
  INSERT INTO iot.sensor_app_gateway_baselines(
    gateway_id,station_id,organization_id,node_id,baseline_slot,release_id,version,
    package_sha256,hardware,vendor_firmware,config_schema,launcher_version,source_policy,
    max_devices,max_channels,runtime_capabilities_sha256,credential_version,approval_id,
    confirmation_sha256)
  VALUES(
    p_gateway,(preview->>'station_id')::uuid,(preview->>'organization_id')::uuid,
    preview->>'node_id','A',(preview->>'release_id')::uuid,preview->>'version',
    preview->>'package_sha256',preview->>'hardware',preview->>'vendor_firmware',
    preview->>'config_schema',preview->>'launcher_version',
    'DEVICE',(preview->>'max_devices')::integer,(preview->>'max_channels')::integer,
    preview->>'runtime_capabilities_sha256',
    (preview->>'credential_version')::integer,(preview->>'approval_id')::uuid,confirmation_hash)
  RETURNING baseline_id INTO baseline;
  -- Slot A is an operator-confirmed known-good starting point.  This is not a
  -- device ACK and does not set cloud_confirmation; the first remote B
  -- deployment will therefore retain A as previous_release_id for rollback.
  UPDATE iot.sensor_app_gateway_state SET active_release_id=(preview->>'release_id')::uuid,
    previous_release_id=NULL,desired_deployment_id=NULL,desired_release_id=NULL,
    status='HEALTHY',local_health='HEALTHY',cloud_confirmation=NULL,updated_at=now()
    WHERE gateway_id=p_gateway;
  RETURN preview || jsonb_build_object(
    'baseline_id',baseline,'status','COMMISSIONED','replayed',false);
END
$$;

-- Dispatcher read seam: current identity/admission is locked by the shared
-- helper, so an inactive/revoked or source-changed gateway cannot authorize a
-- stale baseline.  A missing baseline returns NULL for explicit commissioning.
CREATE OR REPLACE FUNCTION service_rpc.sensor_app_gateway_baseline(p_node TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE gateway UUID; result JSONB;
BEGIN
  gateway:=service_rpc.sensor_control_require_identity(p_node);
  SELECT jsonb_build_object(
    'baseline_id',b.baseline_id,'gateway_id',b.gateway_id,'station_id',b.station_id,
    'organization_id',b.organization_id,'node_id',b.node_id,'baseline_slot',b.baseline_slot,
    'release_id',b.release_id,'version',b.version,'package_sha256',b.package_sha256,
    'hardware',b.hardware,'vendor_firmware',b.vendor_firmware,
    'config_schema',b.config_schema,'launcher_version',b.launcher_version,
    'source_policy',b.source_policy,'credential_version',b.credential_version,
    'approval_id',b.approval_id,'max_devices',b.max_devices,'max_channels',b.max_channels,
    'runtime_capabilities_sha256',b.runtime_capabilities_sha256,
    'confirmation_sha256',b.confirmation_sha256,
    'commissioned_at',b.commissioned_at,
    'active_release_id',state.active_release_id,
    'state_status',state.status,'local_health',state.local_health,
    'cloud_confirmation',state.cloud_confirmation)
    INTO result
  FROM iot.sensor_app_gateway_baselines b
  JOIN iot.gateways g ON g.gateway_id=b.gateway_id AND g.node_id=p_node
  JOIN iot.stations s ON s.station_id=g.station_id AND s.organization_id=b.organization_id
  JOIN iot.organizations o ON o.organization_id=s.organization_id
  JOIN iot.mqtt_identities i ON i.gateway_id=g.gateway_id AND i.node_id=p_node
    AND i.source_policy='DEVICE' AND i.status='ACTIVE' AND i.sync_status='SYNCED'
    AND i.expires_at>clock_timestamp()
  JOIN iot.mqtt_device_admissions a ON a.gateway_id=i.gateway_id AND a.request_id=i.approval_id
    AND a.station_id=s.station_id AND a.organization_id=o.organization_id
    AND a.node_id=p_node AND a.credential_version=i.credential_version
    AND a.approved_at<=clock_timestamp() AND a.expires_at>clock_timestamp()
    AND a.revoked_at IS NULL
  JOIN iot.sensor_app_releases r ON r.release_id=b.release_id
    AND r.version=b.version AND r.package_sha256=b.package_sha256
  LEFT JOIN iot.sensor_app_gateway_state state ON state.gateway_id=b.gateway_id
  WHERE b.gateway_id=gateway AND g.auth_status='ACTIVE' AND s.status='ACTIVE'
    AND o.status='ACTIVE' AND s.source_type='DEVICE'
    AND s.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
    AND o.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED');
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_gateway_baseline_get(p_gateway UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE result JSONB;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  IF p_gateway IS NULL OR NOT iam.capability_allows_gateway(p_gateway) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT jsonb_build_object(
    'baseline_id',b.baseline_id,'gateway_id',b.gateway_id,'station_id',b.station_id,
    'organization_id',b.organization_id,'node_id',b.node_id,'baseline_slot',b.baseline_slot,
    'release_id',b.release_id,'version',b.version,'package_sha256',b.package_sha256,
    'hardware',b.hardware,'vendor_firmware',b.vendor_firmware,
    'config_schema',b.config_schema,'launcher_version',b.launcher_version,
    'source_policy',b.source_policy,'credential_version',b.credential_version,
    'approval_id',b.approval_id,'max_devices',b.max_devices,'max_channels',b.max_channels,
    'runtime_capabilities_sha256',b.runtime_capabilities_sha256,
    'confirmation_sha256',b.confirmation_sha256,
    'commissioned_at',b.commissioned_at)
    INTO result FROM iot.sensor_app_gateway_baselines b WHERE b.gateway_id=p_gateway;
  RETURN result;
END
$$;

ALTER FUNCTION operator_rpc.sensor_app_gateway_commission_preview(UUID,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION operator_rpc.sensor_app_gateway_commission_baseline(UUID,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER,TEXT)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_app_gateway_baseline(TEXT)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION admin_rpc.sensor_app_gateway_baseline_get(UUID)
  OWNER TO huahai_admin_data_rpc_owner;

REVOKE ALL ON FUNCTION operator_rpc.sensor_app_gateway_commission_preview(UUID,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER) FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON FUNCTION operator_rpc.sensor_app_gateway_commission_baseline(UUID,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER,TEXT) FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON FUNCTION service_rpc.sensor_app_gateway_baseline(TEXT) FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON FUNCTION admin_rpc.sensor_app_gateway_baseline_get(UUID) FROM PUBLIC;
GRANT USAGE ON SCHEMA operator_rpc TO huahai_release_operator;
GRANT USAGE ON SCHEMA service_rpc TO huahai_config_dispatch;
GRANT USAGE ON SCHEMA admin_rpc TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION operator_rpc.sensor_app_gateway_commission_preview(UUID,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER),
  operator_rpc.sensor_app_gateway_commission_baseline(UUID,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER,TEXT)
  TO huahai_release_operator;
GRANT EXECUTE ON FUNCTION service_rpc.sensor_app_gateway_baseline(TEXT)
  TO huahai_config_dispatch;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_app_gateway_baseline_get(UUID)
  TO huahai_admin_login;

COMMIT;
