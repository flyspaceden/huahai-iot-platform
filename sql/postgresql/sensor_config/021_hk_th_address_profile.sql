\set ON_ERROR_STOP on

-- Add only the reviewed HK TH station-number register 000A. This profile
-- requires a power cycle and new device capability. Preserve existing IAM,
-- bus locks, uncertainty quarantine and all historical EC/pH/soil results.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

-- The admin data owner must not gain table access to control-session data.
-- This fixed helper exposes only two readiness booleans to that NOLOGIN
-- function owner. Ordinary admin logins cannot execute it directly.
CREATE FUNCTION admin_rpc.sensor_hk_address_readiness(target UUID)
RETURNS JSONB LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
  SELECT jsonb_build_object(
    'supported', EXISTS(
      SELECT 1 FROM iot.sensor_control_state s
        JOIN LATERAL (
          SELECT h.capabilities FROM iot.sensor_control_hello_events h
          WHERE h.gateway_id=s.gateway_id AND h.control_epoch=s.control_epoch
            AND h.boot_nonce=s.current_boot_nonce AND h.boot_id=s.boot_id
          ORDER BY h.received_at DESC,h.hello_id DESC LIMIT 1
        ) h ON true
      WHERE s.gateway_id=target AND h.capabilities->'address_change_hk_th_v1'='true'::jsonb
        AND h.capabilities->>'local_health'='HEALTHY'
    ),
    'online', EXISTS(
      SELECT 1 FROM iot.sensor_control_state s WHERE s.gateway_id=target
        AND s.last_hello_at>clock_timestamp()-interval '90 seconds'
    )
  );
$$;
ALTER FUNCTION admin_rpc.sensor_hk_address_readiness(UUID) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_hk_address_readiness(UUID) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_hk_address_readiness(UUID) TO huahai_admin_data_rpc_owner;

ALTER TABLE iot.sensor_address_changes
  DROP CONSTRAINT sensor_address_changes_profile_id_check;
ALTER TABLE iot.sensor_address_changes
  ADD CONSTRAINT sensor_address_changes_profile_id_check CHECK(profile_id IN
    ('LD758C_ID_0064_V1','LD764C_ID_0064_V1','LD764C_ID_0064_V2','SOIL5_ID_07D0_V1','HK_TH_ID_000A_V1'));

