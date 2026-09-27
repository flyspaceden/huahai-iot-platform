\set ON_ERROR_STOP on

-- Address-only, single-probe maintenance. A SENT command is never retried.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$ BEGIN
  IF to_regclass('iot.sensor_diagnostic_reads') IS NULL THEN
    RAISE EXCEPTION '017_address_maintenance requires diagnostic migration';
  END IF;
END $$;

CREATE TABLE iot.sensor_address_changes (
  request_id UUID PRIMARY KEY,
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id TEXT NOT NULL,
  requested_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  bus_id TEXT NOT NULL,
  profile_id TEXT NOT NULL CHECK(profile_id IN
    ('LD758C_ID_0064_V1','LD764C_ID_0064_V1','SOIL5_ID_07D0_V1')),
  old_address INTEGER NOT NULL CHECK(old_address BETWEEN 1 AND 247),
  new_address INTEGER NOT NULL CHECK(new_address BETWEEN 1 AND 247),
  isolation_confirmed BOOLEAN NOT NULL CHECK(isolation_confirmed),
  config_revision BIGINT NOT NULL CHECK(config_revision > 0),
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN
    ('PENDING','RESERVED','SENT','APPLIED','FAILED','UNCERTAIN','EXPIRED')),
  control_epoch BIGINT, control_nonce TEXT, boot_id TEXT, control_seq BIGINT,
  payload_hash CHAR(64) CHECK(payload_hash IS NULL OR payload_hash ~ '^[0-9a-f]{64}$'),
  before_hex TEXT, write_echo_hex TEXT, after_hex TEXT, probe_hex TEXT,
  write_attempted BOOLEAN,
  error_code TEXT CHECK(error_code IS NULL OR error_code ~ '^[A-Z0-9_]{1,64}$'),
  observed_at_ms BIGINT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  expires_at TIMESTAMPTZ NOT NULL,
  completed_at TIMESTAMPTZ,
  reconciled_at TIMESTAMPTZ,
  reconciled_by UUID REFERENCES iam.admin_users(user_id),
  reconciled_address INTEGER CHECK(reconciled_address IS NULL OR reconciled_address BETWEEN 1 AND 247),
  old_probe_id UUID REFERENCES iot.sensor_diagnostic_reads(request_id),
  new_probe_id UUID REFERENCES iot.sensor_diagnostic_reads(request_id),
  CHECK(old_address <> new_address),
  CHECK((reconciled_at IS NULL AND reconciled_by IS NULL AND reconciled_address IS NULL
    AND old_probe_id IS NULL AND new_probe_id IS NULL) OR
    (reconciled_at IS NOT NULL AND reconciled_by IS NOT NULL AND reconciled_address IS NOT NULL
    AND old_probe_id IS NOT NULL AND new_probe_id IS NOT NULL)),
  CHECK(expires_at > created_at AND expires_at <= created_at + interval '2 minutes')
);
CREATE UNIQUE INDEX sensor_address_one_active_per_gateway
  ON iot.sensor_address_changes(gateway_id)
  WHERE status IN ('PENDING','RESERVED','SENT');
CREATE INDEX sensor_address_pending_idx ON iot.sensor_address_changes(created_at,request_id)
  WHERE status='PENDING';

CREATE FUNCTION iot.sensor_diagnostic_block_during_address()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS(SELECT 1 FROM iot.sensor_address_changes
    WHERE gateway_id=NEW.gateway_id AND status IN ('PENDING','RESERVED','SENT')
      AND expires_at>clock_timestamp()) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_GATEWAY_BUSY';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER sensor_diagnostic_address_gate
  BEFORE INSERT ON iot.sensor_diagnostic_reads
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_diagnostic_block_during_address();
REVOKE ALL ON FUNCTION iot.sensor_diagnostic_block_during_address()
  FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;

ALTER TABLE iot.sensor_address_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_address_changes FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.sensor_address_changes FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;
CREATE POLICY sensor_address_admin ON iot.sensor_address_changes TO huahai_admin_data_rpc_owner
  USING(iam.capability_allows_gateway(gateway_id))
  WITH CHECK(iam.capability_allows_gateway(gateway_id));
CREATE POLICY sensor_address_service ON iot.sensor_address_changes TO huahai_config_dispatch_owner
  USING(true) WITH CHECK(true);
GRANT SELECT,INSERT,UPDATE(status,error_code,completed_at,reconciled_at,reconciled_by,
  reconciled_address,old_probe_id,new_probe_id)
  ON iot.sensor_address_changes TO huahai_admin_data_rpc_owner;
