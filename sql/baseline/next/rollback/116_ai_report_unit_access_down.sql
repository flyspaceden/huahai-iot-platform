-- 回退 116_ai_report_unit_access：删 farm.company_ai_reports_for_units / company_ai_report_asset_station_for_units /
-- company_ai_report_picked_any。不动 096 的函数，不删任何数据。
-- 回退顺序：先回代码（ai_report_company_api 不再调用这两个函数，回到只看手动开关），再执行本脚本；
-- 096 的回退要等本迁移回退后才放行（096 回退脚本的依赖守卫会拦）。
-- 若 116 之外还有函数引用这些函数（更晚的迁移），本脚本拒绝执行。可重复执行（116 未执行时是空操作）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname IN (
      'company_ai_reports_for_units', 'company_ai_report_asset_station_for_units', 'company_ai_report_picked_any'))
    AND (p.prosrc LIKE '%company_ai_reports_for_units%' OR p.prosrc LIKE '%company_ai_report_asset_station_for_units%'
         OR p.prosrc LIKE '%company_ai_report_picked_any%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '116 回退被拒绝：这些函数仍依赖 116 的函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.company_ai_report_asset_station_for_units(uuid, uuid[]);
DROP FUNCTION IF EXISTS farm.company_ai_reports_for_units(uuid[]);
DROP FUNCTION IF EXISTS farm.company_ai_report_picked_any();

COMMIT;
