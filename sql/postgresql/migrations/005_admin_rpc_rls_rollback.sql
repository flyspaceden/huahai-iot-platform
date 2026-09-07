\set ON_ERROR_STOP on

-- Evidence-preserving operational rollback for 005_admin_rpc_rls.
-- It disables every management RPC entry point and the shared LOGIN while
-- preserving identities, session/reuse evidence, approvals, audit, RLS,
-- immutable facts, and all Phase 0/1/2 data.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '2min';

DO $$
DECLARE expected_checksum CONSTANT TEXT := encode(public.digest(
  '005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation', 'sha256'), 'hex');
DECLARE installed_checksum TEXT;
BEGIN
  IF to_regclass('iam.schema_migrations') IS NULL THEN
    RAISE EXCEPTION '005 marker table absent; refuse ambiguous rollback';
  END IF;
  SELECT contract_checksum INTO installed_checksum
  FROM iam.schema_migrations
  WHERE migration_key = '005_admin_rpc_rls' FOR UPDATE;
  IF installed_checksum IS NULL THEN
    RAISE EXCEPTION '005_admin_rpc_rls is not marked installed';
  END IF;
  IF installed_checksum <> expected_checksum THEN
    RAISE EXCEPTION '005_admin_rpc_rls checksum mismatch; refuse rollback';
  END IF;
END
$$;

ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE ALL ON SCHEMA admin_rpc, iam, iot FROM huahai_admin_login;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM huahai_admin_login;
REVOKE ALL ON FUNCTION iam.authorize_request(CHAR, TEXT, UUID, UUID)
  FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

INSERT INTO iam.security_audit_events (
  actor_hint, action, target_hint, result, original_result, reason_code,
  context_hash, occurred_at
) VALUES (
  'migration-principal', 'schema:rollback-preserve', '005_admin_rpc_rls',
  'RECORDED', 'RECORDED', 'ADMIN_RPC_DISABLED_EVIDENCE_PRESERVED',
  encode(public.digest(jsonb_build_object(
    'admin_users', (SELECT count(*) FROM iam.admin_users),
    'admin_sessions', (SELECT count(*) FROM iam.admin_sessions),
    'admin_session_tokens', (SELECT count(*) FROM iam.admin_session_tokens),
    'mfa_challenges', (SELECT count(*) FROM iam.mfa_challenges),
    'change_requests', (SELECT count(*) FROM iam.change_requests),
    'change_request_applications', (SELECT count(*) FROM iam.change_request_applications),
    'idempotency_requests', (SELECT count(*) FROM iam.idempotency_requests),
    'organizations', (SELECT count(*) FROM iot.organizations),
    'stations', (SELECT count(*) FROM iot.stations),
    'gateways', (SELECT count(*) FROM iot.gateways),
    'sensors', (SELECT count(*) FROM iot.sensors),
    'gateway_credentials', (SELECT count(*) FROM iot.gateway_credentials),
    'sensor_calibrations', (SELECT count(*) FROM iot.sensor_calibrations)
  )::text, 'sha256'), 'hex'), now()
);

UPDATE iam.schema_migrations SET status = 'ROLLED_BACK_PRESERVED',
  last_verified_at = now(), details = details || jsonb_build_object(
    'management_login_enabled', false,
    'rpc_execute_enabled', false,
    'evidence_preserved', true,
    'force_rls_preserved', true,
    'direct_table_access_restored', false,
    'physical_schema_removed', false,
    'rollback_recorded_at', now()
  )
WHERE migration_key = '005_admin_rpc_rls';

COMMIT;