GRANT SELECT,UPDATE(status,control_epoch,control_nonce,boot_id,control_seq,payload_hash,
  before_hex,write_echo_hex,after_hex,probe_hex,write_attempted,error_code,observed_at_ms,completed_at)
  ON iot.sensor_address_changes TO huahai_config_dispatch_owner;
GRANT SELECT ON iot.sensor_configuration_state,iot.sensor_configuration_versions
  TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.sensor_configuration_state,iot.sensor_control_state,
  iot.sensor_control_hello_events TO huahai_config_dispatch_owner;

CREATE FUNCTION admin_rpc.sensor_address_change_create(
  target UUID, request UUID, bus TEXT, profile TEXT, old_addr INTEGER,
  new_addr INTEGER, isolated BOOLEAN, trace UUID
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; gateway iot.gateways%ROWTYPE;
DECLARE state iot.sensor_configuration_state%ROWTYPE;
DECLARE config JSONB; selected_bus JSONB; existing iot.sensor_address_changes%ROWTYPE;
DECLARE expiry TIMESTAMPTZ;
BEGIN
  actor:=iam.require_capability('sensor.create');
  IF target IS NULL OR request IS NULL OR trace IS NULL OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF bus IS NULL OR bus !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR profile IS NULL OR profile NOT IN
       ('LD758C_ID_0064_V1','LD764C_ID_0064_V1','SOIL5_ID_07D0_V1')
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

CREATE FUNCTION admin_rpc.sensor_address_change_get(target UUID, request UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE job iot.sensor_address_changes%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  IF target IS NULL OR request IS NULL OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT * INTO job FROM iot.sensor_address_changes WHERE gateway_id=target AND request_id=request;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN jsonb_build_object('request_id',job.request_id,'status',
    CASE WHEN job.status='SENT' AND job.expires_at<=clock_timestamp() THEN 'UNCERTAIN'
      WHEN job.status IN ('PENDING','RESERVED') AND job.expires_at<=clock_timestamp() THEN 'EXPIRED'
      ELSE job.status END,
    'bus_id',job.bus_id,'profile_id',job.profile_id,'old_address',job.old_address,
    'new_address',job.new_address,'before_hex',job.before_hex,'write_echo_hex',job.write_echo_hex,
    'after_hex',job.after_hex,'probe_hex',job.probe_hex,'write_attempted',job.write_attempted,
    'error_code',job.error_code,'observed_at_ms',job.observed_at_ms,
    'created_at',job.created_at,'expires_at',job.expires_at,'completed_at',job.completed_at,
    'reconciled_at',job.reconciled_at,'reconciled_address',job.reconciled_address,
    'old_probe_id',job.old_probe_id,'new_probe_id',job.new_probe_id);
END $$;

CREATE FUNCTION admin_rpc.sensor_address_change_reconcile(
  target UUID, request UUID, old_probe UUID, new_probe UUID, isolated BOOLEAN, trace UUID
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; job iot.sensor_address_changes%ROWTYPE;
DECLARE old_read iot.sensor_diagnostic_reads%ROWTYPE;
DECLARE new_read iot.sensor_diagnostic_reads%ROWTYPE;
DECLARE actual INTEGER;
BEGIN
  actor:=iam.require_capability('sensor.create');
  IF target IS NULL OR request IS NULL OR old_probe IS NULL OR new_probe IS NULL
     OR old_probe=new_probe OR trace IS NULL OR isolated IS DISTINCT FROM true
     OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RECONCILE_INVALID';
  END IF;
  SELECT * INTO job FROM iot.sensor_address_changes
    WHERE gateway_id=target AND request_id=request FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF job.status='SENT' AND job.expires_at<=clock_timestamp() THEN
    UPDATE iot.sensor_address_changes SET status='UNCERTAIN',error_code='RESULT_TIMEOUT',
      completed_at=now() WHERE request_id=request;
    job.status:='UNCERTAIN';
  END IF;
  IF job.status<>'UNCERTAIN' OR job.expires_at>=clock_timestamp()
     OR job.reconciled_at IS NOT NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RECONCILE_NOT_READY';
  END IF;
  SELECT * INTO old_read FROM iot.sensor_diagnostic_reads WHERE request_id=old_probe;
  SELECT * INTO new_read FROM iot.sensor_diagnostic_reads WHERE request_id=new_probe;
  IF old_read.request_id IS NULL OR new_read.request_id IS NULL
     OR old_read.gateway_id<>target OR new_read.gateway_id<>target
     OR old_read.requested_by<>actor OR new_read.requested_by<>actor
     OR old_read.bus_id<>job.bus_id OR new_read.bus_id<>job.bus_id
     OR old_read.address<>job.old_address OR new_read.address<>job.new_address
     OR old_read.created_at<=job.expires_at OR new_read.created_at<=job.expires_at
     OR old_read.function_code<>3 OR new_read.function_code<>3
     OR old_read.start_register<>0 OR new_read.start_register<>0
     OR old_read.register_count<>1 OR new_read.register_count<>1
     OR NOT ((old_read.status='OK' AND old_read.raw_frame_hex IS NOT NULL
       AND new_read.status='FAILED' AND new_read.error_code='SENSOR_RESPONSE_TIMEOUT') OR
       (new_read.status='OK' AND new_read.raw_frame_hex IS NOT NULL
       AND old_read.status='FAILED' AND old_read.error_code='SENSOR_RESPONSE_TIMEOUT')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RECONCILE_PROOF_INVALID';
  END IF;
  actual:=CASE WHEN old_read.status='OK' THEN job.old_address ELSE job.new_address END;
  UPDATE iot.sensor_address_changes SET reconciled_at=now(),reconciled_by=actor,
    reconciled_address=actual,old_probe_id=old_probe,new_probe_id=new_probe
    WHERE request_id=request;
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object(
    'route_key','sensor.address.reconcile',
    'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),
      'organization_id',(SELECT s.organization_id FROM iot.gateways g
        JOIN iot.stations s ON s.station_id=g.station_id WHERE g.gateway_id=target),
      'station_id',(SELECT station_id FROM iot.gateways WHERE gateway_id=target),
      'reason_code','ADDRESS_UNCERTAIN_RECONCILED')),
    'sensor_address_change',request::text,NULL,jsonb_build_object(
      'old_probe_id',old_probe,'new_probe_id',new_probe,
      'reconciled_address',actual,'isolation_confirmed',true));
  RETURN jsonb_build_object('request_id',request,'status','UNCERTAIN',
    'reconciled_address',actual,'reconciled_at',now());
END $$;

CREATE FUNCTION admin_rpc.sensor_address_change_latest(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE latest UUID;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  IF target IS NULL OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT request_id INTO latest FROM iot.sensor_address_changes
    WHERE gateway_id=target ORDER BY created_at DESC,request_id DESC LIMIT 1;
  IF latest IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.sensor_address_change_get(target,latest);
END $$;

CREATE FUNCTION service_rpc.sensor_address_change_claim()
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
          AND h.capabilities->'address_change_v1'='true'::jsonb)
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

CREATE FUNCTION service_rpc.sensor_address_change_mark(
  request UUID, expected_seq BIGINT, digest_value TEXT, new_status TEXT, failure TEXT
) RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_address_changes%ROWTYPE;
BEGIN
  SELECT * INTO job FROM iot.sensor_address_changes WHERE request_id=request FOR UPDATE;
  IF NOT FOUND OR job.status NOT IN ('RESERVED','SENT') OR job.control_seq IS DISTINCT FROM expected_seq
     OR new_status NOT IN ('SENT','UNCERTAIN')
     OR (new_status='SENT' AND (job.status<>'RESERVED' OR digest_value !~ '^[0-9a-f]{64}$'
       OR failure IS NOT NULL))
     OR (new_status='UNCERTAIN' AND (failure IS NULL OR failure !~ '^[A-Z0-9_]{1,64}$')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_MARK_INVALID';
  END IF;
  UPDATE iot.sensor_address_changes SET status=new_status,payload_hash=digest_value,
    error_code=failure,completed_at=CASE WHEN new_status='UNCERTAIN' THEN now() ELSE NULL END
    WHERE request_id=request;
  RETURN true;
END $$;

CREATE FUNCTION service_rpc.sensor_address_change_for_result(request UUID,p_node TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_address_changes%ROWTYPE;
BEGIN
  PERFORM service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO job FROM iot.sensor_address_changes
    WHERE request_id=request AND node_id=p_node AND status='SENT';
  IF NOT FOUND THEN RETURN NULL; END IF;
  RETURN jsonb_build_object('request_id',job.request_id,'node',job.node_id,
    'bus_id',job.bus_id,'profile_id',job.profile_id,'old_address',job.old_address,
    'new_address',job.new_address,'epoch',job.control_epoch,'nonce',job.control_nonce,
    'boot_id',job.boot_id,'seq',job.control_seq,'payload_hash',job.payload_hash,
    'expires_at_ms',floor(extract(epoch FROM job.expires_at)*1000)::bigint);
END $$;

CREATE FUNCTION service_rpc.sensor_address_change_record(
  request UUID,p_node TEXT,p_epoch BIGINT,p_nonce TEXT,p_boot TEXT,p_seq BIGINT,
  digest_value TEXT,result_status TEXT,before_frame TEXT,echo_frame TEXT,after_frame TEXT,
  probe_frame TEXT,attempted BOOLEAN,failure TEXT,observed_ms BIGINT
) RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_address_changes%ROWTYPE;
DECLARE state_row iot.sensor_control_state%ROWTYPE;
BEGIN
  PERFORM service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO job FROM iot.sensor_address_changes WHERE request_id=request FOR UPDATE;
  IF job.request_id IS NULL OR job.status<>'SENT' OR job.node_id<>p_node
     OR job.control_epoch IS DISTINCT FROM p_epoch OR job.control_nonce IS DISTINCT FROM p_nonce
     OR job.boot_id IS DISTINCT FROM p_boot OR job.control_seq IS DISTINCT FROM p_seq
     OR job.payload_hash IS DISTINCT FROM digest_value
     OR job.expires_at+interval '10 seconds'<=clock_timestamp()
     OR observed_ms IS NULL OR observed_ms < floor(extract(epoch FROM job.created_at)*1000)::bigint-10000
     OR observed_ms > floor(extract(epoch FROM job.expires_at)*1000)::bigint+10000
     OR result_status IS NULL OR result_status NOT IN ('APPLIED','FAILED','UNCERTAIN')
     OR attempted IS NULL
     OR (result_status='APPLIED' AND (attempted IS DISTINCT FROM true OR failure IS NOT NULL
       OR before_frame IS NULL OR echo_frame IS NULL OR after_frame IS NULL OR probe_frame IS NULL))
     OR (result_status='FAILED' AND (attempted IS DISTINCT FROM false OR failure IS NULL))
     OR (result_status='UNCERTAIN' AND (attempted IS DISTINCT FROM true OR failure IS NULL)) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_INVALID';
  END IF;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=job.gateway_id;
  IF state_row.control_epoch IS DISTINCT FROM p_epoch
     OR state_row.current_boot_nonce IS DISTINCT FROM p_nonce
     OR state_row.boot_id IS DISTINCT FROM p_boot THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_STALE';
  END IF;
  UPDATE iot.sensor_address_changes SET status=result_status,before_hex=before_frame,
    write_echo_hex=echo_frame,after_hex=after_frame,probe_hex=probe_frame,
    write_attempted=attempted,error_code=failure,observed_at_ms=observed_ms,completed_at=now()
    WHERE request_id=request;
  RETURN true;
END $$;

ALTER FUNCTION admin_rpc.sensor_address_change_create(UUID,UUID,TEXT,TEXT,INTEGER,INTEGER,BOOLEAN,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_address_change_get(UUID,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_address_change_latest(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_address_change_reconcile(UUID,UUID,UUID,UUID,BOOLEAN,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION service_rpc.sensor_address_change_claim() OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_address_change_mark(UUID,BIGINT,TEXT,TEXT,TEXT)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_address_change_for_result(UUID,TEXT)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_address_change_record(
  UUID,TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,BOOLEAN,TEXT,BIGINT)
  OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION
  admin_rpc.sensor_address_change_create(UUID,UUID,TEXT,TEXT,INTEGER,INTEGER,BOOLEAN,UUID),
  admin_rpc.sensor_address_change_get(UUID,UUID),
  admin_rpc.sensor_address_change_latest(UUID),
  admin_rpc.sensor_address_change_reconcile(UUID,UUID,UUID,UUID,BOOLEAN,UUID),
  service_rpc.sensor_address_change_claim(),
  service_rpc.sensor_address_change_mark(UUID,BIGINT,TEXT,TEXT,TEXT),
  service_rpc.sensor_address_change_for_result(UUID,TEXT),
  service_rpc.sensor_address_change_record(UUID,TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,BOOLEAN,TEXT,BIGINT)
  FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_address_change_create(UUID,UUID,TEXT,TEXT,INTEGER,INTEGER,BOOLEAN,UUID),
  admin_rpc.sensor_address_change_get(UUID,UUID),
  admin_rpc.sensor_address_change_latest(UUID) TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_address_change_reconcile(UUID,UUID,UUID,UUID,BOOLEAN,UUID)
  TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  service_rpc.sensor_address_change_claim(),
  service_rpc.sensor_address_change_mark(UUID,BIGINT,TEXT,TEXT,TEXT),
  service_rpc.sensor_address_change_for_result(UUID,TEXT),
  service_rpc.sensor_address_change_record(UUID,TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,BOOLEAN,TEXT,BIGINT)
  TO huahai_config_dispatch;
COMMIT;
