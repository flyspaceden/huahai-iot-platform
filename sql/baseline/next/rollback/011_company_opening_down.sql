-- 回退 011_company_opening：删成员表触发器、删本迁移新增的函数、收回本迁移补充的授权。
-- 不删已开通的数据（公司、人员、影子后台账号、负责人行与事件、审计、幂等记录均保留）。
BEGIN;

DROP TRIGGER IF EXISTS guard_super_admin_membership ON farm.company_memberships;
DROP FUNCTION IF EXISTS farm.guard_super_admin_membership();
DROP FUNCTION IF EXISTS admin_rpc.guard_super_admin_membership_change(uuid, uuid, text, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.set_own_password_without_old(text);
DROP FUNCTION IF EXISTS admin_rpc.list_company_super_admins(uuid);
DROP FUNCTION IF EXISTS admin_rpc.add_company_super_admin(uuid, text, text, text, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.open_company(text, text, text, text, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.provision_company_super_admin(uuid, text, text, text, text, uuid);

REVOKE SELECT, INSERT, UPDATE ON TABLE iam.idempotency_requests FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION admin_rpc.begin_idempotent_write(uuid, text, character, character) FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION admin_rpc.finish_idempotent_write(uuid, text, character, jsonb) FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION admin_rpc.write_success_audit(uuid, jsonb, text, text, jsonb, jsonb) FROM huahai_admin_rpc_owner;
REVOKE INSERT (name, credit_subject_ref, status, source_type, data_truth, truth_label, field_telemetry_verified),
       UPDATE (status) ON TABLE iot.organizations FROM huahai_admin_rpc_owner;
REVOKE INSERT (organization_id, public_join_enabled) ON TABLE farm.company_directory_settings FROM huahai_admin_rpc_owner;
REVOKE INSERT (login_name, display_name, password_hash, status) ON TABLE iam.admin_users FROM huahai_admin_rpc_owner;
REVOKE INSERT (user_id, role_id, valid_from, granted_by) ON TABLE iam.user_roles FROM huahai_admin_rpc_owner;
REVOKE UPDATE (linked_admin_user_id) ON TABLE farm.business_users FROM huahai_admin_rpc_owner;
REVOKE UPDATE (role_code, scope_mode, status, revoked_at) ON TABLE farm.company_memberships FROM huahai_admin_rpc_owner;

COMMIT;
