-- 回退 016_role_settings：删本迁移新增的函数、收回补给 huahai_admin_rpc_owner 的职责表权限、删变更记录的改名两列。
-- 已改的职责默认（farm.role_default_items / farm.role_definitions 的版本与显示文字）与变更记录行保留，不还原。
-- 须先于 013 回退执行。可重复执行。
BEGIN;

DROP FUNCTION IF EXISTS admin_rpc.list_role_default_events(text, integer);
DROP FUNCTION IF EXISTS admin_rpc.update_role_defaults(text, text[], bigint, uuid, text, text, text);
DROP FUNCTION IF EXISTS admin_rpc.preview_role_defaults(text, text[], bigint, text, text, text);
DROP FUNCTION IF EXISTS admin_rpc.list_role_definitions();
DROP FUNCTION IF EXISTS admin_rpc.role_defaults_change(text, text[], bigint, text, text, text, boolean);
DROP FUNCTION IF EXISTS admin_rpc.role_settings_actor();
DROP FUNCTION IF EXISTS farm.role_member_counts();

-- 016 之前 huahai_admin_rpc_owner 在这四张表上没有任何表级 / 列级权限
REVOKE ALL ON TABLE farm.role_definitions, farm.permission_items, farm.role_default_items, farm.role_default_events
  FROM huahai_admin_rpc_owner;
REVOKE ALL (name, who, device, version) ON TABLE farm.role_definitions FROM huahai_admin_rpc_owner;
REVOKE ALL (role_code, version, added, removed, actor) ON TABLE farm.role_default_events FROM huahai_admin_rpc_owner;

ALTER TABLE farm.role_default_events DROP COLUMN IF EXISTS name_from;
ALTER TABLE farm.role_default_events DROP COLUMN IF EXISTS name_to;

COMMIT;
