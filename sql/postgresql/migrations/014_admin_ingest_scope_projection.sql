\set ON_ERROR_STOP on

-- Materialized administration scope projection for bounded tenant queries.
-- No browser write, retry, outbox, TDengine, cleanup, or device-control RPC.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='10min';

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='013_admin_operations_bounded' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '013_admin_operations_bounded:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '014 requires exact APPLIED 013v1'; END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='014_admin_ingest_scope_projection'
      AND contract_checksum<>encode(public.digest(
        '014_admin_ingest_scope_projection:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '014_admin_ingest_scope_projection checksum mismatch'; END IF;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

CREATE TABLE IF NOT EXISTS iot.admin_ingest_scope_projection(
  message_id UUID PRIMARY KEY REFERENCES iot.ingest_messages(message_id),
  trace_id UUID NOT NULL,
  organization_id UUID REFERENCES iot.organizations(organization_id),
  station_id UUID REFERENCES iot.stations(station_id),
  gateway_id UUID REFERENCES iot.gateways(gateway_id),
  station_code VARCHAR(64),
  gateway_code VARCHAR(64),
  node_id VARCHAR(128) NOT NULL,
  metric_code INTEGER,
  source_type VARCHAR(24) NOT NULL,
  quality VARCHAR(16) NOT NULL,
  time_source VARCHAR(24) NOT NULL,
  status VARCHAR(16) NOT NULL,
  attempts INTEGER NOT NULL CHECK(attempts>=0),
  received_at TIMESTAMPTZ NOT NULL,
  next_attempt_at TIMESTAMPTZ,
  processed_at TIMESTAMPTZ,
  error_code VARCHAR(64),
  last_error_sha256 CHAR(64),
  binding_state VARCHAR(40) NOT NULL CHECK(binding_state IN
    ('BOUND_AT_INGEST','BACKFILLED_AT_INGEST','UNBOUND','REBUILT_AFTER_GATEWAY_CHANGE')),
  binding_version BIGINT NOT NULL DEFAULT 1 CHECK(binding_version>0),
  binding_changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK((binding_state='UNBOUND')=(organization_id IS NULL AND station_id IS NULL
    AND gateway_id IS NULL AND station_code IS NULL AND gateway_code IS NULL)),
  CHECK(binding_state='UNBOUND' OR (organization_id IS NOT NULL AND station_id IS NOT NULL
    AND gateway_id IS NOT NULL AND station_code IS NOT NULL AND gateway_code IS NOT NULL))
);
ALTER TABLE iot.admin_ingest_scope_projection OWNER TO huahai_schema_owner;

CREATE TABLE IF NOT EXISTS iot.admin_ingest_scope_rebuild_events(
  event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  node_id VARCHAR(128) NOT NULL,
  event_reason VARCHAR(64) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPLIED')),
  old_gateway_id UUID,
  new_gateway_id UUID,
  old_station_id UUID,
  new_station_id UUID,
  old_organization_id UUID,
  new_organization_id UUID,
  requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  applied_at TIMESTAMPTZ,
  applied_by TEXT,
  apply_reason TEXT,
  affected_rows BIGINT,
  before_hash CHAR(64),
  after_hash CHAR(64),
  CHECK((status='PENDING' AND applied_at IS NULL AND applied_by IS NULL
    AND apply_reason IS NULL AND affected_rows IS NULL AND before_hash IS NULL
    AND after_hash IS NULL) OR
    (status='APPLIED' AND applied_at IS NOT NULL AND applied_by IS NOT NULL
      AND apply_reason IS NOT NULL AND affected_rows IS NOT NULL
      AND before_hash IS NOT NULL AND after_hash IS NOT NULL))
);
ALTER TABLE iot.admin_ingest_scope_rebuild_events OWNER TO huahai_schema_owner;
CREATE UNIQUE INDEX IF NOT EXISTS admin_ingest_scope_rebuild_one_pending_idx
  ON iot.admin_ingest_scope_rebuild_events(node_id) WHERE status='PENDING';

-- Page indexes: global readers use global keys; tenant readers first constrain
-- organization/station arrays, then status and the descending keyset.
CREATE INDEX IF NOT EXISTS admin_ingest_scope_global_page_idx
  ON iot.admin_ingest_scope_projection(received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_global_status_page_idx
  ON iot.admin_ingest_scope_projection(status,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_org_page_idx
  ON iot.admin_ingest_scope_projection(organization_id,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_org_status_page_idx
  ON iot.admin_ingest_scope_projection(organization_id,status,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_station_page_idx
  ON iot.admin_ingest_scope_projection(station_id,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_station_status_page_idx
  ON iot.admin_ingest_scope_projection(station_id,status,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_org_station_status_page_idx
  ON iot.admin_ingest_scope_projection(
    organization_id,station_id,status,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS admin_ingest_scope_global_pending_idx
  ON iot.admin_ingest_scope_projection(
    (coalesce(next_attempt_at,received_at)),message_id)
  WHERE status IN ('RECEIVED','RETRY');
CREATE INDEX IF NOT EXISTS admin_ingest_scope_org_pending_idx
  ON iot.admin_ingest_scope_projection(
    organization_id,(coalesce(next_attempt_at,received_at)),message_id)
  WHERE status IN ('RECEIVED','RETRY');
CREATE INDEX IF NOT EXISTS admin_ingest_scope_station_pending_idx
  ON iot.admin_ingest_scope_projection(
    station_id,(coalesce(next_attempt_at,received_at)),message_id)
  WHERE status IN ('RECEIVED','RETRY');
CREATE INDEX IF NOT EXISTS admin_ingest_scope_global_processing_idx
  ON iot.admin_ingest_scope_projection(next_attempt_at,message_id)
  WHERE status='PROCESSING';
CREATE INDEX IF NOT EXISTS admin_ingest_scope_org_processing_idx
  ON iot.admin_ingest_scope_projection(organization_id,next_attempt_at,message_id)
  WHERE status='PROCESSING';
CREATE INDEX IF NOT EXISTS admin_ingest_scope_station_processing_idx
  ON iot.admin_ingest_scope_projection(station_id,next_attempt_at,message_id)
  WHERE status='PROCESSING';
CREATE INDEX IF NOT EXISTS admin_ingest_scope_global_processed_idx
  ON iot.admin_ingest_scope_projection(processed_at DESC,message_id DESC)
  WHERE status='PROCESSED' AND processed_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS admin_ingest_scope_org_processed_idx
  ON iot.admin_ingest_scope_projection(organization_id,processed_at DESC,message_id DESC)
  WHERE status='PROCESSED' AND processed_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS admin_ingest_scope_station_processed_idx
  ON iot.admin_ingest_scope_projection(station_id,processed_at DESC,message_id DESC)
  WHERE status='PROCESSED' AND processed_at IS NOT NULL;

ALTER TABLE iot.admin_ingest_scope_projection ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_ingest_scope_projection FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_ingest_scope_rebuild_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.admin_ingest_scope_rebuild_events FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS admin_ingest_projection_internal ON iot.admin_ingest_scope_projection;
DROP POLICY IF EXISTS admin_ingest_projection_backup ON iot.admin_ingest_scope_projection;
DROP POLICY IF EXISTS admin_ingest_projection_admin ON iot.admin_ingest_scope_projection;
CREATE POLICY admin_ingest_projection_internal ON iot.admin_ingest_scope_projection
  TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
CREATE POLICY admin_ingest_projection_backup ON iot.admin_ingest_scope_projection
  FOR SELECT TO huahai_backup USING(true);
CREATE POLICY admin_ingest_projection_admin ON iot.admin_ingest_scope_projection
  FOR SELECT TO huahai_admin_data_rpc_owner USING(
    (binding_state<>'UNBOUND' AND iam.capability_allows(organization_id,station_id))
    OR (binding_state='UNBOUND' AND iam.operations_actor_is_global_reader()));

DROP POLICY IF EXISTS admin_ingest_rebuild_internal ON iot.admin_ingest_scope_rebuild_events;
DROP POLICY IF EXISTS admin_ingest_rebuild_backup ON iot.admin_ingest_scope_rebuild_events;
CREATE POLICY admin_ingest_rebuild_internal ON iot.admin_ingest_scope_rebuild_events
  TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
CREATE POLICY admin_ingest_rebuild_backup ON iot.admin_ingest_scope_rebuild_events
  FOR SELECT TO huahai_backup USING(true);

CREATE OR REPLACE FUNCTION iot.sync_admin_ingest_scope_projection()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE gateway_value iot.gateways%ROWTYPE; DECLARE station_value iot.stations%ROWTYPE;
DECLARE bound BOOLEAN:=false; DECLARE state_value TEXT:='UNBOUND';
BEGIN
  SELECT * INTO gateway_value FROM iot.gateways gateway
    WHERE gateway.node_id=NEW.node_id;
  IF gateway_value.gateway_id IS NOT NULL THEN
    SELECT * INTO station_value FROM iot.stations station
      WHERE station.station_id=gateway_value.station_id;
    bound:=station_value.station_id IS NOT NULL AND
      (NEW.gateway_id=gateway_value.gateway_id OR gateway_value.created_at<=NEW.received_at);
  END IF;
  IF bound THEN state_value:=CASE WHEN TG_OP='INSERT' THEN 'BOUND_AT_INGEST'
    ELSE 'BACKFILLED_AT_INGEST' END; END IF;
  INSERT INTO iot.admin_ingest_scope_projection(message_id,trace_id,
    organization_id,station_id,gateway_id,station_code,gateway_code,node_id,
    metric_code,source_type,quality,time_source,status,attempts,received_at,
    next_attempt_at,processed_at,error_code,last_error_sha256,binding_state,
    binding_changed_at,updated_at)
  VALUES(NEW.message_id,NEW.trace_id,
    CASE WHEN bound THEN station_value.organization_id END,
    CASE WHEN bound THEN station_value.station_id END,
    CASE WHEN bound THEN gateway_value.gateway_id END,
    CASE WHEN bound THEN station_value.station_code END,
    CASE WHEN bound THEN gateway_value.gateway_code END,
    NEW.node_id,NEW.metric_code,NEW.source_type,NEW.quality,NEW.time_source,
    NEW.status,NEW.attempts,NEW.received_at,NEW.next_attempt_at,NEW.processed_at,
    admin_rpc.operations_safe_error_code(NEW.last_error),
    CASE WHEN NEW.last_error IS NULL THEN NULL ELSE
      encode(public.digest(NEW.last_error,'sha256'),'hex') END,
    state_value,now(),now())
  ON CONFLICT(message_id) DO UPDATE SET
    status=excluded.status,attempts=excluded.attempts,
    next_attempt_at=excluded.next_attempt_at,processed_at=excluded.processed_at,
    error_code=excluded.error_code,last_error_sha256=excluded.last_error_sha256,
    updated_at=now();
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iot.queue_admin_ingest_scope_rebuild()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
DECLARE old_org UUID; DECLARE new_org UUID;
BEGIN
  IF TG_OP='UPDATE' AND NEW.node_id IS NOT DISTINCT FROM OLD.node_id
    AND NEW.station_id IS NOT DISTINCT FROM OLD.station_id THEN RETURN NEW; END IF;
  IF TG_OP='UPDATE' THEN
    SELECT organization_id INTO old_org FROM iot.stations WHERE station_id=OLD.station_id;
    IF EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE node_id=OLD.node_id)
      THEN INSERT INTO iot.admin_ingest_scope_rebuild_events(node_id,event_reason,
        old_gateway_id,old_station_id,old_organization_id)
      VALUES(OLD.node_id,'GATEWAY_BINDING_CHANGED',OLD.gateway_id,OLD.station_id,old_org)
      ON CONFLICT(node_id) WHERE status='PENDING' DO NOTHING; END IF;
  END IF;
  SELECT organization_id INTO new_org FROM iot.stations WHERE station_id=NEW.station_id;
  IF EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE node_id=NEW.node_id)
    THEN INSERT INTO iot.admin_ingest_scope_rebuild_events(node_id,event_reason,
      new_gateway_id,new_station_id,new_organization_id)
    VALUES(NEW.node_id,CASE WHEN TG_OP='INSERT' THEN 'GATEWAY_BOUND_AFTER_INGEST'
      ELSE 'GATEWAY_BINDING_CHANGED' END,NEW.gateway_id,NEW.station_id,new_org)
    ON CONFLICT(node_id) WHERE status='PENDING' DO NOTHING; END IF;
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION iot.rebuild_admin_ingest_scope_projection(
  target_event UUID,release_actor TEXT,release_reason TEXT
) RETURNS BIGINT LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE event_value iot.admin_ingest_scope_rebuild_events%ROWTYPE;
DECLARE gateway_value iot.gateways%ROWTYPE; DECLARE station_value iot.stations%ROWTYPE;
DECLARE before_value CHAR(64); DECLARE after_value CHAR(64); DECLARE affected BIGINT;
BEGIN
  IF session_user IN ('huahai_admin_login','huahai_runtime')
    OR current_user<>'huahai_admin_rpc_owner'
    THEN RAISE EXCEPTION 'HUAI_REASON:RELEASE_PRINCIPAL_REQUIRED'; END IF;
  IF btrim(coalesce(release_actor,''))='' OR btrim(coalesce(release_reason,''))=''
    THEN RAISE EXCEPTION 'HUAI_REASON:REBUILD_EVIDENCE_REQUIRED'; END IF;
  SELECT * INTO event_value FROM iot.admin_ingest_scope_rebuild_events
    WHERE event_id=target_event FOR UPDATE;
  IF event_value.event_id IS NULL OR event_value.status<>'PENDING'
    THEN RAISE EXCEPTION 'HUAI_REASON:REBUILD_EVENT_NOT_PENDING'; END IF;
  SELECT * INTO gateway_value FROM iot.gateways WHERE node_id=event_value.node_id;
  IF gateway_value.gateway_id IS NOT NULL THEN SELECT * INTO station_value
    FROM iot.stations WHERE station_id=gateway_value.station_id; END IF;
  SELECT encode(public.digest(coalesce(string_agg(message_id::text||':'||
    coalesce(organization_id::text,'')||':'||coalesce(station_id::text,'')||':'||
    binding_version::text,',' ORDER BY message_id),'EMPTY'),'sha256'),'hex')
  INTO before_value FROM iot.admin_ingest_scope_projection
  WHERE node_id=event_value.node_id;
  UPDATE iot.admin_ingest_scope_projection SET
    organization_id=station_value.organization_id,station_id=station_value.station_id,
    gateway_id=gateway_value.gateway_id,station_code=station_value.station_code,
    gateway_code=gateway_value.gateway_code,
    binding_state=CASE WHEN gateway_value.gateway_id IS NULL THEN 'UNBOUND'
      ELSE 'REBUILT_AFTER_GATEWAY_CHANGE' END,
    binding_version=binding_version+1,binding_changed_at=now(),updated_at=now()
  WHERE node_id=event_value.node_id;
  GET DIAGNOSTICS affected=ROW_COUNT;
  SELECT encode(public.digest(coalesce(string_agg(message_id::text||':'||
    coalesce(organization_id::text,'')||':'||coalesce(station_id::text,'')||':'||
    binding_version::text,',' ORDER BY message_id),'EMPTY'),'sha256'),'hex')
  INTO after_value FROM iot.admin_ingest_scope_projection
  WHERE node_id=event_value.node_id;
  UPDATE iot.admin_ingest_scope_rebuild_events SET status='APPLIED',applied_at=now(),
    applied_by=release_actor,apply_reason=release_reason,affected_rows=affected,
    before_hash=before_value,after_hash=after_value,
    new_gateway_id=gateway_value.gateway_id,new_station_id=station_value.station_id,
    new_organization_id=station_value.organization_id
  WHERE event_id=target_event;
  INSERT INTO iot.audit_logs(actor_type,actor_id,action,object_type,object_id,
    before_hash,after_hash,context)
  VALUES('SYSTEM',release_actor,'INGEST_SCOPE_PROJECTION_REBUILT',
    'ingest_scope_projection',event_value.node_id,before_value,after_value,
    jsonb_build_object('event_id',target_event,'reason',release_reason,
      'affected_rows',affected));
  RETURN affected;
END
$$;

ALTER FUNCTION iot.sync_admin_ingest_scope_projection() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.queue_admin_ingest_scope_rebuild() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iot.rebuild_admin_ingest_scope_projection(UUID,TEXT,TEXT)
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iot.sync_admin_ingest_scope_projection(),
  iot.queue_admin_ingest_scope_rebuild(),
  iot.rebuild_admin_ingest_scope_projection(UUID,TEXT,TEXT)
FROM PUBLIC,huahai_admin_login,huahai_ingest,huahai_worker,huahai_ai,
  huahai_backup,huahai_admin_data_rpc_owner;
GRANT SELECT,INSERT,UPDATE ON TABLE iot.admin_ingest_scope_projection,
  iot.admin_ingest_scope_rebuild_events TO huahai_admin_rpc_owner;
GRANT SELECT ON TABLE iot.admin_ingest_scope_projection,
  iot.admin_ingest_scope_rebuild_events TO huahai_backup;
GRANT INSERT ON TABLE iot.audit_logs TO huahai_admin_rpc_owner;
GRANT USAGE,SELECT ON SEQUENCE iot.audit_logs_audit_id_seq TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.operations_safe_error_code(TEXT),
  public.digest(TEXT,TEXT) TO huahai_admin_rpc_owner;

LOCK TABLE iot.ingest_messages IN SHARE ROW EXCLUSIVE MODE;
INSERT INTO iot.admin_ingest_scope_projection(message_id,trace_id,
  organization_id,station_id,gateway_id,station_code,gateway_code,node_id,
  metric_code,source_type,quality,time_source,status,attempts,received_at,
  next_attempt_at,processed_at,error_code,last_error_sha256,binding_state,
  binding_changed_at,updated_at)
SELECT message.message_id,message.trace_id,
  CASE WHEN gateway.gateway_id IS NOT NULL AND
    (message.gateway_id=gateway.gateway_id OR gateway.created_at<=message.received_at)
    THEN station.organization_id END,
  CASE WHEN gateway.gateway_id IS NOT NULL AND
    (message.gateway_id=gateway.gateway_id OR gateway.created_at<=message.received_at)
    THEN station.station_id END,
  CASE WHEN gateway.gateway_id IS NOT NULL AND
    (message.gateway_id=gateway.gateway_id OR gateway.created_at<=message.received_at)
    THEN gateway.gateway_id END,
  CASE WHEN gateway.gateway_id IS NOT NULL AND
    (message.gateway_id=gateway.gateway_id OR gateway.created_at<=message.received_at)
    THEN station.station_code END,
  CASE WHEN gateway.gateway_id IS NOT NULL AND
    (message.gateway_id=gateway.gateway_id OR gateway.created_at<=message.received_at)
    THEN gateway.gateway_code END,
  message.node_id,message.metric_code,message.source_type,message.quality,
  message.time_source,message.status,message.attempts,message.received_at,
  message.next_attempt_at,message.processed_at,
  admin_rpc.operations_safe_error_code(message.last_error),
  CASE WHEN message.last_error IS NULL THEN NULL ELSE
    encode(public.digest(message.last_error,'sha256'),'hex') END,
  CASE WHEN gateway.gateway_id IS NOT NULL AND
    (message.gateway_id=gateway.gateway_id OR gateway.created_at<=message.received_at)
    THEN 'BACKFILLED_AT_INGEST' ELSE 'UNBOUND' END,now(),now()
FROM iot.ingest_messages message
LEFT JOIN iot.gateways gateway ON gateway.node_id=message.node_id
LEFT JOIN iot.stations station ON station.station_id=gateway.station_id
ON CONFLICT(message_id) DO UPDATE SET status=excluded.status,
  attempts=excluded.attempts,next_attempt_at=excluded.next_attempt_at,
  processed_at=excluded.processed_at,error_code=excluded.error_code,
  last_error_sha256=excluded.last_error_sha256,updated_at=now();

DROP TRIGGER IF EXISTS admin_ingest_scope_projection_sync ON iot.ingest_messages;
CREATE TRIGGER admin_ingest_scope_projection_sync AFTER INSERT OR UPDATE OF
  status,attempts,next_attempt_at,processed_at,last_error ON iot.ingest_messages
  FOR EACH ROW EXECUTE FUNCTION iot.sync_admin_ingest_scope_projection();
DROP TRIGGER IF EXISTS admin_ingest_scope_gateway_change ON iot.gateways;
CREATE TRIGGER admin_ingest_scope_gateway_change AFTER INSERT OR UPDATE OF node_id,station_id
  ON iot.gateways FOR EACH ROW EXECUTE FUNCTION iot.queue_admin_ingest_scope_rebuild();

GRANT SELECT ON TABLE iot.admin_ingest_scope_projection
  TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.page_ingest_messages(
  organization_filter UUID,station_filter UUID,status_filter TEXT,
  after_received_at TIMESTAMPTZ,after_message_id UUID,page_size INTEGER
) RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE result JSONB; DECLARE global_reader BOOLEAN;
DECLARE allowed_organizations UUID[]; DECLARE allowed_stations UUID[];
BEGIN
  actor:=iam.require_capability('telemetry.read');
  IF page_size<1 OR page_size>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF (after_received_at IS NULL)<>(after_message_id IS NULL)
    THEN RAISE EXCEPTION 'HUAI_REASON:CURSOR_INVALID'; END IF;
  IF status_filter IS NOT NULL AND status_filter NOT IN
    ('RECEIVED','PROCESSING','PROCESSED','RETRY','REJECTED','DEAD')
    THEN RAISE EXCEPTION 'HUAI_REASON:INGEST_STATUS_INVALID'; END IF;
  IF station_filter IS NOT NULL AND NOT EXISTS(SELECT 1 FROM iot.stations station
      WHERE station.station_id=station_filter
        AND (organization_filter IS NULL OR station.organization_id=organization_filter))
    THEN RAISE EXCEPTION 'HUAI_REASON:INGEST_SCOPE_INVALID'; END IF;
  IF (organization_filter IS NOT NULL OR station_filter IS NOT NULL)
    AND NOT iam.capability_allows(organization_filter,station_filter)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  global_reader:=iam.operations_actor_is_global_reader();
  IF NOT global_reader THEN
    SELECT coalesce(array_agg(scope.organization_id),'{}'::uuid[]) INTO allowed_organizations
    FROM iam.user_organization_scopes scope WHERE scope.user_id=actor
      AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now());
    SELECT coalesce(array_agg(scope.station_id),'{}'::uuid[]) INTO allowed_stations
    FROM iam.user_station_scopes scope WHERE scope.user_id=actor
      AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now());
  END IF;
  SELECT coalesce(jsonb_agg(row_value ORDER BY received_at_value DESC,message_id_value DESC),'[]'::jsonb)
  INTO result FROM (
    SELECT projection.received_at received_at_value,projection.message_id message_id_value,
      jsonb_build_object('message_id',projection.message_id,'trace_id',projection.trace_id,
        'organization_id',projection.organization_id,'station_id',projection.station_id,
        'station_code',projection.station_code,'gateway_id',projection.gateway_id,
        'gateway_code',projection.gateway_code,'node_id',projection.node_id,
        'metric_code',projection.metric_code,'source_type',projection.source_type,
        'quality',projection.quality,'time_source',projection.time_source,
        'status',projection.status,'attempts',projection.attempts,
        'received_at',projection.received_at,'next_attempt_at',projection.next_attempt_at,
        'processed_at',projection.processed_at,'error_code',projection.error_code,
        'last_error_sha256',projection.last_error_sha256,
        'scope_binding',projection.binding_state) row_value
    FROM iot.admin_ingest_scope_projection projection
    WHERE (organization_filter IS NULL OR projection.organization_id=organization_filter)
      AND (station_filter IS NULL OR projection.station_id=station_filter)
      AND (global_reader OR (projection.organization_id=ANY(allowed_organizations)
        AND (cardinality(allowed_stations)=0 OR projection.station_id=ANY(allowed_stations))))
      AND (status_filter IS NULL OR projection.status=status_filter)
      AND (after_received_at IS NULL OR
        (projection.received_at,projection.message_id)<(after_received_at,after_message_id))
    ORDER BY projection.received_at DESC,projection.message_id DESC
    LIMIT page_size+1
  ) page_rows;
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.page_ingest_messages(UUID,UUID,TEXT,TIMESTAMPTZ,UUID,INTEGER)
  OWNER TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.postgres_operations_health(checked_at TIMESTAMPTZ)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE global_reader BOOLEAN;
DECLARE allowed_organizations UUID[]; DECLARE allowed_stations UUID[];
DECLARE has_received BOOLEAN; DECLARE has_processing BOOLEAN; DECLARE has_retry BOOLEAN;
DECLARE has_dead BOOLEAN; DECLARE has_overdue BOOLEAN; DECLARE has_expired BOOLEAN;
DECLARE latest_processed TIMESTAMPTZ;
BEGIN
  actor:=iam.require_capability('system.read');
  IF checked_at IS NULL OR checked_at>now()+interval '1 minute'
    THEN RAISE EXCEPTION 'HUAI_REASON:HEALTH_CHECK_TIME_INVALID'; END IF;
  global_reader:=iam.operations_actor_is_global_reader();
  IF global_reader THEN
    SELECT EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE status='RECEIVED' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE status='PROCESSING' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE status='RETRY' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE status='DEAD' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE status IN ('RECEIVED','RETRY')
        AND coalesce(next_attempt_at,received_at)<checked_at-interval '5 minutes' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection WHERE status='PROCESSING'
        AND next_attempt_at IS NOT NULL AND next_attempt_at<checked_at LIMIT 1),
      (SELECT processed_at FROM iot.admin_ingest_scope_projection WHERE status='PROCESSED'
        AND processed_at IS NOT NULL ORDER BY processed_at DESC,message_id DESC LIMIT 1)
    INTO has_received,has_processing,has_retry,has_dead,has_overdue,has_expired,latest_processed;
  ELSE
    SELECT coalesce(array_agg(scope.organization_id),'{}'::uuid[]) INTO allowed_organizations
    FROM iam.user_organization_scopes scope WHERE scope.user_id=actor
      AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now());
    SELECT coalesce(array_agg(scope.station_id),'{}'::uuid[]) INTO allowed_stations
    FROM iam.user_station_scopes scope WHERE scope.user_id=actor
      AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now());
    SELECT EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status='RECEIVED' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status='PROCESSING' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status='RETRY' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status='DEAD' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status IN ('RECEIVED','RETRY')
          AND coalesce(next_attempt_at,received_at)<checked_at-interval '5 minutes' LIMIT 1),
      EXISTS(SELECT 1 FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status='PROCESSING' AND next_attempt_at IS NOT NULL
          AND next_attempt_at<checked_at LIMIT 1),
      (SELECT processed_at FROM iot.admin_ingest_scope_projection
        WHERE organization_id=ANY(allowed_organizations)
          AND (cardinality(allowed_stations)=0 OR station_id=ANY(allowed_stations))
          AND status='PROCESSED' AND processed_at IS NOT NULL
        ORDER BY processed_at DESC,message_id DESC LIMIT 1)
    INTO has_received,has_processing,has_retry,has_dead,has_overdue,has_expired,latest_processed;
  END IF;
  RETURN jsonb_build_object('postgresql','HEALTHY','worker_queue',jsonb_build_object(
      'has_received',has_received,'has_processing',has_processing,'has_retry',has_retry,
      'has_dead',has_dead,'has_overdue',has_overdue,'has_expired_lease',has_expired,
      'blocked',has_dead OR has_overdue OR has_expired,
      'latest_processed_at',latest_processed),'checked_at',checked_at);
END
$$;
ALTER FUNCTION admin_rpc.postgres_operations_health(TIMESTAMPTZ)
  OWNER TO huahai_admin_data_rpc_owner;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,
  applied_at,last_verified_at,details)
