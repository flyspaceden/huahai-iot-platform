BEGIN;
DROP FUNCTION admin_rpc.query_company_management(text,text,text,text,uuid,integer);
REVOKE SELECT(organization_id,public_join_enabled) ON farm.company_directory_settings FROM huahai_admin_rpc_owner;
COMMIT;
