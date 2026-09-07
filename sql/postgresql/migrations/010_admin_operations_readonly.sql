\set ON_ERROR_STOP on

-- Phase 6 local operations visibility. This migration is deliberately read-only
-- at the browser boundary: it installs no retry, outbox, TDengine, backup,
-- restore, cleanup, dispatch, receipt, or emergency-control RPC.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '5min';

DO $$
DECLARE required_key TEXT; DECLARE required_checksum TEXT;
BEGIN
  FOR required_key, required_checksum IN VALUES
    ('004_admin_foundation',encode(public.digest(
      '004_admin_foundation:v4:2026-09-02-default-privilege-remediation','sha256'),'hex')),
    ('005_admin_rpc_rls',encode(public.digest(
      '005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation','sha256'),'hex')),
    ('006_admin_phase3_rpc',encode(public.digest(
      '006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment','sha256'),'hex')),
    ('007_admin_phase4_rpc',encode(public.digest(
      '007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination','sha256'),'hex')),
    ('008_admin_phase5_rpc',encode(public.digest(
      '008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export','sha256'),'hex'))
  LOOP
    IF NOT EXISTS (SELECT 1 FROM iam.schema_migrations
      WHERE migration_key=required_key AND status='APPLIED'
        AND contract_checksum=required_checksum) THEN
      RAISE EXCEPTION '010 requires exact APPLIED migration %',required_key;
    END IF;
  END LOOP;
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='009_admin_iam_management' AND status='APPLIED'
      AND contract_checksum IN (
        encode(public.digest(
          '009_admin_iam_management:v1:2026-09-03-user-role-management','sha256'),'hex'),
        encode(public.digest(
          '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex')
      )) THEN
    RAISE EXCEPTION '010 requires exact APPLIED migration 009_admin_iam_management v1 or v2';
  END IF;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Preserve the complete 009 action vocabulary and add only the reviewed
-- system health action. Ingest messages reuse telemetry:read; global rejection
-- evidence reuses audit:read.
CREATE OR REPLACE FUNCTION iam.permission_for_admin_action(target_action TEXT)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT CASE target_action
    WHEN 'iam.user.read' THEN 'iam:user:read'
    WHEN 'iam.user.create' THEN 'iam:user:create'
    WHEN 'iam.user.update' THEN 'iam:user:update'
    WHEN 'iam.role.read' THEN 'iam:role:read'
    WHEN 'iam.role.assign' THEN 'iam:role:assign'
    WHEN 'iam.scope.assign' THEN 'iam:scope:assign'
    WHEN 'iam.mfa.enroll' THEN 'iam:mfa:enroll'
    WHEN 'change_request.read' THEN 'change_request:read'
    WHEN 'organization.read' THEN 'organization:read'
    WHEN 'organization.create' THEN 'organization:update'
    WHEN 'organization.update' THEN 'organization:update'
    WHEN 'organization.transition' THEN 'organization:update'
    WHEN 'station.read' THEN 'station:read'
    WHEN 'station.create' THEN 'station:update'
    WHEN 'station.update' THEN 'station:update'
    WHEN 'station.transition' THEN 'station:update'
    WHEN 'gateway.read' THEN 'gateway:read'
    WHEN 'gateway.create' THEN 'gateway:update'
    WHEN 'gateway.update' THEN 'gateway:update'
    WHEN 'gateway.quarantine' THEN 'gateway:update'
    WHEN 'gateway.credential.register_hash' THEN 'gateway:credential:rotate'
    WHEN 'gateway.activate' THEN 'gateway:activate'
    WHEN 'gateway.revoke' THEN 'gateway:revoke'
    WHEN 'sensor.read' THEN 'sensor:read'
    WHEN 'sensor.create' THEN 'sensor:update'
    WHEN 'sensor.update' THEN 'sensor:update'
    WHEN 'sensor.transition' THEN 'sensor:update'
    WHEN 'sensor.calibrate' THEN 'sensor:calibrate'
    WHEN 'metric.read' THEN 'metric:read'
    WHEN 'metric.change' THEN 'metric:change'
    WHEN 'audit.read' THEN 'audit:read'
    WHEN 'audit.export' THEN 'audit:export'
    WHEN 'admin_job.read' THEN 'admin_job:read'
    WHEN 'system.read' THEN 'system:read'
    WHEN 'telemetry.read' THEN 'telemetry:read'
    WHEN 'telemetry.correct' THEN 'telemetry:correct'
    WHEN 'batch.read' THEN 'batch:read'
    WHEN 'batch.create' THEN 'batch:update'
    WHEN 'batch.update' THEN 'batch:update'
    WHEN 'batch.transition' THEN 'batch:update'
    WHEN 'batch.cancel' THEN 'batch:cancel'
    WHEN 'inspection.read' THEN 'inspection:read'
    WHEN 'inspection.create' THEN 'inspection:create'
    WHEN 'inspection.revise' THEN 'inspection:create'
    WHEN 'inspection.cancel' THEN 'inspection:create'
    WHEN 'inspection.attachment.register' THEN 'inspection:create'
    WHEN 'inspection.finalize' THEN 'inspection:finalize'
    WHEN 'alert.read' THEN 'alert:read'
    WHEN 'alert.ack' THEN 'alert:ack'
    WHEN 'alert.resolve' THEN 'alert:dispose'
    WHEN 'alert.suppress' THEN 'alert:dispose'
    WHEN 'advice.read' THEN 'advice:read'
    WHEN 'advice.review' THEN 'advice:review'
    WHEN 'feeding.read' THEN 'feeding:read'
    WHEN 'feeding.plan.create' THEN 'advice:create'
    WHEN 'feeding.plan.submit' THEN 'advice:create'
    WHEN 'feeding.plan.review' THEN 'feeding:review'
    WHEN 'feeding.command.prepare' THEN 'feeding:prepare'
    WHEN 'feeding.safety_lock.create' THEN 'feeding:safety_lock'
    WHEN 'feeding.safety_lock.release_request' THEN 'feeding:safety_release'
    WHEN 'feeding.safety_lock.release' THEN 'feeding:safety_release'
    ELSE NULL END
