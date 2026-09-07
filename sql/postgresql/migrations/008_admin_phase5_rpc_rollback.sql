\set ON_ERROR_STOP on

-- Evidence-preserving rollback for 008.  It disables the shared administration
-- LOGIN and revokes the Phase 5 RPC allow-list.  Correction chains, protocol
-- candidates/versions, export manifests, audit, idempotency consumption,
-- constraints and FORCE RLS are deliberately retained.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '2min';

DO $$
DECLARE expected_checksum CONSTANT TEXT := encode(public.digest(
  '008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export','sha256'),'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF to_regclass('iam.schema_migrations') IS NULL THEN
    RAISE EXCEPTION '008 marker table absent; refuse ambiguous rollback'; END IF;
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
    WHERE migration_key='008_admin_phase5_rpc' FOR UPDATE;
  IF installed_checksum IS NULL THEN RAISE EXCEPTION '008_admin_phase5_rpc is not marked installed'; END IF;
  IF installed_checksum<>expected_checksum THEN
    RAISE EXCEPTION '008_admin_phase5_rpc checksum mismatch; refuse rollback'; END IF;
END
$$;

ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION
  admin_rpc.get_phase5_observation(TEXT),
  admin_rpc.page_phase5_corrections(TEXT,INTEGER,TEXT,TEXT),admin_rpc.get_phase5_correction(TEXT),
  admin_rpc.page_phase5_metric_versions(INTEGER,TEXT,INTEGER),
  admin_rpc.page_phase5_metric_requests(TEXT,INTEGER,TEXT),admin_rpc.get_phase5_metric_request(TEXT),
  admin_rpc.page_phase5_jobs(TEXT,INTEGER,TEXT),admin_rpc.get_phase5_job(TEXT),
  admin_rpc.create_phase5_correction(TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,CHAR,TEXT,TEXT,BIGINT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_phase5_correction(TEXT,BIGINT,TEXT,UUID,CHAR,CHAR,CHAR,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.create_phase5_metric_request(TEXT,INTEGER,TEXT,TEXT,TEXT,TEXT,INTEGER,INTEGER,DOUBLE PRECISION,DOUBLE PRECISION,TEXT[],TEXT,TEXT,JSONB,TEXT,TEXT,BOOLEAN,INTEGER,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_phase5_metric_request(TEXT,BIGINT,TEXT,UUID,CHAR,CHAR,CHAR,INTEGER,TIMESTAMPTZ,JSONB),
  admin_rpc.apply_phase5_metric_request(TEXT,BIGINT,UUID,CHAR,CHAR,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.create_phase5_export_job(TEXT,UUID,UUID,TIMESTAMPTZ,TIMESTAMPTZ,BOOLEAN,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.phase5_contract_status()
FROM huahai_admin_login;

INSERT INTO iam.security_audit_events(actor_hint,action,target_hint,result,original_result,
  reason_code,context_hash,occurred_at)
VALUES('migration-principal','schema:rollback-preserve','008_admin_phase5_rpc','RECORDED','RECORDED',
  'ADMIN_PHASE5_RPC_DISABLED_EVIDENCE_PRESERVED',encode(public.digest(jsonb_build_object(
    'telemetry_corrections',(SELECT count(*) FROM iot.telemetry_corrections),
    'metric_change_candidates',(SELECT count(*) FROM iot.metric_change_candidates),
    'metric_definition_versions',(SELECT count(*) FROM iot.metric_definition_versions),
    'admin_jobs',(SELECT count(*) FROM iot.admin_jobs),
    'admin_job_artifacts',(SELECT count(*) FROM iot.admin_job_artifacts),
    'change_request_applications',(SELECT count(*) FROM iam.change_request_applications),
    'idempotency_requests',(SELECT count(*) FROM iam.idempotency_requests),
    'audit_logs',(SELECT count(*) FROM iot.audit_logs))::text,'sha256'),'hex'),now());

UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('management_login_enabled',false,
    'phase5_rpc_execute_enabled',false,'evidence_preserved',true,'force_rls_preserved',true,
    'direct_table_access_restored',false,'physical_schema_removed',false,
    'tdengine_query_enabled',false,'tdengine_cleanup_enabled',false,'tdengine_delete_enabled',false,
    'oss_signature_enabled',false,'external_attestation_enabled',false,
    'rollback_recorded_at',now())
WHERE migration_key='008_admin_phase5_rpc';

COMMIT;
