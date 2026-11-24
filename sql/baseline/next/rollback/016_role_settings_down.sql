-- 回退 016_role_settings：删本迁移新增的函数、收回补给 huahai_admin_rpc_owner 的职责表权限（与 015 共用的
-- farm.permission_items 读权限只在 015 已回退时收回）、删变更记录的改名两列。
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

-- 016 之前 huahai_admin_rpc_owner 在这三张表上没有任何表级 / 列级权限
REVOKE ALL ON TABLE farm.role_definitions, farm.role_default_items, farm.role_default_events
  FROM huahai_admin_rpc_owner;
REVOKE ALL (name, who, device, version) ON TABLE farm.role_definitions FROM huahai_admin_rpc_owner;
REVOKE ALL (role_code, version, added, removed, actor) ON TABLE farm.role_default_events FROM huahai_admin_rpc_owner;

-- farm.permission_items 的读权限 015 也授了（015 的 iam.farm_member_permission / farm_member_grants 依赖它）：
-- 015 还在时不收，只在 015 已回退时收回（按 016 → 015 顺序回退时由 015 回退收回，结果一样）。
DO $$
BEGIN
  IF pg_catalog.to_regclass('farm.permission_items') IS NOT NULL
     AND pg_catalog.to_regprocedure('iam.farm_member_permission(uuid,uuid,text)') IS NULL
     AND pg_catalog.to_regprocedure('iam.farm_member_grants(uuid,uuid)') IS NULL THEN
    REVOKE SELECT ON TABLE farm.permission_items FROM huahai_admin_rpc_owner;
  END IF;
END
$$;

ALTER TABLE farm.role_default_events DROP COLUMN IF EXISTS name_from;
ALTER TABLE farm.role_default_events DROP COLUMN IF EXISTS name_to;

COMMIT;