VALUES('014_admin_ingest_scope_projection',encode(public.digest(
  '014_admin_ingest_scope_projection:v1:2026-09-03','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('scope_projection',true,
    'incremental_sync',true,'explicit_tenant_filter',true,
    'gateway_rebuild_audited',true,'maximum_page_size',200,
    'retry',false,'outbox',false,'tdengine',false,'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',
  last_verified_at=excluded.last_verified_at,details=excluded.details
WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.ingest_scope_projection_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
  SELECT jsonb_build_object('projection_status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='014_admin_ingest_scope_projection'),
    'projection_checksum',(SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='014_admin_ingest_scope_projection'),
    'projection_force_rls',(SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
      WHERE oid='iot.admin_ingest_scope_projection'::regclass),
    'projection_index_count',(SELECT count(*) FROM pg_indexes WHERE schemaname='iot'
      AND indexname IN ('admin_ingest_scope_global_page_idx',
        'admin_ingest_scope_global_status_page_idx','admin_ingest_scope_org_page_idx',
        'admin_ingest_scope_org_status_page_idx','admin_ingest_scope_station_page_idx',
        'admin_ingest_scope_station_status_page_idx',
        'admin_ingest_scope_org_station_status_page_idx',
        'admin_ingest_scope_global_pending_idx','admin_ingest_scope_org_pending_idx',
        'admin_ingest_scope_station_pending_idx','admin_ingest_scope_global_processing_idx',
        'admin_ingest_scope_org_processing_idx','admin_ingest_scope_station_processing_idx',
        'admin_ingest_scope_global_processed_idx','admin_ingest_scope_org_processed_idx',
        'admin_ingest_scope_station_processed_idx')),
    'projection_sync_trigger',EXISTS(SELECT 1 FROM pg_trigger WHERE
      tgrelid='iot.ingest_messages'::regclass AND tgname='admin_ingest_scope_projection_sync'
      AND NOT tgisinternal),
    'gateway_rebuild_trigger',EXISTS(SELECT 1 FROM pg_trigger WHERE
      tgrelid='iot.gateways'::regclass AND tgname='admin_ingest_scope_gateway_change'
      AND NOT tgisinternal),
    'page_uses_projection',position('admin_ingest_scope_projection' IN pg_get_functiondef(
      'admin_rpc.page_ingest_messages(uuid,uuid,text,timestamp with time zone,uuid,integer)'::regprocedure))>0,
    'page_uses_base_messages',position('iot.ingest_messages' IN pg_get_functiondef(
      'admin_rpc.page_ingest_messages(uuid,uuid,text,timestamp with time zone,uuid,integer)'::regprocedure))>0,
    'health_uses_projection',position('admin_ingest_scope_projection' IN pg_get_functiondef(
      'admin_rpc.postgres_operations_health(timestamp with time zone)'::regprocedure))>0,
    'login_direct_projection_access',has_table_privilege('huahai_admin_login',
      'iot.admin_ingest_scope_projection','SELECT,INSERT,UPDATE,DELETE'),
    'public_projection_helpers',has_function_privilege('public',
      'iot.sync_admin_ingest_scope_projection()','EXECUTE') OR has_function_privilege('public',
      'iot.rebuild_admin_ingest_scope_projection(uuid,text,text)','EXECUTE'),
    'retry_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND procedure.proname LIKE '%ingest%retry%'),
    'outbox_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
      AND procedure.proname LIKE '%outbox%'))
$$;
ALTER FUNCTION admin_rpc.ingest_scope_projection_contract_status()
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.ingest_scope_projection_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.ingest_scope_projection_contract_status()
  TO huahai_admin_login;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='014_admin_ingest_scope_projection' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '014_admin_ingest_scope_projection:v1:2026-09-03','sha256'),'hex'))
    THEN RAISE EXCEPTION '014 projection checksum mismatch'; END IF;
  IF has_table_privilege('huahai_admin_login','iot.admin_ingest_scope_projection',
      'SELECT,INSERT,UPDATE,DELETE')
    OR has_function_privilege('public','iot.sync_admin_ingest_scope_projection()','EXECUTE')
    OR has_function_privilege('public',
      'iot.rebuild_admin_ingest_scope_projection(uuid,text,text)','EXECUTE')
    THEN RAISE EXCEPTION '014 projection least-privilege contract failed'; END IF;
END $$;

COMMIT;
