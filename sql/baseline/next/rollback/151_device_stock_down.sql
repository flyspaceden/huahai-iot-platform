-- 回退 151_device_stock：删除 admin_rpc.stock_* 函数、schema stock（连同表、视图、函数）和角色 huahai_stock_recognition。
-- 拒绝执行的情形：
--   · stock.receipts、stock.shipments（含作废的）或配件盘点 stock.part_adjustments 有任何一行：那以后只退代码，不退数据库；
--   · huahai_stock_recognition 还有可登录的成员：先停识别服务、删掉登录账号。
-- 型号、零售客户、还没用掉的单据会一并删掉，并打 NOTICE 说明条数。审计日志和幂等记录里 stock.* 的行、billing.features 里的 STOCK_DOCUMENT 保留不动（已有用量要靠它显示名称）。
-- 回退顺序：先回代码（后台、网页、识别服务），再执行本脚本。
-- 同一实例的别的库里还有授给这个角色的对象时保留角色（只打 NOTICE）。
-- 可重复执行（151 未执行时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
DECLARE
  t text;
  n bigint;
BEGIN
  FOREACH t IN ARRAY ARRAY['receipts', 'shipments', 'part_adjustments', 'models', 'customers', 'documents'] LOOP
    IF to_regclass('stock.' || t) IS NOT NULL THEN
      -- 先锁住再数，数完到删表之间不会有新单进来
      EXECUTE format('LOCK TABLE stock.%I IN ACCESS EXCLUSIVE MODE', t);
      EXECUTE format('SELECT count(*) FROM stock.%I', t) INTO n;
      IF n > 0 AND t IN ('receipts', 'shipments', 'part_adjustments') THEN
        RAISE EXCEPTION '151 回退被拒绝：stock.% 还有 % 条记录，只退代码、不退数据库', t, n USING ERRCODE = '55000';
      ELSIF n > 0 THEN
        RAISE NOTICE '151 回退：stock.% 的 % 条数据一并删除', t, n;
      END IF;
    END IF;
  END LOOP;
END $$;

DO $$
DECLARE
  logins text;
BEGIN
  SELECT string_agg(member.rolname, '、') INTO logins
  FROM pg_catalog.pg_auth_members m
  JOIN pg_catalog.pg_roles parent ON parent.oid = m.roleid
  JOIN pg_catalog.pg_roles member ON member.oid = m.member
  WHERE parent.rolname = 'huahai_stock_recognition' AND member.rolcanlogin AND NOT member.rolsuper;
  IF logins IS NOT NULL THEN
    RAISE EXCEPTION '151 回退被拒绝：登录账号 % 还在用 huahai_stock_recognition，先停识别服务并删掉登录账号', logins
      USING ERRCODE = '55000';
  END IF;
END $$;

DO $$
DECLARE
  f regprocedure;
BEGIN
  FOR f IN SELECT p.oid FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname = 'admin_rpc' AND p.proname LIKE 'stock\_%' LOOP
    EXECUTE format('DROP FUNCTION %s', f);
  END LOOP;
END $$;
DROP SCHEMA IF EXISTS stock CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_stock_recognition') THEN
    BEGIN
      DROP ROLE huahai_stock_recognition;
    EXCEPTION WHEN dependent_objects_still_exist THEN
      RAISE NOTICE '保留 huahai_stock_recognition：其他库仍有授权';
    END;
  END IF;
END $$;

COMMIT;
