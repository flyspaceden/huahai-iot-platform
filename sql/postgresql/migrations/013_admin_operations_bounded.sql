\set ON_ERROR_STOP on

-- Remediate the reviewed 010 RLS-policy targeting and bounded-scan findings.
-- Existing ingress/rejection facts remain immutable. No retry, outbox,
-- TDengine, cleanup, backup/restore, or device-write RPC is introduced.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='10min';

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='010_admin_operations_readonly' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '010_admin_operations_readonly:v1:2026-09-03','sha256'),'hex'))
    OR NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='011_admin_mfa_lifecycle' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '011_admin_mfa_lifecycle:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '013 requires exact APPLIED 010v1 and 011v1'; END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='013_admin_operations_bounded'
      AND contract_checksum<>encode(public.digest(
        '013_admin_operations_bounded:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '013_admin_operations_bounded checksum mismatch'; END IF;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- Bounded message page and health probes.
CREATE INDEX IF NOT EXISTS ingest_messages_ops_received_page_idx
  ON iot.ingest_messages(received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS ingest_messages_ops_status_page_idx
  ON iot.ingest_messages(status,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS ingest_messages_ops_node_page_idx
  ON iot.ingest_messages(node_id,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS ingest_messages_ops_node_status_page_idx
  ON iot.ingest_messages(node_id,status,received_at DESC,message_id DESC);
CREATE INDEX IF NOT EXISTS ingest_messages_ops_pending_due_idx
  ON iot.ingest_messages((coalesce(next_attempt_at,received_at)),message_id)
  WHERE status IN ('RECEIVED','RETRY');
CREATE INDEX IF NOT EXISTS ingest_messages_ops_processing_lease_idx
  ON iot.ingest_messages(next_attempt_at,message_id)
  WHERE status='PROCESSING';
CREATE INDEX IF NOT EXISTS ingest_messages_ops_processed_latest_idx
  ON iot.ingest_messages(processed_at DESC,message_id DESC)
  WHERE status='PROCESSED' AND processed_at IS NOT NULL;

-- Incremental rejection roll-up. Base rejection evidence remains append-only;
-- the mutable summary is rebuilt idempotently from that evidence on rerun.
CREATE TABLE IF NOT EXISTS iot.ingest_rejection_summary(
  reason_code VARCHAR(64) PRIMARY KEY,
  rejection_count BIGINT NOT NULL CHECK(rejection_count>0),
  first_seen_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  sample_descriptor TEXT CHECK(sample_descriptor IS NULL OR
    sample_descriptor ~ '^sha256=[0-9a-f]{64} bytes=[0-9]+$'),
  invalid_descriptor_count BIGINT NOT NULL DEFAULT 0
    CHECK(invalid_descriptor_count>=0 AND invalid_descriptor_count<=rejection_count),
  CHECK(last_seen_at>=first_seen_at)
);
ALTER TABLE iot.ingest_rejection_summary OWNER TO huahai_schema_owner;
CREATE INDEX IF NOT EXISTS ingest_rejection_summary_ops_page_idx
  ON iot.ingest_rejection_summary(last_seen_at DESC,reason_code);

ALTER TABLE iot.ingest_rejection_summary ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.ingest_rejection_summary FORCE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION iot.update_ingest_rejection_summary()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
DECLARE safe_value TEXT; DECLARE invalid_increment BIGINT;
BEGIN
  safe_value:=CASE WHEN NEW.safe_excerpt ~ '^sha256=[0-9a-f]{64} bytes=[0-9]+$'
    THEN NEW.safe_excerpt ELSE NULL END;
  invalid_increment:=CASE WHEN NEW.safe_excerpt IS NOT NULL AND safe_value IS NULL
    THEN 1 ELSE 0 END;
  INSERT INTO iot.ingest_rejection_summary(reason_code,rejection_count,
    first_seen_at,last_seen_at,sample_descriptor,invalid_descriptor_count)
  VALUES(NEW.reason_code,1,NEW.created_at,NEW.created_at,safe_value,invalid_increment)
  ON CONFLICT(reason_code) DO UPDATE SET
    rejection_count=iot.ingest_rejection_summary.rejection_count+1,
    first_seen_at=least(iot.ingest_rejection_summary.first_seen_at,excluded.first_seen_at),
    last_seen_at=greatest(iot.ingest_rejection_summary.last_seen_at,excluded.last_seen_at),
    sample_descriptor=CASE
      WHEN iot.ingest_rejection_summary.sample_descriptor IS NULL
        THEN excluded.sample_descriptor
      WHEN excluded.sample_descriptor IS NULL
        THEN iot.ingest_rejection_summary.sample_descriptor
      ELSE least(iot.ingest_rejection_summary.sample_descriptor,excluded.sample_descriptor) END,
    invalid_descriptor_count=
      iot.ingest_rejection_summary.invalid_descriptor_count+excluded.invalid_descriptor_count;
  RETURN NEW;
END
$$;
ALTER FUNCTION iot.update_ingest_rejection_summary() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iot.update_ingest_rejection_summary() FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE ON TABLE iot.ingest_rejection_summary TO huahai_admin_rpc_owner;

LOCK TABLE iot.ingest_rejections IN SHARE ROW EXCLUSIVE MODE;
INSERT INTO iot.ingest_rejection_summary(reason_code,rejection_count,
  first_seen_at,last_seen_at,sample_descriptor,invalid_descriptor_count)
SELECT rejection.reason_code,count(*),min(rejection.created_at),max(rejection.created_at),
  min(rejection.safe_excerpt) FILTER(WHERE rejection.safe_excerpt ~
    '^sha256=[0-9a-f]{64} bytes=[0-9]+$'),
  count(*) FILTER(WHERE rejection.safe_excerpt IS NOT NULL AND rejection.safe_excerpt !~
    '^sha256=[0-9a-f]{64} bytes=[0-9]+$')
FROM iot.ingest_rejections rejection GROUP BY rejection.reason_code
ON CONFLICT(reason_code) DO UPDATE SET
  rejection_count=excluded.rejection_count,
  first_seen_at=excluded.first_seen_at,
  last_seen_at=excluded.last_seen_at,
  sample_descriptor=excluded.sample_descriptor,
  invalid_descriptor_count=excluded.invalid_descriptor_count;
DROP TRIGGER IF EXISTS ingest_rejections_summary_after_insert ON iot.ingest_rejections;
CREATE TRIGGER ingest_rejections_summary_after_insert
  AFTER INSERT ON iot.ingest_rejections
  FOR EACH ROW EXECUTE FUNCTION iot.update_ingest_rejection_summary();

-- Replace 010's role-conditional PUBLIC policies with explicit TO-role
-- policies. Service roles never evaluate the admin gateway/station predicate.
DROP POLICY IF EXISTS operations_ingest_messages_services ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_ingest_messages_admin ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_ingest_select ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_ingest_insert ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_worker_select ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_worker_update ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_ai_select ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_backup_select ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_runtime ON iot.ingest_messages;
DROP POLICY IF EXISTS operations_bounded_messages_admin_select ON iot.ingest_messages;
CREATE POLICY operations_bounded_messages_ingest_select ON iot.ingest_messages
  FOR SELECT TO huahai_ingest USING(true);
CREATE POLICY operations_bounded_messages_ingest_insert ON iot.ingest_messages
  FOR INSERT TO huahai_ingest WITH CHECK(true);
CREATE POLICY operations_bounded_messages_worker_select ON iot.ingest_messages
  FOR SELECT TO huahai_worker USING(true);
CREATE POLICY operations_bounded_messages_worker_update ON iot.ingest_messages
  FOR UPDATE TO huahai_worker USING(true) WITH CHECK(true);
CREATE POLICY operations_bounded_messages_ai_select ON iot.ingest_messages
  FOR SELECT TO huahai_ai USING(true);
CREATE POLICY operations_bounded_messages_backup_select ON iot.ingest_messages
  FOR SELECT TO huahai_backup USING(true);
CREATE POLICY operations_bounded_messages_admin_select ON iot.ingest_messages
  FOR SELECT TO huahai_admin_data_rpc_owner USING(
    EXISTS(SELECT 1 FROM iot.gateways gateway JOIN iot.stations station
      ON station.station_id=gateway.station_id
      WHERE gateway.node_id=ingest_messages.node_id
        AND iam.capability_allows(station.organization_id,station.station_id))
    OR (NOT EXISTS(SELECT 1 FROM iot.gateways gateway
          WHERE gateway.node_id=ingest_messages.node_id)
        AND iam.operations_actor_is_global_reader()));
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') THEN
    EXECUTE 'CREATE POLICY operations_bounded_messages_runtime ON iot.ingest_messages '
      'TO huahai_runtime USING(true) WITH CHECK(true)';
  END IF;
END $$;

DROP POLICY IF EXISTS operations_ingest_rejections_insert ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_ingest_rejections_backup ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_ingest_rejections_admin ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_bounded_rejections_ingest_insert ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_bounded_rejections_backup_select ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_bounded_rejections_runtime_insert ON iot.ingest_rejections;
DROP POLICY IF EXISTS operations_bounded_rejections_admin_select ON iot.ingest_rejections;
CREATE POLICY operations_bounded_rejections_ingest_insert ON iot.ingest_rejections
  FOR INSERT TO huahai_ingest WITH CHECK(true);
CREATE POLICY operations_bounded_rejections_backup_select ON iot.ingest_rejections
  FOR SELECT TO huahai_backup USING(true);
CREATE POLICY operations_bounded_rejections_admin_select ON iot.ingest_rejections
  FOR SELECT TO huahai_admin_data_rpc_owner USING(iam.operations_actor_is_global_reader());
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') THEN
    EXECUTE 'CREATE POLICY operations_bounded_rejections_runtime_insert ON iot.ingest_rejections '
      'FOR INSERT TO huahai_runtime WITH CHECK(true)';
  END IF;
END $$;

DROP POLICY IF EXISTS operations_bounded_summary_owner ON iot.ingest_rejection_summary;
DROP POLICY IF EXISTS operations_bounded_summary_backup ON iot.ingest_rejection_summary;
DROP POLICY IF EXISTS operations_bounded_summary_admin ON iot.ingest_rejection_summary;
CREATE POLICY operations_bounded_summary_owner ON iot.ingest_rejection_summary
  TO huahai_admin_rpc_owner USING(true) WITH CHECK(true);
CREATE POLICY operations_bounded_summary_backup ON iot.ingest_rejection_summary
  FOR SELECT TO huahai_backup USING(true);
CREATE POLICY operations_bounded_summary_admin ON iot.ingest_rejection_summary
  FOR SELECT TO huahai_admin_data_rpc_owner USING(iam.operations_actor_is_global_reader());

REVOKE EXECUTE ON FUNCTION iam.operations_actor_is_global_reader()
  FROM huahai_ingest,huahai_worker,huahai_ai,huahai_backup;
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') THEN
    REVOKE EXECUTE ON FUNCTION iam.operations_actor_is_global_reader() FROM huahai_runtime;
  END IF;
END $$;
GRANT EXECUTE ON FUNCTION iam.operations_actor_is_global_reader()
  TO huahai_admin_data_rpc_owner;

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
    SELECT summary.last_seen_at last_seen_value,summary.reason_code reason_value,
      jsonb_build_object('reason_code',summary.reason_code,
        'rejection_count',summary.rejection_count,
        'first_seen_at',summary.first_seen_at,'last_seen_at',summary.last_seen_at,
        'sample_descriptor',summary.sample_descriptor,
        'invalid_descriptor_count',summary.invalid_descriptor_count) row_value
    FROM iot.ingest_rejection_summary summary
    WHERE (reason_filter IS NULL OR summary.reason_code=reason_filter)
      AND (after_last_seen_at IS NULL
        OR summary.last_seen_at<after_last_seen_at
        OR (summary.last_seen_at=after_last_seen_at AND summary.reason_code>after_reason_code))
    ORDER BY summary.last_seen_at DESC,summary.reason_code
    LIMIT page_size+1
  ) page_rows;
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.page_ingest_rejections(TEXT,TIMESTAMPTZ,TEXT,INTEGER)
  OWNER TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.postgres_operations_health(checked_at TIMESTAMPTZ)
RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE has_received BOOLEAN; DECLARE has_processing BOOLEAN;
DECLARE has_retry BOOLEAN; DECLARE has_dead BOOLEAN; DECLARE has_overdue BOOLEAN;
DECLARE has_expired_lease BOOLEAN; DECLARE latest_processed TIMESTAMPTZ;
BEGIN
  actor:=iam.require_capability('system.read');
  IF checked_at IS NULL OR checked_at>now()+interval '1 minute'
    THEN RAISE EXCEPTION 'HUAI_REASON:HEALTH_CHECK_TIME_INVALID'; END IF;
  SELECT EXISTS(SELECT 1 FROM iot.ingest_messages WHERE status='RECEIVED' LIMIT 1),
    EXISTS(SELECT 1 FROM iot.ingest_messages WHERE status='PROCESSING' LIMIT 1),
    EXISTS(SELECT 1 FROM iot.ingest_messages WHERE status='RETRY' LIMIT 1),
    EXISTS(SELECT 1 FROM iot.ingest_messages WHERE status='DEAD' LIMIT 1),
    EXISTS(SELECT 1 FROM iot.ingest_messages WHERE status IN ('RECEIVED','RETRY')
      AND coalesce(next_attempt_at,received_at)<checked_at-interval '5 minutes' LIMIT 1),
    EXISTS(SELECT 1 FROM iot.ingest_messages WHERE status='PROCESSING'
      AND next_attempt_at IS NOT NULL AND next_attempt_at<checked_at LIMIT 1),
    (SELECT processed_at FROM iot.ingest_messages WHERE status='PROCESSED'
      AND processed_at IS NOT NULL ORDER BY processed_at DESC,message_id DESC LIMIT 1)
  INTO has_received,has_processing,has_retry,has_dead,has_overdue,
    has_expired_lease,latest_processed;
  RETURN jsonb_build_object('postgresql','HEALTHY','worker_queue',jsonb_build_object(
      'has_received',has_received,'has_processing',has_processing,'has_retry',has_retry,
      'has_dead',has_dead,'has_overdue',has_overdue,
      'has_expired_lease',has_expired_lease,
      'blocked',has_dead OR has_overdue OR has_expired_lease,
      'latest_processed_at',latest_processed),
    'checked_at',checked_at);
END
$$;
ALTER FUNCTION admin_rpc.postgres_operations_health(TIMESTAMPTZ)
  OWNER TO huahai_admin_data_rpc_owner;

GRANT SELECT ON TABLE iot.ingest_rejection_summary
  TO huahai_admin_data_rpc_owner,huahai_backup;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION iot.update_ingest_rejection_summary()
  FROM PUBLIC,huahai_admin_login,huahai_ingest,huahai_worker,huahai_ai,huahai_backup;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,
  applied_at,last_verified_at,details)
VALUES('013_admin_operations_bounded',encode(public.digest(
  '013_admin_operations_bounded:v1:2026-09-03','sha256'),'hex'),
  'APPLIED',now(),now(),jsonb_build_object('targeted_rls_policies',true,
    'incremental_rejection_summary',true,'bounded_message_indexes',true,
    'bounded_health_indicators',true,'maximum_page_size',200,
    'retry',false,'outbox',false,'tdengine',false,
    'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',
  last_verified_at=excluded.last_verified_at,details=excluded.details
WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.operations_bounded_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,iot AS $$
  SELECT jsonb_build_object(
    'bounded_status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='013_admin_operations_bounded'),
    'bounded_checksum',(SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='013_admin_operations_bounded'),
    'force_rls_table_count',(SELECT count(*) FROM pg_class relation WHERE relation.oid IN
      ('iot.ingest_messages'::regclass,'iot.ingest_rejections'::regclass,
        'iot.ingest_rejection_summary'::regclass)
      AND relation.relrowsecurity AND relation.relforcerowsecurity),
    'required_index_count',(SELECT count(*) FROM pg_indexes WHERE schemaname='iot'
      AND indexname IN ('ingest_messages_ops_received_page_idx',
        'ingest_messages_ops_status_page_idx','ingest_messages_ops_node_page_idx',
        'ingest_messages_ops_node_status_page_idx','ingest_messages_ops_pending_due_idx',
        'ingest_messages_ops_processing_lease_idx',
        'ingest_messages_ops_processed_latest_idx',
        'ingest_rejection_summary_ops_page_idx')),
    'untargeted_operations_policy_present',EXISTS(SELECT 1 FROM pg_policy policy
      WHERE policy.polrelid IN ('iot.ingest_messages'::regclass,
        'iot.ingest_rejections'::regclass,'iot.ingest_rejection_summary'::regclass)
        AND 0=ANY(policy.polroles)),
    'admin_policies_target_data_owner',(SELECT count(*)=3 AND bool_and(
        policy.polroles=ARRAY[(SELECT oid FROM pg_roles
          WHERE rolname='huahai_admin_data_rpc_owner')]::oid[])
      FROM pg_policy policy WHERE policy.polname IN
        ('operations_bounded_messages_admin_select',
          'operations_bounded_rejections_admin_select',
          'operations_bounded_summary_admin')),
    'ai_policy_isolated',(SELECT policy.polroles=ARRAY[(SELECT oid FROM pg_roles
          WHERE rolname='huahai_ai')]::oid[]
        AND pg_get_expr(policy.polqual,policy.polrelid)='true'::text
      FROM pg_policy policy WHERE policy.polname='operations_bounded_messages_ai_select'),
    'service_helper_execute',has_function_privilege('huahai_ingest',
        'iam.operations_actor_is_global_reader()','EXECUTE')
      OR has_function_privilege('huahai_worker',
        'iam.operations_actor_is_global_reader()','EXECUTE')
      OR has_function_privilege('huahai_ai',
        'iam.operations_actor_is_global_reader()','EXECUTE')
      OR has_function_privilege('huahai_backup',
        'iam.operations_actor_is_global_reader()','EXECUTE'),
    'runtime_policies_present',NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime')
      OR (SELECT count(*)=2 FROM pg_policy policy WHERE policy.polname IN
        ('operations_bounded_messages_runtime','operations_bounded_rejections_runtime_insert')
        AND policy.polroles=ARRAY[(SELECT oid FROM pg_roles
          WHERE rolname='huahai_runtime')]::oid[]),
    'summary_trigger_present',EXISTS(SELECT 1 FROM pg_trigger trigger_value
      WHERE trigger_value.tgrelid='iot.ingest_rejections'::regclass
        AND trigger_value.tgname='ingest_rejections_summary_after_insert'
        AND NOT trigger_value.tgisinternal),
    'rejection_page_uses_summary',position('ingest_rejection_summary' IN pg_get_functiondef(
      'admin_rpc.page_ingest_rejections(text,timestamp with time zone,text,integer)'::regprocedure))>0,
    'health_uses_exists',position('EXISTS' IN upper(pg_get_functiondef(
      'admin_rpc.postgres_operations_health(timestamp with time zone)'::regprocedure)))>0,
    'health_uses_full_count',position('COUNT(' IN upper(pg_get_functiondef(
      'admin_rpc.postgres_operations_health(timestamp with time zone)'::regprocedure)))>0,
    'login_direct_table_access',has_table_privilege('huahai_admin_login',
      'iot.ingest_rejection_summary','SELECT,INSERT,UPDATE,DELETE'),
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
ALTER FUNCTION admin_rpc.operations_bounded_contract_status()
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.operations_bounded_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.operations_bounded_contract_status()
  TO huahai_admin_login;

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='013_admin_operations_bounded' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '013_admin_operations_bounded:v1:2026-09-03','sha256'),'hex'))
    THEN RAISE EXCEPTION '013 operations bounded checksum mismatch'; END IF;
  IF (SELECT count(*) FROM pg_class relation WHERE relation.oid IN
      ('iot.ingest_messages'::regclass,'iot.ingest_rejections'::regclass,
        'iot.ingest_rejection_summary'::regclass)
      AND relation.relrowsecurity AND relation.relforcerowsecurity)<>3
    THEN RAISE EXCEPTION '013 operations tables require FORCE RLS'; END IF;
  IF EXISTS(SELECT 1 FROM pg_policy policy WHERE policy.polrelid IN
      ('iot.ingest_messages'::regclass,'iot.ingest_rejections'::regclass,
        'iot.ingest_rejection_summary'::regclass) AND 0=ANY(policy.polroles))
    THEN RAISE EXCEPTION 'operations policies must target explicit roles'; END IF;
  IF (SELECT count(*) FROM pg_policy policy WHERE policy.polname IN
      ('operations_bounded_messages_admin_select',
        'operations_bounded_rejections_admin_select','operations_bounded_summary_admin')
      AND policy.polroles=ARRAY[(SELECT oid FROM pg_roles
        WHERE rolname='huahai_admin_data_rpc_owner')]::oid[])<>3
    THEN RAISE EXCEPTION 'admin operations policies must target only data RPC owner'; END IF;
  IF NOT EXISTS(SELECT 1 FROM pg_policy policy
      WHERE policy.polname='operations_bounded_messages_ai_select'
        AND policy.polroles=ARRAY[(SELECT oid FROM pg_roles WHERE rolname='huahai_ai')]::oid[]
        AND pg_get_expr(policy.polqual,policy.polrelid)='true'::text)
    THEN RAISE EXCEPTION 'AI message policy must not parse admin scope relations'; END IF;
  IF has_table_privilege('huahai_admin_login','iot.ingest_rejection_summary',
      'SELECT,INSERT,UPDATE,DELETE')
    THEN RAISE EXCEPTION 'admin LOGIN received direct rejection summary access'; END IF;
  IF has_function_privilege('public','iot.update_ingest_rejection_summary()','EXECUTE')
    OR has_function_privilege('huahai_admin_login',
      'iot.update_ingest_rejection_summary()','EXECUTE')
    THEN RAISE EXCEPTION 'rejection summary trigger helper must remain internal'; END IF;
END $$;

COMMIT;