$$;

-- RLS helper for evidence with no trustworthy organization or station binding.
-- Only a current platform administrator or auditor capability may see it.
CREATE OR REPLACE FUNCTION iam.operations_actor_is_global_reader()
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS(
    SELECT 1 FROM iam.request_capabilities capability
    JOIN iam.user_roles binding ON binding.user_id=capability.actor_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE capability.backend_pid=pg_backend_pid()
      AND capability.transaction_id=txid_current()
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR')
      AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now())
  )
$$;
ALTER FUNCTION iam.operations_actor_is_global_reader() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.operations_actor_is_global_reader()
  FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.operations_actor_is_global_reader()
  TO huahai_admin_data_rpc_owner,huahai_ingest,huahai_worker,huahai_ai,huahai_backup;
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') THEN
    GRANT EXECUTE ON FUNCTION iam.operations_actor_is_global_reader() TO huahai_runtime;
  END IF;
END $$;

ALTER TABLE iot.ingest_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.ingest_messages FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.ingest_rejections ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.ingest_rejections FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS operations_ingest_messages_services ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_ingest_messages_admin ON iot.ingest_messages;
CREATE POLICY operations_ingest_messages_services ON iot.ingest_messages
  USING(current_user IN ('huahai_ingest','huahai_worker','huahai_ai','huahai_backup','huahai_runtime'))
  WITH CHECK(current_user IN ('huahai_ingest','huahai_worker','huahai_backup','huahai_runtime'));
CREATE POLICY operations_ingest_messages_admin ON iot.ingest_messages FOR SELECT
  USING(current_user='huahai_admin_data_rpc_owner' AND (
    EXISTS(SELECT 1 FROM iot.gateways gateway JOIN iot.stations station
      ON station.station_id=gateway.station_id
      WHERE gateway.node_id=ingest_messages.node_id
        AND iam.capability_allows(station.organization_id,station.station_id))
    OR (NOT EXISTS(SELECT 1 FROM iot.gateways gateway
          WHERE gateway.node_id=ingest_messages.node_id)
        AND iam.operations_actor_is_global_reader())
  ));

