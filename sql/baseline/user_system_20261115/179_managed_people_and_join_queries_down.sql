BEGIN;
DROP FUNCTION farm.query_managed_members(uuid[],uuid,text,text,text,text,text,text,uuid,integer);
DROP FUNCTION farm.query_managed_join_requests(uuid[],uuid,text,text,text,timestamptz,uuid,integer);
REVOKE SELECT(decided_at,decided_by,decision_note) ON farm.company_join_requests FROM huahai_admin_rpc_owner;
REVOKE SELECT(organization_id,membership_id,permission_code,allowed) ON farm.member_permission_overrides FROM huahai_admin_rpc_owner;
COMMIT;
