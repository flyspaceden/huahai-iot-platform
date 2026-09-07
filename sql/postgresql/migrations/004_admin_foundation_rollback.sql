\set ON_ERROR_STOP on

-- Evidence-preserving operational rollback for 004_admin_foundation.
--
-- This is intentionally NOT a schema-down migration. IAM reviews, security
-- events, credential hashes, calibrations, inspections, telemetry corrections,
-- AI evidence, jobs, ledgers, reservations, safety locks, and feeding snapshots
-- can be production evidence. Dropping or truncating them would silently erase
-- facts. This rollback disables management-plane use and records the boundary;
-- a separately approved retention migration is required for physical removal.

BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '2min';

DO $$
DECLARE
  expected_checksum CONSTANT TEXT := encode(
    public.digest('004_admin_foundation:v4:2026-09-02-default-privilege-remediation', 'sha256'), 'hex'
  );
  installed_checksum TEXT;
BEGIN
  IF to_regclass('iam.schema_migrations') IS NULL THEN
    RAISE EXCEPTION '004_admin_foundation marker table is absent; refuse ambiguous rollback';
  END IF;
  SELECT contract_checksum INTO installed_checksum
  FROM iam.schema_migrations
  WHERE migration_key = '004_admin_foundation'
  FOR UPDATE;
  IF installed_checksum IS NULL THEN
    RAISE EXCEPTION '004_admin_foundation is not marked installed';
  END IF;
  IF installed_checksum <> expected_checksum THEN
    RAISE EXCEPTION '004_admin_foundation checksum mismatch; refuse rollback';
  END IF;
END
$$;

-- Fail closed: disable the shared management LOGIN and remove all direct
-- access. Existing evidence, fixed trigger names, normalized service-role
-- attributes/graph, controlled schema owner, SECURITY DEFINER trigger ownership,
-- v1 dispatch prohibition, one-time application consumption, and hardening constraints
-- remain in place because reverting them would reopen reviewed bypasses.
ALTER ROLE huahai_admin_login NOLOGIN;
REVOKE ALL ON SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;

-- Remove only new Phase 0 service capabilities. Do not restore the unsafe
-- whole-table UPDATE/raw_json grants that the forward migration revoked.
REVOKE INSERT ON TABLE iot.decision_evidence_items FROM huahai_ai;
REVOKE INSERT ON TABLE iot.inspection_revisions FROM huahai_inspection;
REVOKE INSERT ON TABLE
  iot.feeding_daily_ledgers, iot.feeding_reservations,
  iot.feeder_safety_states, iot.feeding_evidence_snapshots
FROM huahai_control;
REVOKE UPDATE ON TABLE iot.feeding_reservations FROM huahai_control;
REVOKE UPDATE ON TABLE iot.feeder_safety_states FROM huahai_control;

INSERT INTO iam.security_audit_events (
  actor_hint, action, target_hint, result, reason_code, context_hash
) VALUES (
  'migration-principal',
  'schema:rollback-preserve',
  '004_admin_foundation',
  'RECORDED',
  'ADMIN_FOUNDATION_DISABLED_EVIDENCE_PRESERVED',
  encode(public.digest(jsonb_build_object(
    'admin_users', (SELECT count(*) FROM iam.admin_users),
    'change_requests', (SELECT count(*) FROM iam.change_requests),
    'change_request_applications', (SELECT count(*) FROM iam.change_request_applications),
    'security_audit_events_before_marker', (SELECT count(*) FROM iam.security_audit_events),
    'gateway_credentials', (SELECT count(*) FROM iot.gateway_credentials),
    'sensor_calibrations', (SELECT count(*) FROM iot.sensor_calibrations),
    'inspection_revisions', (SELECT count(*) FROM iot.inspection_revisions),
    'telemetry_corrections', (SELECT count(*) FROM iot.telemetry_corrections),
    'decision_evidence_items', (SELECT count(*) FROM iot.decision_evidence_items),
    'advice_feedback_events', (SELECT count(*) FROM iot.advice_feedback_events),
    'admin_jobs', (SELECT count(*) FROM iot.admin_jobs),
    'feeding_ledgers', (SELECT count(*) FROM iot.feeding_daily_ledgers),
    'feeding_reservations', (SELECT count(*) FROM iot.feeding_reservations),
    'feeder_safety_states', (SELECT count(*) FROM iot.feeder_safety_states),
    'feeding_evidence_snapshots', (SELECT count(*) FROM iot.feeding_evidence_snapshots)
  )::text, 'sha256'), 'hex')
);

UPDATE iam.schema_migrations
SET status = 'ROLLED_BACK_PRESERVED',
    last_verified_at = now(),
    details = details || jsonb_build_object(
      'management_login_enabled', false,
      'evidence_preserved', true,
      'broad_legacy_grants_restored', false,
      'physical_schema_removed', false,
      'phase1_rpc_required_before_reenable', true,
      'rejected_v1_v2_checksum_compatible', false,
      'rollback_recorded_at', now()
    )
WHERE migration_key = '004_admin_foundation';

COMMIT;
