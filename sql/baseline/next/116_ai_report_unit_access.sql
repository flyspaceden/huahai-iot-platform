-- 116：公司版承保基地 AI 分析报告——“报告涉及的塘和地块里至少有一个已开通 AI 会员”也能看
--   （计划 docs/plans/AI_BILLING_PHASE2_PLAN_20261209 Task 10；设计 docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md 第 10 节）。
--
--   096 的 farm.company_ai_reports() / farm.company_ai_report_asset_station() 只在平台手动开关
--   （farm.company_ai_report_access.enabled）开着时给东西；运行账号读不到报告三张表（094 REVOKE），
--   报告涉及哪些塘和地块只在 farm.ai_report_versions.unit_ids 里。所以另加两个对外函数，096 一字不改：
--     farm.company_ai_reports_for_units(p_units uuid[]) → 形状同 farm.company_ai_reports()；
--     farm.company_ai_report_asset_station_for_units(p_asset uuid, p_units uuid[]) → 同 farm.company_ai_report_asset_station()。
--   放行条件：开关开着，或者被选中那份报告最新版的 unit_ids 与 p_units 有交集；p_units 为 NULL 或空时只看开关。
--   p_units 由接口层从收费服务的已开通对象得来（只在总开关为 OBSERVE / ENFORCE 时传；METER_ONLY、收费服务没接或
--   连不上时接口层不调本函数，和第一期一样只看开关）。公司仍只看得到自己公司、被选中的那串（同 096）。
--   enabled：开关开着，或者至少有一份报告放行。
--   公司照 096 由 farm.ai_report_member_company() 认（按 farm.company()；调用人须是在用成员或负责人、不在保险查看上下文），
--   不从参数取。“同一基地只露一串”照 096 farm.company_ai_report_picked() 的排位规则，只是不看开关：
--   新内部函数 farm.company_ai_report_picked_any()（不授给任何角色）。
--   注意：它是 096 farm.company_ai_report_picked() 的孪生副本（除去开关条件逐字相同），改排位规则时两处必须一起改；
--   tests/farm/test_ai_report_096_postgres.py::test_116_picked_any_matches_096_picked_when_switch_on 校验两者一致。
--   这两个 *_for_units 函数里，数据库不再独自把守手动开关：开关关着时放不放行取决于接口层传进来的 p_units
--   （接口层只在收费总开关 OBSERVE / ENFORCE 时传已开通对象）。096 的两个原函数仍只认开关。
--   对外函数属主 huahai_owner，SECURITY DEFINER + search_path=pg_catalog + 全限定名，REVOKE PUBLIC，只授 huahai_farm_runtime
--   （与 096 的两个公司函数相同）。给保险公司的那份不受影响。
-- 依赖 096（farm.ai_report_member_company、farm.company_ai_reports）。不改表、不改已有函数、不改数据。可重复执行。
-- 回退：sql/baseline/next/rollback/116_ai_report_unit_access_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：096 必须已执行
DO $$
BEGIN
  IF to_regprocedure('farm.ai_report_member_company()') IS NULL
     OR to_regprocedure('farm.company_ai_reports()') IS NULL THEN
    RAISE EXCEPTION '116 被拒绝：096 尚未执行，先执行 096' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 内部：当前养殖公司此刻被选中的报告（规则同 096 farm.company_ai_report_picked()，只是不看开关） ─────────
CREATE OR REPLACE FUNCTION farm.company_ai_report_picked_any()
RETURNS TABLE(report_id uuid, version int)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH org AS (
    SELECT farm.ai_report_member_company() AS organization_id
  ), mine AS (
    SELECT a.* FROM farm.ai_reports a
    JOIN org ON a.organization_id = org.organization_id
    JOIN farm.insurer_grants g ON g.grant_id = a.grant_id AND g.insured_from = a.insured_from
  ), ranked AS (
    SELECT m.station_id, m.grant_id, min(m.created_at) AS first_at
    FROM mine m GROUP BY m.station_id, m.grant_id
  )
  SELECT a.report_id, v.version
  FROM mine a
  JOIN ranked ra ON ra.station_id = a.station_id AND ra.grant_id = a.grant_id
  JOIN farm.ai_report_versions v ON v.report_id = a.report_id AND v.version = a.latest_version
  JOIN farm.media_assets m ON m.asset_id = v.company_asset_id AND m.organization_id = a.organization_id
   AND m.upload_purpose = 'AI_REPORT_COMPANY'
  WHERE NOT EXISTS (
    SELECT 1 FROM mine b
    JOIN ranked rb ON rb.station_id = b.station_id AND rb.grant_id = b.grant_id
    WHERE b.station_id = a.station_id AND b.period_kind = a.period_kind
      AND (rb.first_at, rb.grant_id) < (ra.first_at, ra.grant_id)
      AND b.period_start <= a.period_end AND a.period_start <= b.period_end)
