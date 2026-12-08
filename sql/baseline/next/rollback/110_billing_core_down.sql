-- 回退 110_billing_core：删除收费服务数据库区 billing（全部表、函数、触发器、初始数据），
-- 并在 huahai_billing_service 没有成员时删除该角色。
-- 拒绝执行的情形：
--   · 执行角色既不是超级用户、也没有 BYPASSRLS（与其他回退脚本同一守卫，保证看得全数据）；
--   · billing.usage_records 或 billing.authorizations 里还有行：回退会把用量和放行记录一并删掉。
--     不设跳过开关；确认不要时先导出备份、清空这两张表，再重新执行本脚本。
-- 回退顺序：先停收费服务、去掉各进程的 HUAI_BILLING_URL（不计量即回到本期之前的行为），再执行本脚本。
-- 有登录账号（如 huahai_billing_login）仍是 huahai_billing_service 成员时角色保留，由部署另行处理；
-- 同一实例的别的库里还有授给它的对象时也保留（只打 NOTICE）。
-- 可重复执行（110 未执行时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（写法同 101 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '110 回退被拒绝：当前角色 % 不能绕过行级安全；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：有用量或放行记录时拒绝（110 未执行时表不存在，用 to_regclass 判断后再读）
DO $$
DECLARE
  usage_rows bigint := 0;
  authorization_rows bigint := 0;
BEGIN
  IF to_regclass('billing.usage_records') IS NOT NULL THEN
    SELECT count(*) INTO usage_rows FROM billing.usage_records;
  END IF;
  IF to_regclass('billing.authorizations') IS NOT NULL THEN
    SELECT count(*) INTO authorization_rows FROM billing.authorizations;
  END IF;
  IF usage_rows > 0 OR authorization_rows > 0 THEN
    RAISE EXCEPTION '110 回退被拒绝：还有用量记录 % 条、放行记录 % 条；回退会把它们一并删掉。确认不要时先导出备份、清空这两张表，然后重新回退',
      usage_rows, authorization_rows USING ERRCODE = '55000';
  END IF;
END $$;

DROP SCHEMA IF EXISTS billing CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_billing_service')
     AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m
                     JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
                     WHERE r.rolname = 'huahai_billing_service') THEN
    -- 同一实例的别的库里还有授给它的对象时保留角色（DROP ROLE 是实例级的），不让整个回退失败
    BEGIN
      DROP ROLE huahai_billing_service;
    EXCEPTION WHEN dependent_objects_still_exist THEN
      RAISE NOTICE '保留 huahai_billing_service：其他库仍有授权';
    END;
  END IF;
END $$;

COMMIT;
