\set ON_ERROR_STOP on

-- Candidate only.  Runtime reports are append-only device evidence.  They
-- never update sensor_configuration_state.reported_revision/sync_status and
-- therefore never turn a health report into a configuration ACK.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
BEGIN
  IF to_regclass('iot.sensor_control_state') IS NULL
     OR to_regclass('iot.sensor_configuration_versions') IS NULL
     OR to_regclass('iot.sensor_configuration_channel_identity') IS NULL THEN
    RAISE EXCEPTION '008 requires the 001 and 003 sensor configuration/control migrations';
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS iot.sensor_runtime_report_events (
  report_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  node_id VARCHAR(128) NOT NULL
    CHECK (node_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  control_epoch BIGINT NOT NULL CHECK (control_epoch BETWEEN 0 AND 9223372036854775807),
  nonce VARCHAR(128) NOT NULL
    CHECK (nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  boot_id VARCHAR(128) NOT NULL
    CHECK (boot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  report_seq BIGINT NOT NULL CHECK (report_seq BETWEEN 1 AND 9223372036854775807),
  config_revision BIGINT NOT NULL CHECK (config_revision BETWEEN 0 AND 9223372036854775807),
  app_version VARCHAR(64) NOT NULL
    CHECK (app_version ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  queue_pending INTEGER NOT NULL CHECK (queue_pending BETWEEN 0 AND 1000000),
  clock_valid BOOLEAN NOT NULL,
  channel_count SMALLINT NOT NULL CHECK (channel_count BETWEEN 0 AND 16),
  payload_hash CHAR(64) NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  payload TEXT NOT NULL CHECK (octet_length(payload) BETWEEN 1 AND 4096),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (gateway_id, control_epoch, nonce, boot_id, report_seq)
);

CREATE TABLE IF NOT EXISTS iot.sensor_runtime_report_channels (
  report_id UUID NOT NULL REFERENCES iot.sensor_runtime_report_events(report_id),
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  channel_id TEXT NOT NULL
    CHECK (channel_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  status VARCHAR(16) NOT NULL CHECK (status IN ('OK','TIMEOUT','READ_ERROR','DISABLED')),
  error_code VARCHAR(64)
    CHECK (error_code IS NULL OR error_code ~ '^[A-Z0-9][A-Z0-9_.:-]{0,63}$'),
  last_read_at_ms BIGINT
    CHECK (last_read_at_ms IS NULL OR last_read_at_ms BETWEEN 946684800000 AND 4102444800000),
  PRIMARY KEY (report_id, channel_id)
);

CREATE TABLE IF NOT EXISTS iot.sensor_runtime_report_latest (
  gateway_id UUID NOT NULL REFERENCES iot.gateways(gateway_id),
  channel_id TEXT NOT NULL
    CHECK (channel_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  node_id VARCHAR(128) NOT NULL
    CHECK (node_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  control_epoch BIGINT NOT NULL CHECK (control_epoch BETWEEN 0 AND 9223372036854775807),
  nonce VARCHAR(128) NOT NULL
    CHECK (nonce ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  boot_id VARCHAR(128) NOT NULL
    CHECK (boot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
  report_seq BIGINT NOT NULL CHECK (report_seq BETWEEN 1 AND 9223372036854775807),
  config_revision BIGINT NOT NULL CHECK (config_revision BETWEEN 0 AND 9223372036854775807),
  app_version VARCHAR(64) NOT NULL
    CHECK (app_version ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'),
  queue_pending INTEGER NOT NULL CHECK (queue_pending BETWEEN 0 AND 1000000),
  clock_valid BOOLEAN NOT NULL,
  status VARCHAR(16) NOT NULL CHECK (status IN ('OK','TIMEOUT','READ_ERROR','DISABLED')),
  error_code VARCHAR(64)
    CHECK (error_code IS NULL OR error_code ~ '^[A-Z0-9][A-Z0-9_.:-]{0,63}$'),
  last_read_at_ms BIGINT
    CHECK (last_read_at_ms IS NULL OR last_read_at_ms BETWEEN 946684800000 AND 4102444800000),
  report_id UUID NOT NULL REFERENCES iot.sensor_runtime_report_events(report_id),
  reported_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (gateway_id, channel_id)
);

CREATE INDEX IF NOT EXISTS sensor_runtime_report_event_order_idx
  ON iot.sensor_runtime_report_events(gateway_id, control_epoch, nonce, boot_id, report_seq DESC);
CREATE INDEX IF NOT EXISTS sensor_runtime_report_event_received_idx
  ON iot.sensor_runtime_report_events(gateway_id, received_at DESC, report_id DESC);
CREATE INDEX IF NOT EXISTS sensor_runtime_report_channel_gateway_idx
  ON iot.sensor_runtime_report_channels(gateway_id, channel_id, report_id);

DO $$
DECLARE table_name TEXT;
BEGIN
  FOREACH table_name IN ARRAY ARRAY[
    'sensor_runtime_report_events',
    'sensor_runtime_report_channels',
    'sensor_runtime_report_latest'
  ] LOOP
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY', table_name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY', table_name);
    EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC', table_name);
    EXECUTE format('REVOKE ALL ON iot.%I FROM huahai_config_dispatch', table_name);
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_login') THEN
      EXECUTE format('REVOKE ALL ON iot.%I FROM huahai_admin_login', table_name);
    END IF;
    EXECUTE format('DROP POLICY IF EXISTS sensor_runtime_report_dispatch ON iot.%I', table_name);
    EXECUTE format(
      'CREATE POLICY sensor_runtime_report_dispatch ON iot.%I '
      'TO huahai_config_dispatch_owner USING(true) WITH CHECK(true)', table_name
    );
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_rpc_owner') THEN
      EXECUTE format('DROP POLICY IF EXISTS sensor_runtime_report_admin ON iot.%I', table_name);
      EXECUTE format(
        'CREATE POLICY sensor_runtime_report_admin ON iot.%I '
        'FOR SELECT TO huahai_admin_rpc_owner '
        'USING(iam.capability_allows_gateway(gateway_id))', table_name
      );
    END IF;
  END LOOP;
END
$$;

GRANT USAGE ON SCHEMA iot, public TO huahai_config_dispatch_owner;
GRANT EXECUTE ON FUNCTION public.digest(TEXT, TEXT) TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT ON iot.sensor_runtime_report_events TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT ON iot.sensor_runtime_report_channels TO huahai_config_dispatch_owner;
GRANT SELECT, INSERT, UPDATE ON iot.sensor_runtime_report_latest TO huahai_config_dispatch_owner;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_rpc_owner') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA iot, iam, public TO huahai_admin_rpc_owner';
    EXECUTE 'GRANT EXECUTE ON FUNCTION iam.require_capability(TEXT),iam.capability_allows_gateway(UUID) TO huahai_admin_rpc_owner';
    EXECUTE 'GRANT SELECT ON iot.sensor_runtime_report_events TO huahai_admin_rpc_owner';
    EXECUTE 'GRANT SELECT ON iot.sensor_runtime_report_channels TO huahai_admin_rpc_owner';
    EXECUTE 'GRANT SELECT ON iot.sensor_runtime_report_latest TO huahai_admin_rpc_owner';
  END IF;
END
$$;

-- Runtime report evidence is immutable.  A duplicate report is recognized by
-- the service RPC before this append-only table is changed.
CREATE OR REPLACE FUNCTION iot.sensor_runtime_report_immutable()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  RAISE EXCEPTION 'sensor runtime report evidence is append-only';
END
$$;
ALTER FUNCTION iot.sensor_runtime_report_immutable() OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.sensor_runtime_report_immutable() FROM PUBLIC;
DROP TRIGGER IF EXISTS sensor_runtime_report_event_immutable ON iot.sensor_runtime_report_events;
CREATE TRIGGER sensor_runtime_report_event_immutable
  BEFORE UPDATE OR DELETE ON iot.sensor_runtime_report_events
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_runtime_report_immutable();
DROP TRIGGER IF EXISTS sensor_runtime_report_channels_immutable ON iot.sensor_runtime_report_channels;
CREATE TRIGGER sensor_runtime_report_channels_immutable
  BEFORE UPDATE OR DELETE ON iot.sensor_runtime_report_channels
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_runtime_report_immutable();

CREATE OR REPLACE FUNCTION service_rpc.sensor_report_record(
  p_node TEXT, p_raw TEXT, p_payload_hash TEXT
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, service_rpc, iot AS $$
DECLARE
  gateway UUID;
  control iot.sensor_control_state%ROWTYPE;
  version_row iot.sensor_configuration_versions%ROWTYPE;
  existing iot.sensor_runtime_report_events%ROWTYPE;
  body JSONB;
  item JSONB;
  channel_id_value TEXT;
  channel_status TEXT;
  channel_error TEXT;
  channel_read_ms BIGINT;
  channel_ids TEXT[] := ARRAY[]::TEXT[];
  report_epoch BIGINT;
  report_nonce TEXT;
  report_boot_id TEXT;
  report_seq_value BIGINT;
  report_revision BIGINT;
  report_app_version TEXT;
  report_queue_pending INTEGER;
  report_clock_valid BOOLEAN;
  channel_count INTEGER;
  prior_seq BIGINT;
  report_uuid UUID;
  reported_at_value TIMESTAMPTZ;
BEGIN
  IF p_node IS NULL OR p_node !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR p_raw IS NULL OR octet_length(p_raw) NOT BETWEEN 1 AND 4096
     OR p_payload_hash IS NULL OR p_payload_hash !~ '^[0-9a-f]{64}$'
     OR p_payload_hash <> encode(public.digest(p_raw, 'sha256'), 'hex') THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
  END IF;
  BEGIN
    body := p_raw::JSONB;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
  END;
  IF jsonb_typeof(body) IS DISTINCT FROM 'object'
     OR body - ARRAY[
       'schema','node','epoch','nonce','boot_id','report_seq',
       'config_revision','app_version','queue_pending','clock_valid','channels'
     ] <> '{}'::JSONB
     OR body->>'schema' IS DISTINCT FROM 'HH-DEVICE-REPORT-v1'
     OR body->>'node' IS DISTINCT FROM p_node
     OR body->>'node' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR jsonb_typeof(body->'epoch') IS DISTINCT FROM 'number'
     OR body->>'epoch' !~ '^(0|[1-9][0-9]*)$'
     OR jsonb_typeof(body->'nonce') IS DISTINCT FROM 'string'
     OR body->>'nonce' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR jsonb_typeof(body->'boot_id') IS DISTINCT FROM 'string'
     OR body->>'boot_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
     OR jsonb_typeof(body->'report_seq') IS DISTINCT FROM 'number'
     OR body->>'report_seq' !~ '^[1-9][0-9]*$'
     OR jsonb_typeof(body->'config_revision') IS DISTINCT FROM 'number'
     OR body->>'config_revision' !~ '^(0|[1-9][0-9]*)$'
     OR jsonb_typeof(body->'app_version') IS DISTINCT FROM 'string'
     OR body->>'app_version' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'
     OR jsonb_typeof(body->'queue_pending') IS DISTINCT FROM 'number'
     OR body->>'queue_pending' !~ '^(0|[1-9][0-9]*)$'
     OR jsonb_typeof(body->'clock_valid') IS DISTINCT FROM 'boolean'
     OR jsonb_typeof(body->'channels') IS DISTINCT FROM 'array'
     OR jsonb_array_length(body->'channels') NOT BETWEEN 0 AND 16 THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
  END IF;
  BEGIN
    IF (body->>'epoch')::NUMERIC > 9223372036854775807
       OR (body->>'report_seq')::NUMERIC > 9223372036854775807
       OR (body->>'config_revision')::NUMERIC > 9223372036854775807
       OR (body->>'queue_pending')::NUMERIC > 1000000 THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
    END IF;
    report_epoch := (body->>'epoch')::BIGINT;
    report_nonce := body->>'nonce';
    report_boot_id := body->>'boot_id';
    report_seq_value := (body->>'report_seq')::BIGINT;
    report_revision := (body->>'config_revision')::BIGINT;
    report_app_version := body->>'app_version';
    report_queue_pending := (body->>'queue_pending')::INTEGER;
    report_clock_valid := (body->>'clock_valid')::BOOLEAN;
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
  END;

  gateway := service_rpc.sensor_control_require_identity(p_node);
  SELECT * INTO control
    FROM iot.sensor_control_state
   WHERE gateway_id = gateway
   FOR UPDATE;
  IF NOT FOUND OR control.node_id IS DISTINCT FROM p_node THEN
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED';
  END IF;
  IF control.control_epoch IS DISTINCT FROM report_epoch THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_EPOCH_MISMATCH';
  END IF;
  IF control.current_boot_nonce IS DISTINCT FROM report_nonce THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_NONCE_MISMATCH';
  END IF;
  IF control.boot_id IS DISTINCT FROM report_boot_id THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_BOOT_MISMATCH';
  END IF;

  channel_count := jsonb_array_length(body->'channels');

  -- The configuration revision is an immutable archived gateway snapshot,
  -- not the mutable desired/reported state row.  Every channel below must be
  -- present in that exact device/node snapshot.
  IF channel_count > 0 THEN
    SELECT * INTO version_row
      FROM iot.sensor_configuration_versions
     WHERE gateway_id = gateway AND node_id = p_node AND revision = report_revision;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_CONFIG_NOT_FOUND';
    END IF;
    IF (
      SELECT count(*)
        FROM jsonb_array_elements(version_row.canonical_payload::JSONB->'devices') d
        CROSS JOIN LATERAL jsonb_array_elements(d.value->'channels') c
    ) > 64 THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_CHANNEL_LIMIT';
    END IF;
  END IF;
  FOR item IN SELECT value FROM jsonb_array_elements(body->'channels') LOOP
    IF jsonb_typeof(item) IS DISTINCT FROM 'object'
       OR item - ARRAY['channel_id','status','error_code','last_read_at_ms'] <> '{}'::JSONB
       OR jsonb_typeof(item->'channel_id') IS DISTINCT FROM 'string'
       OR item->>'channel_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
       OR jsonb_typeof(item->'status') IS DISTINCT FROM 'string'
       OR item->>'status' NOT IN ('OK','TIMEOUT','READ_ERROR','DISABLED') THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
    END IF;
    channel_id_value := item->>'channel_id';
    IF channel_id_value = ANY(channel_ids) THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_CHANNEL_DUPLICATE';
    END IF;
    channel_ids := array_append(channel_ids, channel_id_value);
    channel_status := item->>'status';
    channel_error := NULL;
    channel_read_ms := NULL;
    IF item ? 'error_code' THEN
      IF jsonb_typeof(item->'error_code') IS DISTINCT FROM 'string'
         OR item->>'error_code' !~ '^[A-Z0-9][A-Z0-9_.:-]{0,63}$' THEN
        RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
      END IF;
      channel_error := item->>'error_code';
    END IF;
    IF item ? 'last_read_at_ms' THEN
      IF jsonb_typeof(item->'last_read_at_ms') IS DISTINCT FROM 'number'
         OR item->>'last_read_at_ms' !~ '^[0-9]+$' THEN
        RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
      END IF;
      BEGIN
        channel_read_ms := (item->>'last_read_at_ms')::BIGINT;
      EXCEPTION WHEN others THEN
        RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
      END;
      IF channel_read_ms NOT BETWEEN 946684800000 AND 4102444800000 THEN
        RAISE EXCEPTION 'HUAI_REASON:REPORT_INVALID';
      END IF;
    END IF;
    IF NOT EXISTS (
      SELECT 1
        FROM jsonb_array_elements(version_row.canonical_payload::JSONB->'devices') d
        CROSS JOIN LATERAL jsonb_array_elements(d.value->'channels') c
       WHERE c.value->>'channel_id' = channel_id_value
    ) THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_CHANNEL_NOT_CONFIGURED';
    END IF;
  END LOOP;

  -- Serialize the same report identity without granting UPDATE on the
  -- append-only evidence table (row-locking SELECTs require that privilege
  -- on some PostgreSQL versions).  The unique constraint remains the final
  -- integrity guard for a crashed/retried transaction.
  PERFORM pg_advisory_xact_lock(hashtextextended(
    gateway::TEXT || ':' || report_epoch::TEXT || ':' || report_nonce || ':' ||
    report_boot_id || ':' || report_seq_value::TEXT, 73230
  ));
  SELECT * INTO existing
    FROM iot.sensor_runtime_report_events
   WHERE gateway_id = gateway AND control_epoch = report_epoch
     AND nonce = report_nonce AND boot_id = report_boot_id
     AND report_seq = report_seq_value
  ;
  IF FOUND THEN
    IF existing.payload_hash <> p_payload_hash THEN
      RAISE EXCEPTION 'HUAI_REASON:REPORT_ID_CONFLICT';
    END IF;
    RETURN jsonb_build_object(
      'accepted', true, 'duplicate', true, 'reason_code', 'REPORT_DUPLICATE',
      'gateway_id', gateway, 'node', p_node, 'report_seq', report_seq_value,
      'channel_count', existing.channel_count
    );
  END IF;
  SELECT max(report_seq) INTO prior_seq
    FROM iot.sensor_runtime_report_events
   WHERE gateway_id = gateway AND control_epoch = report_epoch
     AND nonce = report_nonce AND boot_id = report_boot_id;
  IF prior_seq IS NOT NULL AND report_seq_value <= prior_seq THEN
    RAISE EXCEPTION 'HUAI_REASON:REPORT_SEQUENCE_REPLAY';
  END IF;

  INSERT INTO iot.sensor_runtime_report_events(
    gateway_id,node_id,control_epoch,nonce,boot_id,report_seq,config_revision,
    app_version,queue_pending,clock_valid,channel_count,payload_hash,payload
  ) VALUES (
    gateway,p_node,report_epoch,report_nonce,report_boot_id,report_seq_value,
    report_revision,report_app_version,report_queue_pending,report_clock_valid,
    channel_count,p_payload_hash,p_raw
  ) RETURNING report_id,received_at INTO report_uuid,reported_at_value;

  FOR item IN SELECT value FROM jsonb_array_elements(body->'channels') LOOP
    channel_id_value := item->>'channel_id';
    channel_status := item->>'status';
    channel_error := CASE WHEN item ? 'error_code' THEN item->>'error_code' ELSE NULL END;
    channel_read_ms := CASE WHEN item ? 'last_read_at_ms' THEN (item->>'last_read_at_ms')::BIGINT ELSE NULL END;
    INSERT INTO iot.sensor_runtime_report_channels(
      report_id,gateway_id,channel_id,status,error_code,last_read_at_ms
    ) VALUES (
      report_uuid,gateway,channel_id_value,channel_status,channel_error,channel_read_ms
    );
    INSERT INTO iot.sensor_runtime_report_latest(
      gateway_id,channel_id,node_id,control_epoch,nonce,boot_id,report_seq,
      config_revision,app_version,queue_pending,clock_valid,status,error_code,
      last_read_at_ms,report_id,reported_at
    ) VALUES (
      gateway,channel_id_value,p_node,report_epoch,report_nonce,report_boot_id,
      report_seq_value,report_revision,report_app_version,report_queue_pending,
      report_clock_valid,channel_status,channel_error,channel_read_ms,
      report_uuid,reported_at_value
    ) ON CONFLICT (gateway_id,channel_id) DO UPDATE SET
      node_id=EXCLUDED.node_id,control_epoch=EXCLUDED.control_epoch,
      nonce=EXCLUDED.nonce,boot_id=EXCLUDED.boot_id,report_seq=EXCLUDED.report_seq,
      config_revision=EXCLUDED.config_revision,app_version=EXCLUDED.app_version,
      queue_pending=EXCLUDED.queue_pending,clock_valid=EXCLUDED.clock_valid,
      status=EXCLUDED.status,error_code=EXCLUDED.error_code,
      last_read_at_ms=EXCLUDED.last_read_at_ms,report_id=EXCLUDED.report_id,
      reported_at=EXCLUDED.reported_at;
  END LOOP;
  RETURN jsonb_build_object(
    'accepted', true, 'duplicate', false, 'reason_code', 'REPORT_ACCEPTED',
    'gateway_id', gateway, 'node', p_node, 'report_seq', report_seq_value,
    'channel_count', channel_count
  );
END
$$;

ALTER FUNCTION service_rpc.sensor_report_record(TEXT,TEXT,TEXT)
  OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION service_rpc.sensor_report_record(TEXT,TEXT,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION service_rpc.sensor_report_record(TEXT,TEXT,TEXT)
  TO huahai_config_dispatch;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_report_get(target UUID)
RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, iam, admin_rpc AS $$
DECLARE result JSONB;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  IF NOT iam.capability_allows_gateway(target) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT jsonb_build_object(
    'gateway_id', g.gateway_id,
    'node_id', g.node_id,
    'epoch', e.control_epoch,
    'nonce', e.nonce,
    'boot_id', e.boot_id,
    'report_seq', e.report_seq,
    'config_revision', e.config_revision,
    'app_version', e.app_version,
    'queue_pending', e.queue_pending,
    'clock_valid', e.clock_valid,
    'reported_at', e.received_at,
    'channels', COALESCE((
      SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
        'channel_id', l.channel_id,
        'status', l.status,
        'error_code', l.error_code,
        'reported_at', l.reported_at,
        'last_read_at_ms', l.last_read_at_ms
      )) ORDER BY l.channel_id)
      FROM iot.sensor_runtime_report_latest l
      WHERE l.gateway_id = g.gateway_id AND l.config_revision=e.config_revision
        AND l.control_epoch=e.control_epoch AND l.boot_id=e.boot_id AND l.nonce=e.nonce
    ), '[]'::JSONB)
  ) INTO result
  FROM iot.gateways g
  LEFT JOIN LATERAL (
    SELECT event.*
      FROM iot.sensor_runtime_report_events event
     WHERE event.gateway_id = g.gateway_id
     ORDER BY event.received_at DESC, event.report_id DESC
     LIMIT 1
  ) e ON true
  WHERE g.gateway_id = target;
  IF result IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN result;
END
$$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_rpc_owner') THEN
    EXECUTE 'ALTER FUNCTION admin_rpc.sensor_report_get(UUID) OWNER TO huahai_admin_rpc_owner';
    EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.sensor_report_get(UUID) FROM PUBLIC';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_admin_login') THEN
    EXECUTE 'GRANT EXECUTE ON FUNCTION admin_rpc.sensor_report_get(UUID) TO huahai_admin_login';
  END IF;
END
$$;

COMMIT;
