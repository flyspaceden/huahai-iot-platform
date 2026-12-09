-- 回退 113_billing_entitlement_tables：删除第二期新建的表、函数和列，把 authorizations 的两条 CHECK 恢复成
-- 110 的写法（decision = 'ALLOW'、mode = 'METER_ONLY'），change_log 的 entity 恢复成 MODEL / FEATURE。
-- 拒绝执行的情形：
--   · 执行角色既不是超级用户、也没有 BYPASSRLS（与 110 回退同一守卫）；
--   · 114 还在（billing._ledger(text, text, date) 或 billing.grant_batches 存在）：114 的函数和表依赖本迁移的表，要先回退 114；
--   · billing.orders、billing.entitlements、billing.grants、billing.objects 任一表里有行：回退会把订单、权益、赠送
--     和平台手工核定的面积一并删掉。
--     不设跳过开关；确认不要时先导出备份、清空这些表，再重新执行本脚本；
--   · billing.authorizations 里已有 DENY 或 METER_ONLY 以外档位的行：恢复 110 的 CHECK 会失败。
-- usage_records 新加的 5 列（类别、倍率、点数、是否扣额度、所在周）连同其中的值一起删掉；没有权益时不会扣额度。
-- change_log 只追加、不能删：里面已有 SETTING / CATEGORY / PROMOTION / OBJECT 的记录时保留第二期的
--   entity CHECK（110 的代码只写 MODEL / FEATURE，不受影响），只打 NOTICE。
-- 回退顺序：先把收费服务和各进程回到第一期版本，再执行本脚本。
-- 可重复执行（113 未执行或 110 已回退时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（写法同 110 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '113 回退被拒绝：当前角色 % 不能绕过行级安全；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
  -- 依赖守卫：114 还在时拒绝（114 的函数和 grant_batches 表依赖本迁移的表）
  IF to_regprocedure('billing._ledger(text, text, date)') IS NOT NULL
     OR to_regclass('billing.grant_batches') IS NOT NULL THEN
    RAISE EXCEPTION '113 回退被拒绝：114 仍在（billing._ledger 或 billing.grant_batches 存在），先回退 114'
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫
DO $$
DECLARE
  order_rows bigint := 0;
  entitlement_rows bigint := 0;
  grant_rows bigint := 0;
  object_rows bigint := 0;
  phase2_authorizations bigint := 0;
BEGIN
  IF to_regclass('billing.orders') IS NOT NULL THEN
    SELECT count(*) INTO order_rows FROM billing.orders;
  END IF;
  IF to_regclass('billing.entitlements') IS NOT NULL THEN
    SELECT count(*) INTO entitlement_rows FROM billing.entitlements;
  END IF;
  IF to_regclass('billing.grants') IS NOT NULL THEN
    SELECT count(*) INTO grant_rows FROM billing.grants;
  END IF;
  IF to_regclass('billing.objects') IS NOT NULL THEN
    SELECT count(*) INTO object_rows FROM billing.objects;
  END IF;
  IF order_rows > 0 OR entitlement_rows > 0 OR grant_rows > 0 OR object_rows > 0 THEN
    RAISE EXCEPTION '113 回退被拒绝：还有订单 % 张、权益 % 条、赠送 % 条、核定对象 % 个；回退会把它们一并删掉。确认不要时先导出备份、清空这些表，然后重新回退',
      order_rows, entitlement_rows, grant_rows, object_rows USING ERRCODE = '55000';
  END IF;
  IF to_regclass('billing.authorizations') IS NOT NULL THEN
    SELECT count(*) INTO phase2_authorizations FROM billing.authorizations
    WHERE decision <> 'ALLOW' OR mode <> 'METER_ONLY';
  END IF;
  IF phase2_authorizations > 0 THEN
    RAISE EXCEPTION '113 回退被拒绝：放行记录里有 % 条拒绝或非 METER_ONLY 档位的行，恢复 110 的写法会失败；先导出并处理这些行，然后重新回退',
      phase2_authorizations USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS billing.admin_settings(text);