DROP POLICY IF EXISTS operations_ingest_rejections_insert ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_ingest_rejections_backup ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_ingest_rejections_admin ON iot.ingest_rejections;
CREATE POLICY operations_ingest_rejections_insert ON iot.ingest_rejections FOR INSERT
  WITH CHECK(current_user IN ('huahai_ingest','huahai_runtime'));
CREATE POLICY operations_ingest_rejections_backup ON iot.ingest_rejections FOR SELECT
  USING(current_user='huahai_backup');
CREATE POLICY operations_ingest_rejections_admin ON iot.ingest_rejections FOR SELECT
  USING(current_user='huahai_admin_data_rpc_owner'
    AND iam.operations_actor_is_global_reader());

CREATE OR REPLACE FUNCTION admin_rpc.operations_safe_error_code(last_error_value TEXT)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT CASE
    WHEN last_error_value IS NULL OR btrim(last_error_value)='' THEN NULL
    WHEN last_error_value ILIKE '%tdengine%' THEN 'TDENGINE_WRITE_FAILED'
    WHEN last_error_value ILIKE '%calibration%' THEN 'CALIBRATION_INVALID'
    WHEN last_error_value ILIKE '%metadata%' OR last_error_value ILIKE '%resolv%'
      THEN 'METADATA_RESOLUTION_FAILED'
    WHEN last_error_value ILIKE '%protocol%' OR last_error_value ILIKE '%payload%'
      THEN 'PAYLOAD_VALIDATION_FAILED'
    ELSE 'WORKER_PROCESSING_FAILED' END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_ingest_messages(
  organization_filter UUID,station_filter UUID,status_filter TEXT,
  after_received_at TIMESTAMPTZ,after_message_id UUID,page_size INTEGER
) RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE result JSONB;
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
  SELECT coalesce(jsonb_agg(row_value ORDER BY received_at_value DESC,message_id_value DESC),'[]'::jsonb)
  INTO result FROM (
    SELECT message.received_at received_at_value,message.message_id message_id_value,
      jsonb_build_object(
        'message_id',message.message_id,'trace_id',message.trace_id,
        'organization_id',station.organization_id,'station_id',station.station_id,
        'station_code',station.station_code,'gateway_id',gateway.gateway_id,
        'gateway_code',gateway.gateway_code,'node_id',message.node_id,
        'metric_code',message.metric_code,'source_type',message.source_type,
        'quality',message.quality,'time_source',message.time_source,
        'status',message.status,'attempts',message.attempts,
        'received_at',message.received_at,'next_attempt_at',message.next_attempt_at,
        'processed_at',message.processed_at,
        'error_code',admin_rpc.operations_safe_error_code(message.last_error),
        'last_error_sha256',CASE WHEN message.last_error IS NULL THEN NULL ELSE
          encode(public.digest(message.last_error,'sha256'),'hex') END,
        'scope_binding',CASE WHEN gateway.gateway_id IS NULL THEN 'UNBOUND' ELSE 'BOUND' END
      ) row_value
    FROM iot.ingest_messages message
    LEFT JOIN iot.gateways gateway ON gateway.node_id=message.node_id
    LEFT JOIN iot.stations station ON station.station_id=gateway.station_id
    WHERE (organization_filter IS NULL OR station.organization_id=organization_filter)
      AND (station_filter IS NULL OR station.station_id=station_filter)
      AND (status_filter IS NULL OR message.status=status_filter)
      AND (after_received_at IS NULL OR
        (message.received_at,message.message_id)<(after_received_at,after_message_id))
    ORDER BY message.received_at DESC,message.message_id DESC
    LIMIT page_size+1
  ) page_rows;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.page_ingest_rejections(
  reason_filter TEXT,after_last_seen_at TIMESTAMPTZ,
  after_reason_code TEXT,page_size INTEGER
) RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE result JSONB;
BEGIN
  actor:=iam.require_capability('audit.read');
  IF NOT iam.operations_actor_is_global_reader()
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  IF page_size<1 OR page_size>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF (after_last_seen_at IS NULL)<>(after_reason_code IS NULL)
    THEN RAISE EXCEPTION 'HUAI_REASON:CURSOR_INVALID'; END IF;
  SELECT coalesce(jsonb_agg(row_value ORDER BY last_seen_value DESC,reason_value),'[]'::jsonb)
  INTO result FROM (
    SELECT grouped.last_seen_at last_seen_value,grouped.reason_code reason_value,
      jsonb_build_object('reason_code',grouped.reason_code,
        'rejection_count',grouped.rejection_count,
        'first_seen_at',grouped.first_seen_at,'last_seen_at',grouped.last_seen_at,
        'sample_descriptor',grouped.sample_descriptor,
        'invalid_descriptor_count',grouped.invalid_descriptor_count) row_value
    FROM (
      SELECT rejection.reason_code,count(*) rejection_count,
        min(rejection.created_at) first_seen_at,max(rejection.created_at) last_seen_at,
        min(rejection.safe_excerpt) FILTER(WHERE rejection.safe_excerpt ~
          '^sha256=[0-9a-f]{64} bytes=[0-9]+$') sample_descriptor,
        count(*) FILTER(WHERE rejection.safe_excerpt IS NOT NULL AND rejection.safe_excerpt !~
          '^sha256=[0-9a-f]{64} bytes=[0-9]+$') invalid_descriptor_count
      FROM iot.ingest_rejections rejection
      WHERE (reason_filter IS NULL OR rejection.reason_code=reason_filter)
      GROUP BY rejection.reason_code
    ) grouped
    WHERE after_last_seen_at IS NULL
      OR grouped.last_seen_at<after_last_seen_at
      OR (grouped.last_seen_at=after_last_seen_at AND grouped.reason_code>after_reason_code)
    ORDER BY grouped.last_seen_at DESC,grouped.reason_code
    LIMIT page_size+1
  ) page_rows;
  RETURN result;
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.postgres_operations_health(checked_at TIMESTAMPTZ)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE queue_value JSONB;
BEGIN
  actor:=iam.require_capability('system.read');
  IF checked_at IS NULL OR checked_at>now()+interval '1 minute'
    THEN RAISE EXCEPTION 'HUAI_REASON:HEALTH_CHECK_TIME_INVALID'; END IF;
  SELECT jsonb_build_object(
    'received_count',count(*) FILTER(WHERE status='RECEIVED'),
    'processing_count',count(*) FILTER(WHERE status='PROCESSING'),
    'retry_count',count(*) FILTER(WHERE status='RETRY'),
    'dead_count',count(*) FILTER(WHERE status='DEAD'),
    'overdue_count',count(*) FILTER(WHERE status IN ('RECEIVED','RETRY')
      AND coalesce(next_attempt_at,received_at)<checked_at-interval '5 minutes'),
    'expired_lease_count',count(*) FILTER(WHERE status='PROCESSING'
      AND next_attempt_at IS NOT NULL AND next_attempt_at<checked_at),
    'blocked_count',count(*) FILTER(WHERE status='DEAD' OR
      (status IN ('RECEIVED','RETRY') AND coalesce(next_attempt_at,received_at)<checked_at-interval '5 minutes') OR
      (status='PROCESSING' AND next_attempt_at IS NOT NULL AND next_attempt_at<checked_at)),
    'latest_processed_at',max(processed_at)
  ) INTO queue_value FROM iot.ingest_messages;
  RETURN jsonb_build_object('postgresql','HEALTHY','worker_queue',queue_value,
    'checked_at',checked_at);
