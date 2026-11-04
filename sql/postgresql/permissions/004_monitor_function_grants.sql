\set ON_ERROR_STOP on
BEGIN;
CREATE OR REPLACE FUNCTION iam.monitor_request_has_mfa(actor UUID)
RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT EXISTS(SELECT 1 FROM iam.request_capabilities c JOIN iam.admin_sessions session USING(session_id)
   WHERE c.backend_pid=pg_backend_pid() AND c.transaction_id=txid_current()
     AND c.actor_id=actor AND c.action='station.update' AND session.mfa_assurance IN ('TOTP','RECOVERY_CODE'))
$$;
ALTER FUNCTION iam.monitor_request_has_mfa(UUID) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.monitor_request_has_mfa(UUID) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.monitor_request_has_mfa(UUID) TO huahai_admin_data_rpc_owner;
-- 保留旧角色默认；新增公司单项授权仍须经过实际基地的事务能力及RLS。
CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_require_manager()
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID;
BEGIN
 actor:=iam.require_capability('station.update');
 IF NOT EXISTS(
   SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
     AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')
 ) AND NOT EXISTS(
   SELECT 1 FROM iam.request_capabilities c JOIN iot.stations s ON s.station_id=c.station_id
   WHERE c.backend_pid=pg_backend_pid() AND c.transaction_id=txid_current()
     AND c.actor_id=actor AND c.action='station.update'
     AND iam.capability_allows_station(s.station_id)
     AND iam.function_override(actor,s.organization_id,'station:update') IS TRUE
     AND iam.function_action_eligible(actor,s.organization_id,s.station_id,'station:update',ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN'])
     AND iam.monitor_request_has_mfa(actor)
 ) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 RETURN actor;
END $$;
ALTER FUNCTION admin_rpc.aquaculture_require_manager() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_require_manager() FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_require_manager() TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.disease_demo_assert(target UUID, writing BOOLEAN)
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID; organization UUID;
BEGIN
 actor:=iam.require_capability(CASE WHEN writing THEN 'station.update' ELSE 'station.read' END);
 IF NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 SELECT s.organization_id INTO organization FROM iot.stations s JOIN iot.organizations o USING(organization_id)
 WHERE s.station_id=target AND s.status='ACTIVE' AND o.status='ACTIVE';
 IF organization IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF writing AND NOT EXISTS(
   SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
     AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')
 ) AND NOT (
   iam.function_override(actor,organization,'station:update') IS TRUE
   AND iam.function_action_eligible(actor,organization,target,'station:update',ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN'])
   AND iam.monitor_request_has_mfa(actor)
 )
 THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 RETURN actor;
END $$;
ALTER FUNCTION admin_rpc.disease_demo_assert(UUID,BOOLEAN) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.disease_demo_assert(UUID,BOOLEAN) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.disease_demo_assert(UUID,BOOLEAN) TO huahai_admin_data_rpc_owner;
COMMIT;
