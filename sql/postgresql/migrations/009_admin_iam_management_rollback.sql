\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='009_admin_iam_management'
    AND contract_checksum=encode(public.digest(
      '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex'))
    THEN RAISE EXCEPTION '009 IAM migration contract not installed'; END IF;
END $$;
REVOKE EXECUTE ON FUNCTION admin_rpc.page_admin_users(TEXT,INTEGER,UUID,TEXT),
  admin_rpc.page_change_requests(TEXT,INTEGER,TEXT,UUID,UUID),
  admin_rpc.get_managed_user(UUID),admin_rpc.list_fixed_roles(),admin_rpc.list_permissions(),
  admin_rpc.create_admin_user(TEXT,TEXT,TEXT,UUID[],UUID[],JSONB),
  admin_rpc.update_admin_user(UUID,BIGINT,TEXT,TEXT,JSONB),
  admin_rpc.revoke_managed_user_sessions(UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.create_user_role_change_request(UUID,TEXT,UUID[],UUID[],TIMESTAMPTZ,TEXT,BIGINT,TIMESTAMPTZ,JSONB),
  admin_rpc.submit_user_role_change_request(UUID,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_user_role_change_request(UUID,UUID,TEXT,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.apply_user_role_change_request(UUID,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.start_mfa_enrollment(UUID,BYTEA,TEXT,TIMESTAMPTZ,JSONB),
  admin_rpc.confirm_mfa_enrollment(UUID,BIGINT,TEXT[],TIMESTAMPTZ,JSONB),
  admin_rpc.encrypt_totp_envelope(TEXT,TEXT),
  admin_rpc.get_pending_mfa_envelope(UUID),
  admin_rpc.consume_recovery_code(CHAR,CHAR,JSONB,TIMESTAMPTZ),
  admin_rpc.iam_management_contract_status() FROM huahai_admin_login;
ALTER ROLE huahai_admin_login NOLOGIN;
UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
  details=details||jsonb_build_object('rpc_execute_revoked',true,'evidence_preserved',true,
    'force_rls_preserved',true) WHERE migration_key='009_admin_iam_management';
COMMIT;
