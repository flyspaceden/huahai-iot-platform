-- 撤回 164 新增的内部执行权限，保留校准和审批历史。
BEGIN;

REVOKE EXECUTE ON FUNCTION iam.admin_can_self_approve(uuid) FROM huahai_schema_owner;

COMMIT;