END
$$;

ALTER FUNCTION admin_rpc.operations_safe_error_code(TEXT) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.page_ingest_messages(UUID,UUID,TEXT,TIMESTAMPTZ,UUID,INTEGER)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.page_ingest_rejections(TEXT,TIMESTAMPTZ,TEXT,INTEGER)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.postgres_operations_health(TIMESTAMPTZ)
  OWNER TO huahai_admin_data_rpc_owner;

GRANT SELECT ON TABLE iot.ingest_messages,iot.ingest_rejections
  TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION public.digest(TEXT,TEXT) TO huahai_admin_data_rpc_owner;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION admin_rpc.operations_safe_error_code(TEXT)
  FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.page_ingest_messages(UUID,UUID,TEXT,TIMESTAMPTZ,UUID,INTEGER),
  admin_rpc.page_ingest_rejections(TEXT,TIMESTAMPTZ,TEXT,INTEGER),
  admin_rpc.postgres_operations_health(TIMESTAMPTZ)
TO huahai_admin_login;

ALTER DEFAULT PRIVILEGES IN SCHEMA admin_rpc REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('010_admin_operations_readonly',encode(public.digest(
  '010_admin_operations_readonly:v1:2026-09-03','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('ingest_messages_read',true,
    'ingest_rejections_read',true,'system_health',true,'maximum_page_size',200,
    'retry',false,'outbox',false,'tdengine',false,'backup_restore_execution',false,
    'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.operations_readonly_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
  SELECT jsonb_build_object(
    'operations_status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='010_admin_operations_readonly'),
    'operations_checksum',(SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='010_admin_operations_readonly'),
    'force_rls_table_count',(SELECT count(*) FROM pg_class relation
      WHERE relation.oid IN ('iot.ingest_messages'::regclass,'iot.ingest_rejections'::regclass)
        AND relation.relrowsecurity AND relation.relforcerowsecurity),
    'maximum_page_size',200,
    'login_direct_table_access',has_table_privilege('huahai_admin_login',
      'iot.ingest_messages','SELECT,INSERT,UPDATE,DELETE') OR
      has_table_privilege('huahai_admin_login','iot.ingest_rejections','SELECT,INSERT,UPDATE,DELETE'),
    'public_operations_execute',EXISTS(SELECT 1 FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname IN
        ('page_ingest_messages','page_ingest_rejections','postgres_operations_health')
        AND has_function_privilege('public',procedure.oid,'EXECUTE')),
    'operations_action_mapping_complete',
      iam.permission_for_admin_action('telemetry.read')='telemetry:read'
      AND iam.permission_for_admin_action('audit.read')='audit:read'
      AND iam.permission_for_admin_action('system.read')='system:read',
    'retry_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
        AND procedure.proname LIKE '%ingest%retry%'),
    'outbox_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
        AND procedure.proname LIKE '%outbox%'),
    'tdengine_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
        AND procedure.proname LIKE '%tdengine%'))
