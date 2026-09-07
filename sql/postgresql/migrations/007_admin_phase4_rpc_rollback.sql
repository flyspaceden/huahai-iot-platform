\set ON_ERROR_STOP on

-- Evidence-preserving rollback for 007.  It disables the shared management
-- LOGIN and revokes only the Phase 4 RPC allow-list.  Business rows, immutable
-- evidence, one-time approval consumption, audit, constraints and FORCE RLS
-- remain in place.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '2min';

DO $$
DECLARE expected_checksum CONSTANT TEXT := encode(public.digest(
  '007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination','sha256'),'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF to_regclass('iam.schema_migrations') IS NULL THEN
    RAISE EXCEPTION '007 marker table absent; refuse ambiguous rollback'; END IF;
  SELECT contract_checksum INTO installed_checksum FROM iam.schema_migrations
    WHERE migration_key='007_admin_phase4_rpc' FOR UPDATE;
  IF installed_checksum IS NULL THEN RAISE EXCEPTION '007_admin_phase4_rpc is not marked installed'; END IF;
  IF installed_checksum<>expected_checksum THEN
    RAISE EXCEPTION '007_admin_phase4_rpc checksum mismatch; refuse rollback'; END IF;
END
$$;

ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE EXECUTE ON FUNCTION
  admin_rpc.page_phase4_advices(TEXT,INTEGER,TEXT),admin_rpc.get_phase4_advice(TEXT),
  admin_rpc.page_feeding_plans(TEXT,INTEGER,TEXT),admin_rpc.get_feeding_plan(TEXT),
  admin_rpc.page_feeding_ledgers(TEXT,INTEGER),admin_rpc.page_feeding_commands(TEXT,INTEGER),
  admin_rpc.page_feeding_safety_locks(TEXT,INTEGER),admin_rpc.get_feeding_safety_lock(TEXT),
  admin_rpc.review_phase4_advice(TEXT,BIGINT,TEXT,UUID,CHAR,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.expire_phase4_advice(TEXT,BIGINT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.create_feeding_plan(TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,INTEGER,DOUBLE PRECISION,TEXT[],TIMESTAMPTZ,UUID,JSONB),
  admin_rpc.submit_feeding_plan(TEXT,BIGINT,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.review_feeding_plan(TEXT,BIGINT,TEXT,TEXT,UUID,CHAR,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.prepare_feeding_command(TEXT,BIGINT,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.create_feeding_safety_lock(TEXT,TEXT,TEXT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.request_feeding_safety_lock_release(TEXT,BIGINT,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.release_feeding_safety_lock(TEXT,BIGINT,TEXT,CHAR,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.phase4_contract_status()
FROM huahai_admin_login;
REVOKE ALL ON FUNCTION admin_rpc.require_current_gateway_authentication(UUID,UUID,UUID,TEXT)
  FROM PUBLIC,huahai_admin_login;

INSERT INTO iam.security_audit_events(actor_hint,action,target_hint,result,original_result,
  reason_code,context_hash,occurred_at)
VALUES('migration-principal','schema:rollback-preserve','007_admin_phase4_rpc','RECORDED','RECORDED',
  'ADMIN_PHASE4_RPC_DISABLED_EVIDENCE_PRESERVED',encode(public.digest(jsonb_build_object(
    'decision_advice',(SELECT count(*) FROM iot.decision_advice),
    'decision_evidence_items',(SELECT count(*) FROM iot.decision_evidence_items),
    'advice_reviews',(SELECT count(*) FROM iot.advice_reviews),
    'feeding_plans',(SELECT count(*) FROM iot.feeding_plans),
    'feeding_evidence_snapshots',(SELECT count(*) FROM iot.feeding_evidence_snapshots),
    'feeding_daily_ledgers',(SELECT count(*) FROM iot.feeding_daily_ledgers),
    'feeding_reservations',(SELECT count(*) FROM iot.feeding_reservations),
    'feeder_safety_states',(SELECT count(*) FROM iot.feeder_safety_states),
    'feeding_commands',(SELECT count(*) FROM iot.feeding_commands),
    'change_request_applications',(SELECT count(*) FROM iam.change_request_applications),
    'idempotency_requests',(SELECT count(*) FROM iam.idempotency_requests),
    'audit_logs',(SELECT count(*) FROM iot.audit_logs))::text,'sha256'),'hex'),now());

UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('management_login_enabled',false,
    'phase4_rpc_execute_enabled',false,'evidence_preserved',true,'force_rls_preserved',true,
    'direct_table_access_restored',false,'physical_schema_removed',false,
    'dispatch_enabled',false,'receipt_enabled',false,'emergency_stop_enabled',false,
    'rollback_recorded_at',now())
WHERE migration_key='007_admin_phase4_rpc';

COMMIT;
