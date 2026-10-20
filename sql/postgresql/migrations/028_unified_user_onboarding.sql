\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='027_admin_direct_role_assignment' AND status='APPLIED')
    THEN RAISE EXCEPTION '028 requires 027 admin direct role assignment'; END IF;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.onboard_admin_user(
  login_value TEXT,display_value TEXT,password_hash_value TEXT,role_code_value TEXT,
  organization_ids UUID[],station_ids UUID[],reason_value TEXT,valid_until_value TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; cached JSONB; result JSONB; account JSONB; assignment JSONB;
DECLARE user_id_value UUID; version_value BIGINT; account_command JSONB; role_command JSONB;
BEGIN
  actor:=iam.require_capability('iam.user.create');
  IF iam.require_capability('iam.role.assign') IS DISTINCT FROM actor
    OR (command_value->>'actor_id')::uuid IS DISTINCT FROM actor
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF organization_ids IS NULL OR station_ids IS NULL OR cardinality(organization_ids) NOT BETWEEN 1 AND 200 OR cardinality(station_ids) NOT BETWEEN 1 AND 200
    OR btrim(reason_value)='' OR length(reason_value)>500
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_SCOPE_INVALID'; END IF;
  IF EXISTS(SELECT 1 FROM unnest(organization_ids) id WHERE NOT EXISTS(SELECT 1 FROM iot.organizations o WHERE o.organization_id=id))
    OR EXISTS(SELECT 1 FROM unnest(station_ids) id WHERE NOT EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=id AND s.organization_id=ANY(organization_ids)))
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_SCOPE_INVALID'; END IF;
  -- New high-privilege identities enroll MFA through the phone invitation flow.
  IF role_code_value IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR')
    THEN RAISE EXCEPTION 'HUAI_REASON:USER_MFA_REQUIRED'; END IF;
  IF role_code_value='AUDITOR' THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  account_command:=command_value||jsonb_build_object('route_key',(command_value->>'route_key')||'.account');
  -- Scopes are written once by role application, in this same transaction.
  account:=admin_rpc.create_admin_user(login_value,display_value,password_hash_value,'{}','{}',account_command)->'value';
  user_id_value:=(account->>'user_id')::uuid;
  version_value:=(account->>'version')::bigint;
  role_command:=command_value||jsonb_build_object('route_key','iam.role.assign|onboard:'||user_id_value::text);
  assignment:=admin_rpc.create_user_role_change_request(user_id_value,role_code_value,organization_ids,
    station_ids,valid_until_value,reason_value,version_value,now()+interval '1 hour',role_command)->'value';
  IF assignment->>'status'='APPLIED' THEN
    UPDATE iam.admin_users SET status='ACTIVE' WHERE user_id=user_id_value AND status='PENDING';
  END IF;
  result:=jsonb_build_object('user',admin_rpc.managed_user_json(user_id_value),'role_assignment',assignment);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',user_id_value::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;
ALTER FUNCTION admin_rpc.onboard_admin_user(TEXT,TEXT,TEXT,TEXT,UUID[],UUID[],TEXT,TIMESTAMPTZ,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.onboard_admin_user(TEXT,TEXT,TEXT,TEXT,UUID[],UUID[],TEXT,TIMESTAMPTZ,JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.onboard_admin_user(TEXT,TEXT,TEXT,TEXT,UUID[],UUID[],TEXT,TIMESTAMPTZ,JSONB) TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details)
VALUES('028_unified_user_onboarding',encode(public.digest('028_unified_user_onboarding:v1:2026-10-20','sha256'),'hex'),
 'APPLIED','{"atomic_account_role_activation":true,"preserves_existing_users":true}')
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=now();
COMMIT;