$$;
ALTER FUNCTION admin_rpc.operations_readonly_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.operations_readonly_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.operations_readonly_contract_status() TO huahai_admin_login;

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='010_admin_operations_readonly' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '010_admin_operations_readonly:v1:2026-09-03','sha256'),'hex'))
    THEN RAISE EXCEPTION '010 operations checksum mismatch'; END IF;
  IF has_table_privilege('huahai_admin_login','iot.ingest_messages','SELECT,INSERT,UPDATE,DELETE')
    OR has_table_privilege('huahai_admin_login','iot.ingest_rejections','SELECT,INSERT,UPDATE,DELETE')
    THEN RAISE EXCEPTION 'admin LOGIN received forbidden operations table access'; END IF;
  IF has_function_privilege('public','iam.operations_actor_is_global_reader()','EXECUTE')
    OR has_function_privilege('huahai_admin_login','iam.operations_actor_is_global_reader()','EXECUTE')
    THEN RAISE EXCEPTION 'operations role helper must remain internal'; END IF;
  IF (SELECT count(*) FROM pg_class relation WHERE relation.oid IN
      ('iot.ingest_messages'::regclass,'iot.ingest_rejections'::regclass)
      AND relation.relrowsecurity AND relation.relforcerowsecurity)<>2
    THEN RAISE EXCEPTION 'operations evidence tables must use FORCE RLS'; END IF;
  IF EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
    ON namespace.oid=procedure.pronamespace WHERE namespace.nspname IN ('iam','admin_rpc')
      AND procedure.prosecdef AND position('search_path=' IN replace(
        array_to_string(procedure.proconfig,','),' ',''))=0)
    THEN RAISE EXCEPTION 'operations SECURITY DEFINER function lacks fixed search_path'; END IF;
END $$;

COMMIT;
