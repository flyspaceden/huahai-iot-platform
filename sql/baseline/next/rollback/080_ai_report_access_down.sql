-- 回退 080_ai_report_access：删 farm.insurer_ai_reports / insurer_ai_report_asset / insurer_ai_reports_preview /
-- insurer_ai_report_asset_preview / insurer_ai_reports_of / insurer_ai_report_asset_of / insurer_ai_report_visible /
-- ai_report_preview_insurer / company_ai_reports / company_ai_report_asset_station / company_ai_report_picked /
-- ai_report_member_company、admin_rpc.insurer_ai_report_list / insurer_ai_report_regenerate；收回 080 补给 huahai_admin_rpc_owner 的报告三张表权限。
-- 不删任何数据：报告、版本、任务（含后台“重新生成”建的任务）都留在 078 的表里。
-- 只删本迁移自己的函数，与 079 无关：080 在 079 之前或之后回退都可以；078 的回退要等 079、080 都回退后才放行。
-- 回退顺序：先回代码（保险 / 公司报告接口、后台报告页），再执行本脚本。若 080 之外还有函数引用本迁移的函数
-- （更晚的迁移），本脚本拒绝执行。
-- 不涉及历史投影函数指纹契约。可重复执行（080 未执行时只做一遍空操作；078 未执行时跳过收回表权限）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：080 之外的函数若还引用这些函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname IN (
      'insurer_ai_reports', 'insurer_ai_report_asset', 'insurer_ai_reports_preview', 'insurer_ai_report_asset_preview',
      'insurer_ai_reports_of', 'insurer_ai_report_asset_of', 'insurer_ai_report_visible', 'ai_report_preview_insurer',
      'company_ai_reports', 'company_ai_report_asset_station', 'company_ai_report_picked', 'ai_report_member_company'))
    AND NOT (n.nspname = 'admin_rpc' AND p.proname IN ('insurer_ai_report_list', 'insurer_ai_report_regenerate'))
    AND (p.prosrc LIKE '%insurer_ai_report%' OR p.prosrc LIKE '%company_ai_reports%'
         OR p.prosrc LIKE '%company_ai_report_asset_station%' OR p.prosrc LIKE '%company_ai_report_picked%'
         OR p.prosrc LIKE '%ai_report_member_company%' OR p.prosrc LIKE '%ai_report_preview_insurer%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '080 回退被拒绝：这些函数仍依赖 080 的函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS admin_rpc.insurer_ai_report_regenerate(uuid, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_ai_report_list(uuid);
DROP FUNCTION IF EXISTS farm.company_ai_report_asset_station(uuid);
DROP FUNCTION IF EXISTS farm.company_ai_reports();
DROP FUNCTION IF EXISTS farm.company_ai_report_picked();
DROP FUNCTION IF EXISTS farm.ai_report_member_company();
DROP FUNCTION IF EXISTS farm.insurer_ai_report_asset_preview(uuid, uuid);
DROP FUNCTION IF EXISTS farm.insurer_ai_reports_preview(uuid);
DROP FUNCTION IF EXISTS farm.insurer_ai_report_asset(uuid);
DROP FUNCTION IF EXISTS farm.insurer_ai_reports();
DROP FUNCTION IF EXISTS farm.insurer_ai_report_asset_of(uuid, uuid);
DROP FUNCTION IF EXISTS farm.insurer_ai_reports_of(uuid);
DROP FUNCTION IF EXISTS farm.ai_report_preview_insurer(uuid);
DROP FUNCTION IF EXISTS farm.insurer_ai_report_visible(uuid);

DO $$
BEGIN
  IF to_regclass('farm.ai_reports') IS NOT NULL THEN
    REVOKE INSERT (report_id, organization_id, status, reason, requested_by_admin)
      ON TABLE farm.ai_report_jobs FROM huahai_admin_rpc_owner;
    REVOKE UPDATE (state, updated_at) ON TABLE farm.ai_reports FROM huahai_admin_rpc_owner;
    REVOKE SELECT ON TABLE farm.ai_reports, farm.ai_report_jobs, farm.ai_report_versions FROM huahai_admin_rpc_owner;
  END IF;
END $$;

COMMIT;
