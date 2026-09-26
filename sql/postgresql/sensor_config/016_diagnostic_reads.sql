\set ON_ERROR_STOP on

-- One bounded FC03/04 transaction on the existing UART.  No configuration
-- change, vendor writes, address scan, or fabricated measurement is allowed.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_control_state') IS NULL
     OR to_regclass('iot.sensor_configuration_state') IS NULL
     OR to_regprocedure('iam.require_capability(text)') IS NULL THEN
    RAISE EXCEPTION '016_diagnostic_reads requires configuration/control migrations';
  END IF;
END
$$;

CREATE TABLE iot.sensor_diagnostic_reads (
  request_id UUID PRIMARY KEY,
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id TEXT NOT NULL CHECK(node_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  requested_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  bus_id TEXT NOT NULL CHECK(bus_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  address INTEGER NOT NULL CHECK(address BETWEEN 1 AND 247),
  function_code INTEGER NOT NULL CHECK(function_code IN (3,4)),
  start_register INTEGER NOT NULL CHECK(start_register BETWEEN 0 AND 65535),
  register_count INTEGER NOT NULL CHECK(register_count BETWEEN 1 AND 16),
  status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK(status IN ('PENDING','RESERVED','SENT','OK','FAILED','EXPIRED')),
  control_epoch BIGINT,
  control_nonce TEXT,
  boot_id TEXT,
  control_seq BIGINT,
  payload_hash CHAR(64) CHECK(payload_hash IS NULL OR payload_hash ~ '^[0-9a-f]{64}$'),
  raw_frame_hex TEXT CHECK(raw_frame_hex IS NULL OR (length(raw_frame_hex) BETWEEN 2 AND 74
    AND length(raw_frame_hex)%2=0 AND raw_frame_hex ~ '^[0-9a-f]+$')),
  error_code TEXT CHECK(error_code IS NULL OR error_code ~ '^[A-Z0-9_]{1,64}$'),
  observed_at_ms BIGINT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  expires_at TIMESTAMPTZ NOT NULL,
  completed_at TIMESTAMPTZ,
  CHECK(start_register + register_count <= 65536),
  CHECK(expires_at > created_at AND expires_at <= created_at + interval '2 minutes')
);
CREATE UNIQUE INDEX sensor_diagnostic_one_active_per_gateway
  ON iot.sensor_diagnostic_reads(gateway_id)
  WHERE status IN ('PENDING','RESERVED','SENT');
CREATE INDEX sensor_diagnostic_pending_idx
  ON iot.sensor_diagnostic_reads(created_at,request_id) WHERE status='PENDING';

ALTER TABLE iot.sensor_diagnostic_reads ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_diagnostic_reads FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.sensor_diagnostic_reads FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;
CREATE POLICY sensor_diagnostic_admin ON iot.sensor_diagnostic_reads
  TO huahai_admin_data_rpc_owner
  USING(iam.capability_allows_gateway(gateway_id))
  WITH CHECK(iam.capability_allows_gateway(gateway_id));
CREATE POLICY sensor_diagnostic_service ON iot.sensor_diagnostic_reads
  TO huahai_config_dispatch_owner USING(true) WITH CHECK(true);
GRANT SELECT,INSERT,UPDATE(status) ON iot.sensor_diagnostic_reads TO huahai_admin_data_rpc_owner;
GRANT SELECT,INSERT,UPDATE(status,control_epoch,control_nonce,boot_id,control_seq,
  payload_hash,raw_frame_hex,error_code,observed_at_ms,completed_at)
  ON iot.sensor_diagnostic_reads TO huahai_config_dispatch_owner;
GRANT SELECT ON iot.sensor_configuration_state,
  iot.sensor_configuration_versions TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.sensor_diagnostic_create(
  target UUID, request UUID, bus TEXT, addr INTEGER, func INTEGER,
  first_register INTEGER, quantity INTEGER, trace UUID
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; gateway iot.gateways%ROWTYPE; state iot.sensor_configuration_state%ROWTYPE;
DECLARE config JSONB; existing iot.sensor_diagnostic_reads%ROWTYPE; expiry TIMESTAMPTZ;
BEGIN
  actor:=iam.require_capability('sensor.create');
  IF target IS NULL OR request IS NULL OR trace IS NULL
     OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT * INTO gateway FROM iot.gateways WHERE gateway_id=target;
  SELECT * INTO state FROM iot.sensor_configuration_state WHERE gateway_id=target;
  IF gateway.gateway_id IS NULL OR state.gateway_id IS NULL
     OR state.reported_revision IS DISTINCT FROM state.desired_revision
     OR state.desired_revision < 1 OR state.sync_status<>'APPLIED' THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_DEVICE_NOT_READY';
  END IF;
  IF bus IS NULL OR bus !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR addr IS NULL OR addr NOT BETWEEN 1 AND 247 OR func IS NULL OR func NOT IN (3,4)
     OR first_register IS NULL OR first_register NOT BETWEEN 0 AND 65535
     OR quantity IS NULL OR quantity NOT BETWEEN 1 AND 16 OR first_register+quantity > 65536 THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_REQUEST_INVALID';
  END IF;
  SELECT canonical_payload::jsonb INTO config FROM iot.sensor_configuration_versions
   WHERE gateway_id=target AND revision=state.desired_revision
     AND node_id=gateway.node_id AND station_id=gateway.station_id;
  IF config IS NULL OR NOT EXISTS (
    SELECT 1 FROM jsonb_array_elements(config->'buses') b WHERE b->>'bus_id'=bus
  ) THEN RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_BUS_INVALID'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(target::text,51706));
  UPDATE iot.sensor_diagnostic_reads SET status='EXPIRED'
   WHERE gateway_id=target AND status IN ('PENDING','RESERVED','SENT')
     AND expires_at<=clock_timestamp();
  SELECT * INTO existing FROM iot.sensor_diagnostic_reads WHERE request_id=request;
  IF FOUND THEN
    IF existing.gateway_id<>target OR existing.requested_by<>actor
       OR existing.bus_id<>bus OR existing.address<>addr
       OR existing.function_code<>func OR existing.start_register<>first_register
       OR existing.register_count<>quantity THEN
      RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_REQUEST_CONFLICT';
    END IF;
    RETURN jsonb_build_object('request_id',existing.request_id,'status',existing.status,
      'expires_at',existing.expires_at);
  END IF;
  IF EXISTS(SELECT 1 FROM iot.sensor_diagnostic_reads WHERE gateway_id=target
      AND status IN ('PENDING','RESERVED','SENT')) THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_ALREADY_PENDING';
  END IF;
  expiry:=clock_timestamp()+interval '90 seconds';
  INSERT INTO iot.sensor_diagnostic_reads(
    request_id,gateway_id,node_id,requested_by,bus_id,address,function_code,
    start_register,register_count,expires_at
  ) VALUES(request,target,gateway.node_id,actor,bus,addr,func,first_register,quantity,expiry);
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object(
    'route_key','sensor.diagnostic.create',
    'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),
      'organization_id',(SELECT organization_id FROM iot.stations WHERE station_id=gateway.station_id),
      'station_id',gateway.station_id,'reason_code','DIAGNOSTIC_REQUEST_CREATED')),
    'sensor_diagnostic',request::text,NULL,jsonb_build_object(
      'gateway_id',target,'bus_id',bus,'address',addr,'function',func,
      'start',first_register,'count',quantity));
  RETURN jsonb_build_object('request_id',request,'status','PENDING','expires_at',expiry);
END $$;

CREATE FUNCTION admin_rpc.sensor_diagnostic_get(target UUID, request UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE row_value iot.sensor_diagnostic_reads%ROWTYPE;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  IF target IS NULL OR request IS NULL OR NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT * INTO row_value FROM iot.sensor_diagnostic_reads
   WHERE gateway_id=target AND request_id=request;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN jsonb_build_object(
    'request_id',row_value.request_id,'status',CASE WHEN row_value.status IN ('PENDING','RESERVED','SENT')
      AND row_value.expires_at<=clock_timestamp() THEN 'EXPIRED' ELSE row_value.status END,
    'bus_id',row_value.bus_id,'address',row_value.address,'function',row_value.function_code,
    'start',row_value.start_register,'count',row_value.register_count,
    'raw_frame_hex',row_value.raw_frame_hex,'error_code',row_value.error_code,
    'observed_at_ms',row_value.observed_at_ms,'created_at',row_value.created_at,
    'expires_at',row_value.expires_at,'completed_at',row_value.completed_at);
END $$;

CREATE FUNCTION service_rpc.sensor_diagnostic_claim()
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_diagnostic_reads%ROWTYPE;
DECLARE state_row iot.sensor_control_state%ROWTYPE;
BEGIN
  SELECT d.* INTO job FROM iot.sensor_diagnostic_reads d
    JOIN iot.sensor_control_state s ON s.gateway_id=d.gateway_id
    WHERE d.status='PENDING' AND d.expires_at>clock_timestamp()
      AND s.current_boot_nonce IS NOT NULL
      AND s.last_hello_at>clock_timestamp()-interval '90 seconds'
      AND EXISTS(SELECT 1 FROM iot.sensor_control_hello_events h
        WHERE h.gateway_id=d.gateway_id AND h.control_epoch=s.control_epoch
          AND h.boot_nonce=s.current_boot_nonce AND h.boot_id=s.boot_id
          AND h.capabilities->'diagnostic_read_v1'='true'::jsonb)
    ORDER BY d.created_at,d.request_id LIMIT 1 FOR UPDATE OF d SKIP LOCKED;
  IF NOT FOUND THEN RETURN NULL; END IF;
  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(job.node_id);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      UPDATE iot.sensor_diagnostic_reads SET status='FAILED',
        error_code='DIAGNOSTIC_DEVICE_NOT_ADMITTED',completed_at=now()
        WHERE request_id=job.request_id;
      RETURN NULL;
    END IF;
    RAISE;
  END;
  SELECT * INTO state_row FROM iot.sensor_control_state
    WHERE gateway_id=job.gateway_id FOR UPDATE;
  IF state_row.next_seq>=9223372036854775807 THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_SEQUENCE_EXHAUSTED';
  END IF;
  UPDATE iot.sensor_diagnostic_reads SET status='RESERVED',control_epoch=state_row.control_epoch,
    control_nonce=state_row.current_boot_nonce,boot_id=state_row.boot_id,
    control_seq=state_row.next_seq WHERE request_id=job.request_id;
  UPDATE iot.sensor_control_state SET next_seq=next_seq+1,updated_at=now()
    WHERE gateway_id=job.gateway_id;
  RETURN jsonb_build_object('request_id',job.request_id,'node',job.node_id,
    'bus_id',job.bus_id,'address',job.address,'function',job.function_code,
    'start',job.start_register,'count',job.register_count,
    'epoch',state_row.control_epoch,'nonce',state_row.current_boot_nonce,
    'boot_id',state_row.boot_id,'seq',state_row.next_seq,
    'expires_at_ms',floor(extract(epoch FROM job.expires_at)*1000)::bigint);
END $$;

CREATE FUNCTION service_rpc.sensor_diagnostic_mark(
  request UUID, expected_seq BIGINT, digest_value TEXT, new_status TEXT, failure TEXT
) RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_diagnostic_reads%ROWTYPE;
BEGIN
  SELECT * INTO job FROM iot.sensor_diagnostic_reads WHERE request_id=request FOR UPDATE;
  IF NOT FOUND OR job.status NOT IN ('RESERVED','SENT') OR job.control_seq IS DISTINCT FROM expected_seq
     OR new_status NOT IN ('SENT','FAILED')
     OR (new_status='SENT' AND (job.status<>'RESERVED' OR digest_value !~ '^[0-9a-f]{64}$'))
     OR (new_status='FAILED' AND digest_value IS NOT NULL AND digest_value !~ '^[0-9a-f]{64}$')
     OR (job.status='SENT' AND (new_status<>'FAILED' OR digest_value IS DISTINCT FROM job.payload_hash))
     OR (new_status='SENT' AND failure IS NOT NULL)
     OR (new_status='FAILED' AND (failure IS NULL OR failure !~ '^[A-Z0-9_]{1,64}$')) THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_MARK_INVALID';
  END IF;
  UPDATE iot.sensor_diagnostic_reads SET status=new_status,payload_hash=digest_value,
    error_code=failure,completed_at=CASE WHEN new_status='FAILED' THEN now() ELSE NULL END
    WHERE request_id=request;
  RETURN true;
END $$;

CREATE FUNCTION service_rpc.sensor_diagnostic_for_result(request UUID, p_node TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_diagnostic_reads%ROWTYPE;
BEGIN
  PERFORM service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO job FROM iot.sensor_diagnostic_reads
    WHERE request_id=request AND node_id=p_node AND status='SENT';
  IF NOT FOUND THEN RETURN NULL; END IF;
  RETURN jsonb_build_object('request_id',job.request_id,'node',job.node_id,
    'bus_id',job.bus_id,'address',job.address,'function',job.function_code,
    'start',job.start_register,'count',job.register_count,
    'epoch',job.control_epoch,'nonce',job.control_nonce,'boot_id',job.boot_id,
    'seq',job.control_seq,'payload_hash',job.payload_hash,
    'expires_at_ms',floor(extract(epoch FROM job.expires_at)*1000)::bigint);
END $$;

CREATE FUNCTION service_rpc.sensor_diagnostic_record(
  request UUID,p_node TEXT,p_epoch BIGINT,p_nonce TEXT,p_boot TEXT,p_seq BIGINT,
  digest_value TEXT,result_status TEXT,frame TEXT,failure TEXT,observed_ms BIGINT
) RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,service_rpc,iot AS $$
DECLARE job iot.sensor_diagnostic_reads%ROWTYPE;
DECLARE state_row iot.sensor_control_state%ROWTYPE;
BEGIN
  PERFORM service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO job FROM iot.sensor_diagnostic_reads WHERE request_id=request FOR UPDATE;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=job.gateway_id;
  IF job.request_id IS NULL OR job.status<>'SENT' OR job.node_id<>p_node
     OR job.control_epoch IS DISTINCT FROM p_epoch OR job.control_nonce IS DISTINCT FROM p_nonce
     OR job.boot_id IS DISTINCT FROM p_boot OR job.control_seq IS DISTINCT FROM p_seq
     OR job.payload_hash IS DISTINCT FROM digest_value
     OR state_row.control_epoch IS DISTINCT FROM p_epoch
     OR state_row.current_boot_nonce IS DISTINCT FROM p_nonce
     OR state_row.boot_id IS DISTINCT FROM p_boot
     OR job.expires_at+interval '10 seconds'<=clock_timestamp()
     OR observed_ms IS NULL OR observed_ms < floor(extract(epoch FROM job.created_at)*1000)::bigint-10000
     OR observed_ms > floor(extract(epoch FROM job.expires_at)*1000)::bigint+10000
     OR (result_status='OK' AND (failure IS NOT NULL OR frame IS NULL
         OR length(frame)<>10+4*job.register_count OR frame !~ '^[0-9a-f]+$'))
     OR (result_status='FAILED' AND (failure IS NULL OR failure !~ '^[A-Z0-9_]{1,64}$'
         OR (frame IS NOT NULL AND (length(frame) NOT BETWEEN 2 AND 74
            OR length(frame)%2<>0 OR frame !~ '^[0-9a-f]+$'))))
     OR result_status IS NULL OR result_status NOT IN ('OK','FAILED') THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_RESULT_INVALID';
  END IF;
  UPDATE iot.sensor_diagnostic_reads SET status=result_status,
    raw_frame_hex=frame,error_code=failure,observed_at_ms=observed_ms,completed_at=now()
    WHERE request_id=request;
  RETURN true;
END $$;

ALTER FUNCTION admin_rpc.sensor_diagnostic_create(UUID,UUID,TEXT,INTEGER,INTEGER,INTEGER,INTEGER,UUID)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_diagnostic_get(UUID,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION service_rpc.sensor_diagnostic_claim() OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_diagnostic_mark(UUID,BIGINT,TEXT,TEXT,TEXT)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_diagnostic_for_result(UUID,TEXT)
  OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.sensor_diagnostic_record(UUID,TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT,TEXT,BIGINT)
  OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION
  admin_rpc.sensor_diagnostic_create(UUID,UUID,TEXT,INTEGER,INTEGER,INTEGER,INTEGER,UUID),
  admin_rpc.sensor_diagnostic_get(UUID,UUID),
  service_rpc.sensor_diagnostic_claim(),
  service_rpc.sensor_diagnostic_mark(UUID,BIGINT,TEXT,TEXT,TEXT),
  service_rpc.sensor_diagnostic_for_result(UUID,TEXT),
  service_rpc.sensor_diagnostic_record(UUID,TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT,TEXT,BIGINT)
  FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;
GRANT EXECUTE ON FUNCTION
  admin_rpc.sensor_diagnostic_create(UUID,UUID,TEXT,INTEGER,INTEGER,INTEGER,INTEGER,UUID),
  admin_rpc.sensor_diagnostic_get(UUID,UUID) TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  service_rpc.sensor_diagnostic_claim(),
  service_rpc.sensor_diagnostic_mark(UUID,BIGINT,TEXT,TEXT,TEXT),
  service_rpc.sensor_diagnostic_for_result(UUID,TEXT),
  service_rpc.sensor_diagnostic_record(UUID,TEXT,BIGINT,TEXT,TEXT,BIGINT,TEXT,TEXT,TEXT,TEXT,BIGINT)
  TO huahai_config_dispatch;
COMMIT;