DROP FUNCTION IF EXISTS billing.admin_setting_save(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_categories(text);
DROP FUNCTION IF EXISTS billing.admin_category_save(text, text, jsonb);
DROP FUNCTION IF EXISTS billing.admin_promotions(text);
DROP FUNCTION IF EXISTS billing.admin_promotion_save(text, text, jsonb);
DROP FUNCTION IF EXISTS billing._promotion_item(text, text);
DROP FUNCTION IF EXISTS billing._category_item(text, text);
DROP FUNCTION IF EXISTS billing._setting_value(text, jsonb);
DROP FUNCTION IF EXISTS billing._setting(text);
DROP FUNCTION IF EXISTS billing._units(numeric, text, numeric, text);
DROP FUNCTION IF EXISTS billing._bool(jsonb, text, boolean);
DROP FUNCTION IF EXISTS billing._caller_any(text);

DROP TABLE IF EXISTS billing.week_extras;
DROP TABLE IF EXISTS billing.week_ledger;
DROP TABLE IF EXISTS billing.entitlements;
DROP TABLE IF EXISTS billing.grants;
DROP TABLE IF EXISTS billing.refunds;
DROP TABLE IF EXISTS billing.payments;
DROP TABLE IF EXISTS billing.order_items;
DROP TABLE IF EXISTS billing.orders;
DROP TABLE IF EXISTS billing.tenants;
DROP TABLE IF EXISTS billing.object_log;
DROP TABLE IF EXISTS billing.objects;
DROP TABLE IF EXISTS billing.promotions;
DROP TABLE IF EXISTS billing.categories;
DROP TABLE IF EXISTS billing.settings;

DO $$
BEGIN
  IF to_regclass('billing.authorizations') IS NOT NULL THEN
    ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_would_deny_check;
    ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_denied_objects_check;
    ALTER TABLE billing.authorizations DROP COLUMN IF EXISTS would_deny;
    ALTER TABLE billing.authorizations DROP COLUMN IF EXISTS denied_objects;
    ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_decision_check;
    ALTER TABLE billing.authorizations ADD CONSTRAINT authorizations_decision_check CHECK (decision = 'ALLOW');
    ALTER TABLE billing.authorizations DROP CONSTRAINT IF EXISTS authorizations_mode_check;
    ALTER TABLE billing.authorizations ADD CONSTRAINT authorizations_mode_check CHECK (mode = 'METER_ONLY');
  END IF;
  IF to_regclass('billing.usage_records') IS NOT NULL THEN
    DROP INDEX IF EXISTS billing.usage_records_tenant_week_idx;
    ALTER TABLE billing.usage_records DROP CONSTRAINT IF EXISTS usage_records_points_check;
    ALTER TABLE billing.usage_records DROP COLUMN IF EXISTS category_code;
    ALTER TABLE billing.usage_records DROP COLUMN IF EXISTS category_multiplier;
    ALTER TABLE billing.usage_records DROP COLUMN IF EXISTS points;
    ALTER TABLE billing.usage_records DROP COLUMN IF EXISTS charged;
    ALTER TABLE billing.usage_records DROP COLUMN IF EXISTS week_start;
  END IF;
  IF to_regclass('billing.change_log') IS NOT NULL THEN
    IF EXISTS (SELECT 1 FROM billing.change_log WHERE entity NOT IN ('MODEL', 'FEATURE')) THEN
      RAISE NOTICE '保留 change_log 第二期的 entity CHECK：已有参数 / 类别 / 优惠活动 / 核定的修改记录（只追加，不能删）';
    ELSE
      ALTER TABLE billing.change_log DROP CONSTRAINT IF EXISTS change_log_entity_check;
      ALTER TABLE billing.change_log ADD CONSTRAINT change_log_entity_check CHECK (entity IN ('MODEL', 'FEATURE'));
    END IF;
  END IF;
END $$;

COMMIT;