$$;
ALTER FUNCTION farm.company_ai_report_picked_any() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_report_picked_any() FROM PUBLIC;

-- ── 养殖公司：报告列表（开关开着，或涉及的塘 / 地块里至少一个在 p_units 里） ─────────────────────────
CREATE OR REPLACE FUNCTION farm.company_ai_reports_for_units(p_units uuid[]) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH sw AS (
    SELECT EXISTS (SELECT 1 FROM farm.company_ai_report_access x
                   WHERE x.organization_id = farm.ai_report_member_company() AND x.enabled) AS enabled
  ), shown AS (
    SELECT a.report_id, a.station_id, s.name AS station_name, a.period_kind, a.period_index, a.period_start,
           a.period_end, a.company_no, v.version, v.created_at, v.company_asset_id
    FROM farm.company_ai_report_picked_any() p
    JOIN farm.ai_reports a ON a.report_id = p.report_id
    JOIN farm.ai_report_versions v ON v.report_id = p.report_id AND v.version = p.version
    JOIN iot.stations s ON s.station_id = a.station_id AND s.organization_id = a.organization_id
    CROSS JOIN sw
    WHERE sw.enabled OR v.unit_ids OPERATOR(pg_catalog.&&) p_units
  )
  SELECT pg_catalog.jsonb_build_object(
    'enabled', sw.enabled OR EXISTS (SELECT 1 FROM shown),
    'items', coalesce((
      SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
          'report_id', r.report_id, 'station_id', r.station_id, 'station_name', r.station_name,
          'kind', r.period_kind, 'index', r.period_index,
          'period_start', pg_catalog.to_char(r.period_start, 'YYYY-MM-DD'),
          'period_end', pg_catalog.to_char(r.period_end, 'YYYY-MM-DD'),
          'company_no', r.company_no, 'version', r.version, 'generated_at', r.created_at,
          'asset_id', r.company_asset_id)
        ORDER BY r.period_start DESC, r.station_name, r.station_id, r.period_kind, r.report_id)
      FROM shown r), '[]'::jsonb))
  FROM sw
$$;
ALTER FUNCTION farm.company_ai_reports_for_units(uuid[]) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_reports_for_units(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_ai_reports_for_units(uuid[]) TO huahai_farm_runtime;

-- ── 养殖公司：公司版文件属于哪个基地（同上的放行条件；其余一律 NULL） ─────────────────────────────
CREATE OR REPLACE FUNCTION farm.company_ai_report_asset_station_for_units(p_asset uuid, p_units uuid[]) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT a.station_id
  FROM farm.company_ai_report_picked_any() p
  JOIN farm.ai_reports a ON a.report_id = p.report_id
  JOIN farm.ai_report_versions v ON v.report_id = p.report_id AND v.version = p.version
  WHERE p_asset IS NOT NULL AND v.company_asset_id = p_asset
    AND (EXISTS (SELECT 1 FROM farm.company_ai_report_access x
                 WHERE x.organization_id = farm.ai_report_member_company() AND x.enabled)
         OR v.unit_ids OPERATOR(pg_catalog.&&) p_units)
  LIMIT 1
$$;
ALTER FUNCTION farm.company_ai_report_asset_station_for_units(uuid, uuid[]) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_report_asset_station_for_units(uuid, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_ai_report_asset_station_for_units(uuid, uuid[]) TO huahai_farm_runtime;

COMMIT;
