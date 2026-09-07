\set ON_ERROR_STOP on

-- Evidence-preserving operational rollback for 006_admin_phase3_rpc.
-- It disables the management LOGIN and Phase 3 RPC allow-list, but keeps all
-- batches, inspections, attachment hashes, approvals, alerts, audit, idempotency
-- records, constraints and FORCE RLS policies intact.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '2min';

DO $$
DECLARE expected_checksum CONSTANT TEXT := encode(public.digest(
  '006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment', 'sha256'), 'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF to_regclass('iam.schema_migrations') IS NULL THEN
    RAISE EXCEPTION '006 marker table absent; refuse ambiguous rollback';
  END IF;
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
  WHERE migration_key = '006_admin_phase3_rpc' FOR UPDATE;
  IF installed_checksum IS NULL THEN
    RAISE EXCEPTION '006_admin_phase3_rpc is not marked installed';
  END IF;
  IF installed_checksum <> expected_checksum THEN
    RAISE EXCEPTION '006_admin_phase3_rpc checksum mismatch; refuse rollback';
  END IF;
END
$$;

ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION
  admin_rpc.list_batches(), admin_rpc.get_batch(TEXT),
  admin_rpc.list_inspections(), admin_rpc.get_inspection(UUID),
  admin_rpc.list_inspection_attachments(UUID), admin_rpc.list_alerts(),
  admin_rpc.get_alert(UUID), admin_rpc.get_phase3_change_request(UUID),
  admin_rpc.create_batch(UUID, TEXT, TEXT, TIMESTAMPTZ, JSONB),
  admin_rpc.update_batch(TEXT, BIGINT, JSONB, JSONB),
  admin_rpc.transition_batch(TEXT, BIGINT, TEXT, JSONB),
  admin_rpc.create_inspection(UUID, JSONB, TEXT, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.append_inspection_revision(UUID, JSONB, TEXT, BIGINT, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.cancel_pending_inspection(UUID, BIGINT, TEXT, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.register_inspection_attachment(UUID, TEXT, TEXT, BIGINT, CHAR, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.create_phase3_change_request(TEXT, TEXT, BIGINT, JSONB, TIMESTAMPTZ, JSONB),
  admin_rpc.submit_phase3_change_request(UUID, UUID, TIMESTAMPTZ, JSONB),
  admin_rpc.review_phase3_change_request(UUID, UUID, TEXT, CHAR, TIMESTAMPTZ, JSONB),
  admin_rpc.apply_phase3_change_request(UUID, UUID, CHAR, TEXT, TEXT, TIMESTAMPTZ, JSONB),
  admin_rpc.transition_alert(UUID, BIGINT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT, JSONB),
  admin_rpc.phase3_contract_status()
FROM huahai_admin_login;

INSERT INTO iam.security_audit_events(
  actor_hint, action, target_hint, result, original_result, reason_code,
  context_hash, occurred_at
) VALUES (
  'migration-principal', 'schema:rollback-preserve', '006_admin_phase3_rpc',
  'RECORDED', 'RECORDED', 'ADMIN_PHASE3_RPC_DISABLED_EVIDENCE_PRESERVED',
  encode(public.digest(jsonb_build_object(
    'production_batches', (SELECT count(*) FROM iot.production_batches),
    'inspection_records', (SELECT count(*) FROM iot.inspection_records),
    'inspection_assets', (SELECT count(*) FROM iot.inspection_assets),
    'inspection_revisions', (SELECT count(*) FROM iot.inspection_revisions),
    'alerts', (SELECT count(*) FROM iot.alerts),
    'phase3_change_requests', (SELECT count(*) FROM iam.change_requests
      WHERE action IN ('inspection.finalize', 'batch.cancel')),
    'change_request_applications', (SELECT count(*) FROM iam.change_request_applications),
    'idempotency_requests', (SELECT count(*) FROM iam.idempotency_requests),
    'audit_logs', (SELECT count(*) FROM iot.audit_logs)
  )::text, 'sha256'), 'hex'), now()
);

UPDATE iam.schema_migrations SET status = 'ROLLED_BACK_PRESERVED',
  last_verified_at = now(), details = details || jsonb_build_object(
    'management_login_enabled', false, 'phase3_rpc_execute_enabled', false,
    'evidence_preserved', true, 'force_rls_preserved', true,
    'direct_table_access_restored', false, 'physical_schema_removed', false,
    'object_upload_scan_enabled', false, 'rollback_recorded_at', now()
  )
WHERE migration_key = '006_admin_phase3_rpc';

COMMIT;