CREATE OR REPLACE FUNCTION admin_rpc.sensor_address_change_create(
  target UUID, request UUID, bus TEXT, profile TEXT, old_addr INTEGER,
  new_addr INTEGER, isolated BOOLEAN, trace UUID
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; gateway iot.gateways%ROWTYPE;
DECLARE state iot.sensor_configuration_state%ROWTYPE;
DECLARE config JSONB; selected_bus JSONB; existing iot.sensor_address_changes%ROWTYPE;
DECLARE expiry TIMESTAMPTZ;
DECLARE hk_readiness JSONB;
BEGIN
  actor:=iam.require_capability('sensor.create');
  IF target IS NULL OR request IS NULL OR trace IS NULL OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF bus IS NULL OR bus !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR profile IS NULL OR profile NOT IN
       ('LD758C_ID_0064_V1','LD764C_ID_0064_V2','SOIL5_ID_07D0_V1','HK_TH_ID_000A_V1')
     OR old_addr IS NULL OR old_addr NOT BETWEEN 1 AND 247
     OR new_addr IS NULL OR new_addr NOT BETWEEN 1 AND 247 OR old_addr=new_addr
     OR isolated IS DISTINCT FROM true THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_REQUEST_INVALID';
  END IF;
  SELECT * INTO gateway FROM iot.gateways WHERE gateway_id=target;
  SELECT * INTO state FROM iot.sensor_configuration_state WHERE gateway_id=target;
  IF gateway.gateway_id IS NULL OR state.gateway_id IS NULL
     OR state.desired_revision < 1 OR state.reported_revision IS DISTINCT FROM state.desired_revision
     OR state.sync_status <> 'APPLIED' THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_DEVICE_NOT_READY';
  END IF;
  SELECT canonical_payload::jsonb INTO config FROM iot.sensor_configuration_versions
    WHERE gateway_id=target AND revision=state.desired_revision
      AND node_id=gateway.node_id AND station_id=gateway.station_id;
  SELECT value INTO selected_bus FROM jsonb_array_elements(config->'buses')
    WHERE value->>'bus_id'=bus;
  IF selected_bus IS NULL OR selected_bus->>'baudrate'<>'9600'
     OR selected_bus->>'data_bits'<>'8' OR selected_bus->>'parity'<>'N'
     OR selected_bus->>'stop_bits'<>'1' THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_BUS_UNSUPPORTED';
  END IF;
  IF EXISTS(SELECT 1 FROM jsonb_array_elements(config->'devices') d
    WHERE d->>'bus_id'=bus AND d->>'modbus_address'=new_addr::text
      AND COALESCE((d->>'enabled')::boolean,true)) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_TARGET_OCCUPIED';
  END IF;
  IF profile='HK_TH_ID_000A_V1' AND EXISTS(
    SELECT 1 FROM jsonb_array_elements(config->'devices') d
    WHERE d->>'bus_id'=bus AND d->>'modbus_address'=old_addr::text
      AND COALESCE((d->>'enabled')::boolean,true)
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_SOURCE_COLLECTION_ACTIVE';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(target::text,51706));
  UPDATE iot.sensor_address_changes SET status='EXPIRED',completed_at=now()
    WHERE gateway_id=target AND status IN ('PENDING','RESERVED') AND expires_at<=clock_timestamp();
  UPDATE iot.sensor_address_changes SET status='UNCERTAIN',error_code='RESULT_TIMEOUT',completed_at=now()
    WHERE gateway_id=target AND status='SENT' AND expires_at<=clock_timestamp();
  SELECT * INTO existing FROM iot.sensor_address_changes WHERE request_id=request;
  IF FOUND THEN
    IF existing.gateway_id<>target OR existing.requested_by<>actor OR existing.bus_id<>bus
       OR existing.profile_id<>profile OR existing.old_address<>old_addr
       OR existing.new_address<>new_addr OR existing.config_revision<>state.desired_revision THEN
      RAISE EXCEPTION 'HUAI_REASON:ADDRESS_REQUEST_CONFLICT';
    END IF;
    RETURN jsonb_build_object('request_id',request,'status',existing.status,
      'expires_at',existing.expires_at);
  END IF;
  IF EXISTS(SELECT 1 FROM iot.sensor_address_changes WHERE gateway_id=target
    AND status IN ('PENDING','RESERVED','SENT')) OR EXISTS(
      SELECT 1 FROM iot.sensor_diagnostic_reads WHERE gateway_id=target
        AND status IN ('PENDING','RESERVED','SENT') AND expires_at>clock_timestamp()
    ) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_GATEWAY_BUSY';
  END IF;
  IF EXISTS(SELECT 1 FROM iot.sensor_address_changes WHERE gateway_id=target
    AND status='UNCERTAIN' AND reconciled_at IS NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_UNCERTAIN_REVIEW_REQUIRED';
  END IF;
  IF profile='HK_TH_ID_000A_V1' THEN
    hk_readiness:=admin_rpc.sensor_hk_address_readiness(target);
    IF hk_readiness->'supported' IS DISTINCT FROM 'true'::jsonb THEN
      RAISE EXCEPTION 'HUAI_REASON:ADDRESS_PROFILE_DEVICE_UPGRADE_REQUIRED';
    END IF;
    IF hk_readiness->'online' IS DISTINCT FROM 'true'::jsonb THEN
      RAISE EXCEPTION 'HUAI_REASON:ADDRESS_DEVICE_OFFLINE';
    END IF;
  END IF;
  expiry:=clock_timestamp()+interval '90 seconds';
  INSERT INTO iot.sensor_address_changes(
    request_id,gateway_id,node_id,requested_by,bus_id,profile_id,old_address,new_address,
    isolation_confirmed,config_revision,expires_at
  ) VALUES(request,target,gateway.node_id,actor,bus,profile,old_addr,new_addr,true,
    state.desired_revision,expiry);
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object(
    'route_key','sensor.address.create',
    'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),
      'organization_id',(SELECT organization_id FROM iot.stations WHERE station_id=gateway.station_id),
      'station_id',gateway.station_id,'reason_code','ADDRESS_CHANGE_REQUESTED')),
    'sensor_address_change',request::text,NULL,jsonb_build_object(
      'gateway_id',target,'bus_id',bus,'profile_id',profile,
      'old_address',old_addr,'new_address',new_addr,'isolation_confirmed',true));
  RETURN jsonb_build_object('request_id',request,'status','PENDING','expires_at',expiry);
END $$;

CREATE OR REPLACE FUNCTION service_rpc.sensor_address_change_claim()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_address_changes%ROWTYPE;
DECLARE state_row iot.sensor_control_state%ROWTYPE;
BEGIN
  UPDATE iot.sensor_address_changes SET status='EXPIRED',completed_at=now()
    WHERE status IN ('PENDING','RESERVED') AND expires_at<=clock_timestamp();
  UPDATE iot.sensor_address_changes SET status='UNCERTAIN',error_code='RESULT_TIMEOUT',completed_at=now()
    WHERE status='SENT' AND expires_at+interval '10 seconds'<=clock_timestamp();
  SELECT d.* INTO job FROM iot.sensor_address_changes d
    JOIN iot.sensor_control_state s ON s.gateway_id=d.gateway_id
    JOIN iot.sensor_configuration_state c ON c.gateway_id=d.gateway_id
    WHERE d.status='PENDING' AND d.expires_at>clock_timestamp()
      AND c.sync_status='APPLIED' AND c.desired_revision=d.config_revision
      AND c.reported_revision=d.config_revision
      AND s.current_boot_nonce IS NOT NULL AND s.last_hello_at>clock_timestamp()-interval '90 seconds'
      AND EXISTS(SELECT 1 FROM iot.sensor_control_hello_events h
        WHERE h.gateway_id=d.gateway_id AND h.control_epoch=s.control_epoch
          AND h.boot_nonce=s.current_boot_nonce AND h.boot_id=s.boot_id
          AND ((d.profile_id='LD764C_ID_0064_V2'
            AND h.capabilities->'address_change_v2'='true'::jsonb)
            OR (d.profile_id='HK_TH_ID_000A_V1'
              AND h.capabilities->'address_change_hk_th_v1'='true'::jsonb
              AND h.capabilities->>'local_health'='HEALTHY'
              AND h.hello_id=(SELECT h2.hello_id FROM iot.sensor_control_hello_events h2
                WHERE h2.gateway_id=s.gateway_id AND h2.control_epoch=s.control_epoch
                  AND h2.boot_nonce=s.current_boot_nonce AND h2.boot_id=s.boot_id
                ORDER BY h2.received_at DESC,h2.hello_id DESC LIMIT 1))
            OR (d.profile_id NOT IN ('LD764C_ID_0064_V2','HK_TH_ID_000A_V1')
              AND h.capabilities->'address_change_v1'='true'::jsonb)))
    ORDER BY d.created_at,d.request_id LIMIT 1 FOR UPDATE OF d SKIP LOCKED;
  IF NOT FOUND THEN RETURN NULL; END IF;
  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(job.node_id);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      UPDATE iot.sensor_address_changes SET status='FAILED',
        error_code='ADDRESS_DEVICE_NOT_ADMITTED',completed_at=now()
        WHERE request_id=job.request_id;
      RETURN NULL;
    END IF;
    RAISE;
  END;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=job.gateway_id FOR UPDATE;
  IF state_row.next_seq>=9223372036854775807 THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_SEQUENCE_EXHAUSTED';
  END IF;
  UPDATE iot.sensor_address_changes SET status='RESERVED',control_epoch=state_row.control_epoch,
    control_nonce=state_row.current_boot_nonce,boot_id=state_row.boot_id,
    control_seq=state_row.next_seq WHERE request_id=job.request_id;
  UPDATE iot.sensor_control_state SET next_seq=next_seq+1,updated_at=now()
    WHERE gateway_id=job.gateway_id;
  RETURN jsonb_build_object('request_id',job.request_id,'node',job.node_id,
    'bus_id',job.bus_id,'profile_id',job.profile_id,'old_address',job.old_address,
    'new_address',job.new_address,'isolation_confirmed',true,
    'epoch',state_row.control_epoch,'nonce',state_row.current_boot_nonce,
    'boot_id',state_row.boot_id,'seq',state_row.next_seq,
    'expires_at_ms',floor(extract(epoch FROM job.expires_at)*1000)::bigint);
END $$;

COMMIT;
