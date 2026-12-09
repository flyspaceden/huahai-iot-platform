-- 回退 114_billing_membership：删除本迁移的函数（面积核定、报价、订单、赠送、试用、公司会员总览），
-- 以及本迁移加的 billing.grant_batches 表、billing.refunds.command_id 列（含其约束与唯一索引）。
-- 不删 113 的表和数据（订单、权益、赠送、核定对象等都留着，由 113 的回退管）。
-- 拒绝执行的情形：
--   · 执行角色既不是超级用户、也没有 BYPASSRLS（与 110 / 113 回退同一守卫）；
--   · 115 还在（billing.tenant_quota(text, text) 存在）：115 的 authorize / record_usage 等调用本迁移的函数，要先回退 115。
-- 回退顺序：先把收费服务回到不调用这些函数的版本，再执行本脚本。
-- 可重复执行（114 未执行或 113 已回退时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（写法同 110 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '114 回退被拒绝：当前角色 % 不能绕过行级安全；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
  -- 依赖守卫：115 还在时拒绝（115 的函数调用本迁移的函数）
  IF to_regprocedure('billing.tenant_quota(text, text)') IS NOT NULL THEN
    RAISE EXCEPTION '114 回退被拒绝：115 仍在（billing.tenant_quota 存在），先回退 115'
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS billing.admin_tenant(text, text);
DROP FUNCTION IF EXISTS billing.admin_tenants(text);
DROP FUNCTION IF EXISTS billing.admin_grant(text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_order_refund(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_order_cancel(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_order_confirm(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_orders(text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_order_create(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_quote(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_object_save(text, text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_objects(text, text);
DROP FUNCTION IF EXISTS billing._trial(text, text, text);
DROP FUNCTION IF EXISTS billing._quote(text, text, jsonb, timestamptz);
DROP FUNCTION IF EXISTS billing._covers(text, text, text, text, text[], timestamptz);
DROP FUNCTION IF EXISTS billing._tenant_item(text, text, timestamptz);
DROP FUNCTION IF EXISTS billing._percent(text, text, timestamptz);
DROP FUNCTION IF EXISTS billing._membership(text, text, timestamptz);
DROP FUNCTION IF EXISTS billing._order_item(uuid);
DROP FUNCTION IF EXISTS billing._object_item(text, text, text);
DROP FUNCTION IF EXISTS billing._tenant_id(text);
DROP FUNCTION IF EXISTS billing._order_uuid(text);
DROP FUNCTION IF EXISTS billing._ids(jsonb, text, boolean);
DROP FUNCTION IF EXISTS billing._expire_orders(text, text);
DROP FUNCTION IF EXISTS billing._lock_tenant(text, text);
DROP FUNCTION IF EXISTS billing._ledger(text, text, date);
DROP FUNCTION IF EXISTS billing._base_points(text, text, timestamptz);
DROP FUNCTION IF EXISTS billing._active_entitlements(text, text, timestamptz);
DROP FUNCTION IF EXISTS billing._week_end(date);
DROP FUNCTION IF EXISTS billing._week_start(timestamptz);
DROP FUNCTION IF EXISTS billing._end_date(date, integer, integer);
DROP FUNCTION IF EXISTS billing._day_end(date);
DROP FUNCTION IF EXISTS billing._local_date(timestamptz);

DROP TABLE IF EXISTS billing.grant_batches;
DO $$
BEGIN
  IF to_regclass('billing.refunds') IS NOT NULL THEN
    DROP INDEX IF EXISTS billing.refunds_command_key;
    ALTER TABLE billing.refunds DROP CONSTRAINT IF EXISTS refunds_command_check;
    ALTER TABLE billing.refunds DROP COLUMN IF EXISTS command_id;
  END IF;
END $$;

COMMIT;
