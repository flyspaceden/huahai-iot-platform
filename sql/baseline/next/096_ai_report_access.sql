-- 096：承保基地 AI 分析报告第 1 期——保险公司、养殖公司、平台后台的读取函数与“重新生成”
--   （计划 docs/plans/INSURER_AI_REPORT_PHASE1_PLAN_20261205.md Task 9 与“数据约定 A”，
--   设计 docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md §4、§13.2）。
--
--   保险公司此刻可见的报告（内部函数 farm.insurer_ai_report_visible(p_insurer)，保险人员和平台预览共用）：
--     · 保险人员：p_insurer = farm.current_insurer()（按 farm.actor() 认人，大屏幕账号 actor 为空、不算；保险公司 ACTIVE）；
--     · 平台预览：p_insurer = farm.ai_report_preview_insurer(参数)，口径与 075 farm.insurer_preview 相同——只有
--       farm.platform_super_admin = 'true' 且 farm.admin_id 不为空（都由运行时核验电脑会话后写入）、保险公司存在且在用
--       才认，否则为空；没有别的途径让非平台人员以某家保险公司的身份看；
--     · 报告的授权未收回、此刻在有效期内、categories 含 DOCUMENTS（farm.insurer_grant_unit_rows 展开 + 时间条件，
--       展开同时要求养殖公司、基地、塘口在用）；
--     · 报告的 insured_from 等于授权此刻的 insured_from（平台改了保险期，旧保险期的报告随之消失）；
--     · 报告已有版本（看 latest_version 指向的最新版本，不看 state：重新生成进行中或失败 / 无数据时旧版照常可见；
--       从没出过版本的报告不可见）；最新版本的 unit_ids 不为空，且每一口都在这条授权此刻展开的单元里、属于报告的基地；
--     · 最新版本快照的 payload.categories 是数组，且是授权此刻 categories 的子集（关掉报告里任何一节对应的种类，
--       整份报告就不可见；没有这一栏的版本一律不可见）；
--     · 养殖公司、基地都不是测试数据（source_type <> 'TEST_GENERATOR' 且 data_truth <> 'TEST_ONLY'）。
--     任一条件不满足：列表里没有、取文件返回 NULL（接口层回 404）。
--   对外函数（属主 huahai_owner，只授 huahai_farm_runtime）：
--     farm.insurer_ai_reports() / farm.insurer_ai_report_asset(p_report)                 保险人员
--     farm.insurer_ai_reports_preview(p_insurer) / farm.insurer_ai_report_asset_preview(p_insurer, p_report)  平台预览
--     两组返回形状完全相同（内部共用 farm.insurer_ai_reports_of / farm.insurer_ai_report_asset_of）。
--   养殖公司（farm.company_ai_reports 与 farm.company_ai_report_asset_station，属主 huahai_owner，只授 huahai_farm_runtime）：
--     · 按 farm.company() 认公司；调用人须是这家公司的在用成员或公司负责人，且不在保险查看上下文（farm.insurer_id 为空）；
--     · 公司已开通（farm.company_ai_report_access.enabled）；只给已有版本且最新版带公司版文件的报告
--       （同样不看 state，重新生成期间旧版照常可见）；
--     · 同一基地可能有几家保险公司（几条授权）各出一串报告（保险期不同时窗口还会错开）；对公司只露一串
--       （内部函数 farm.company_ai_report_picked()，列表与取文件共用）：只算授权当前保险期的报告行（改了保险期，
--       旧保险期的报告对公司也消失）；按授权在这个基地最早一行（当前保险期）报告的建立时间排先后，
--       排在前面的授权的报告行（任何状态，有没有版本都算）占住与之重叠的同种类窗口，后面授权的这些窗口对公司永远
--       不出现；候选的最新版不带公司版时这个窗口就是没有，不拿后面的顶上。占位只看报告行，首次生成、重新生成
--       都不会换掉公司看到的那份。没被选中的报告，其公司版文件编号返回 NULL，免得公司数出有几家保险公司在看；
--     · 返回里没有任何保险字段（grant_id、insurer_id、insurer_no、保险公司名都不出现）；
--     · 取文件只认被选中报告最新版的公司版文件（AI_REPORT_COMPANY），保险公司版文件编号返回 NULL。
--     基地级的查看范围由接口层按返回的 station_id 再判断。
--   以上内部函数（insurer_ai_report_visible、ai_report_preview_insurer、insurer_ai_reports_of、insurer_ai_report_asset_of、
--   ai_report_member_company、company_ai_report_picked）属主 huahai_owner，不授给任何角色。
--
--   平台后台（属主 huahai_admin_rpc_owner，只授 huahai_admin_login；开头 admin_rpc.role_settings_actor()，
--   非平台超管 ROLE_FORBIDDEN）：
--   admin_rpc.insurer_ai_report_list(p_insurer_id) → {grants:[…], reports:[…]}（保险公司不存在 RESOURCE_NOT_FOUND）
--   admin_rpc.insurer_ai_report_regenerate(p_report_id, command_value)
--        → {report_id, state, job_id}；EMPTY / FAILED / READY 的报告建一条 ADMIN_REGENERATE 任务、报告改回 PENDING；
--        报告 PENDING 或已有未完成任务 CONFLICT；不存在 RESOURCE_NOT_FOUND；幂等与审计照 070（route_key
--        insurer.ai_report.regenerate，object_type ai_report）。
--   补充授权（只给 huahai_admin_rpc_owner）：报告三张表 SELECT；farm.ai_reports 的 UPDATE (state, updated_at)；
--     farm.ai_report_jobs 所需列的 INSERT。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；不授 BYPASSRLS。
-- 依赖 094（报告表、开关表、保险期两栏）、070（farm.insurer_grant_unit_rows、admin_rpc.insurer_command_key /
-- insurer_write_audit）、072（farm.current_insurer）；平台预览的会话设置口径照 075（不调用 075 的函数）；
-- 不依赖 095（与 095 先后执行、先后回退都可以）。
-- 不改表结构、不改已有函数、不改数据；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/096_ai_report_access_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：094 必须已执行
DO $$
BEGIN
  IF to_regclass('farm.ai_report_versions') IS NULL
     OR to_regprocedure('admin_rpc.company_ai_report_access_set(uuid,boolean,bigint,text,jsonb)') IS NULL THEN
    RAISE EXCEPTION '096 被拒绝：094 尚未执行，先执行 094' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 内部：某家保险公司此刻可见的报告（最新版本）；保险人员和平台预览共用 ─────────────────────
-- p_insurer 由调用方给定：保险人员那一支是 farm.current_insurer()，平台预览那一支是 farm.ai_report_preview_insurer()；
-- 为空时什么都不返回。本函数不授给任何角色，只在下面几个函数里调用。
CREATE OR REPLACE FUNCTION farm.insurer_ai_report_visible(p_insurer uuid)
RETURNS TABLE(report_id uuid, version int)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH live AS (
    SELECT r.grant_id, r.unit_id, r.station_id
    FROM farm.insurer_grant_unit_rows(p_insurer) r
    WHERE p_insurer IS NOT NULL AND r.valid_from <= now() AND now() < r.valid_until
      AND 'DOCUMENTS' = ANY (r.categories)
  )
  SELECT a.report_id, v.version
  FROM farm.ai_reports a
  JOIN farm.insurer_grants g ON g.grant_id = a.grant_id AND g.insurer_id = p_insurer
  JOIN farm.ai_report_versions v ON v.report_id = a.report_id AND v.version = a.latest_version
  JOIN iot.organizations o ON o.organization_id = a.organization_id
  JOIN iot.stations s ON s.station_id = a.station_id
  WHERE p_insurer IS NOT NULL AND a.insurer_id = p_insurer
    AND g.insured_from = a.insured_from
    AND o.source_type <> 'TEST_GENERATOR' AND o.data_truth <> 'TEST_ONLY'
    AND s.source_type <> 'TEST_GENERATOR' AND s.data_truth <> 'TEST_ONLY'
    AND pg_catalog.jsonb_typeof(v.payload -> 'categories') = 'array'
    AND (v.payload -> 'categories') <@ pg_catalog.to_jsonb(g.categories)
    AND cardinality(v.unit_ids) > 0
    AND NOT EXISTS (
      SELECT 1 FROM unnest(v.unit_ids) AS x(unit_id)
      WHERE NOT EXISTS (SELECT 1 FROM live l
                        WHERE l.grant_id = a.grant_id AND l.station_id = a.station_id AND l.unit_id = x.unit_id))
$$;
ALTER FUNCTION farm.insurer_ai_report_visible(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_report_visible(uuid) FROM PUBLIC;

-- ── 内部：平台预览认哪家保险公司 ────────────────────────────────────────────────────
-- 口径与 075 farm.insurer_preview 的 me 子句逐字相同：farm.platform_super_admin = 'true' 且 farm.admin_id 不为空
-- （都由运行时在核验电脑会话后写入），保险公司存在且在用，才返回 p_insurer；否则 NULL。不授给任何角色。
CREATE OR REPLACE FUNCTION farm.ai_report_preview_insurer(p_insurer uuid) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT i.insurer_id FROM farm.insurers i
  WHERE i.insurer_id = p_insurer AND i.status = 'ACTIVE'
    AND pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'
    AND nullif(pg_catalog.current_setting('farm.admin_id', true), '') IS NOT NULL
$$;
ALTER FUNCTION farm.ai_report_preview_insurer(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_preview_insurer(uuid) FROM PUBLIC;

-- ── 内部：某家保险公司的报告列表（保险人员和平台预览共用，返回形状完全相同） ─────────────────────
-- grants：此刻可见、已填保险期、含 DOCUMENTS 的授权 × 基地（基地里至少一口授权内在用塘；测试公司、测试基地不列，
-- 它们不会出报告）；供接口层算“下一期”。reports：此刻可见的报告，新的在前。p_insurer 为空时两栏都是空数组。
CREATE OR REPLACE FUNCTION farm.insurer_ai_reports_of(p_insurer uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH live AS (
    SELECT DISTINCT r.grant_id, r.organization_id, r.station_id
    FROM farm.insurer_grant_unit_rows(p_insurer) r
    WHERE p_insurer IS NOT NULL AND r.valid_from <= now() AND now() < r.valid_until
      AND 'DOCUMENTS' = ANY (r.categories)
  )
  SELECT pg_catalog.jsonb_build_object(
    'grants', coalesce((
      SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
          'grant_id', l.grant_id, 'organization_name', o.name, 'station_id', s.station_id, 'station_name', s.name,
          'insured_from', pg_catalog.to_char(g.insured_from, 'YYYY-MM-DD'),
          'insured_until', pg_catalog.to_char(g.insured_until, 'YYYY-MM-DD'))
        ORDER BY o.name, o.organization_id, s.name, s.station_id, l.grant_id)
      FROM live l
      JOIN farm.insurer_grants g ON g.grant_id = l.grant_id
      JOIN iot.organizations o ON o.organization_id = l.organization_id
      JOIN iot.stations s ON s.station_id = l.station_id
      WHERE g.insured_from IS NOT NULL
        AND o.source_type <> 'TEST_GENERATOR' AND o.data_truth <> 'TEST_ONLY'
        AND s.source_type <> 'TEST_GENERATOR' AND s.data_truth <> 'TEST_ONLY'), '[]'::jsonb),
    'reports', coalesce((
      SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
          'report_id', a.report_id, 'grant_id', a.grant_id, 'station_id', a.station_id,
          'kind', a.period_kind, 'index', a.period_index,
          'period_start', pg_catalog.to_char(a.period_start, 'YYYY-MM-DD'),
          'period_end', pg_catalog.to_char(a.period_end, 'YYYY-MM-DD'),
          'insurer_no', a.insurer_no, 'version', v.version, 'generated_at', v.created_at)
        ORDER BY a.period_start DESC, a.period_kind, a.report_id)
      FROM farm.insurer_ai_report_visible(p_insurer) x
      JOIN farm.ai_reports a ON a.report_id = x.report_id
      JOIN farm.ai_report_versions v ON v.report_id = x.report_id AND v.version = x.version), '[]'::jsonb))
$$;
ALTER FUNCTION farm.insurer_ai_reports_of(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_reports_of(uuid) FROM PUBLIC;

-- ── 内部：某家保险公司取保险公司版文件（此刻不可见一律 NULL；保险人员和平台预览共用） ───────────────
CREATE OR REPLACE FUNCTION farm.insurer_ai_report_asset_of(p_insurer uuid, p_report uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object('asset_id', m.asset_id, 'organization_id', m.organization_id,
                                       'content_type', m.content_type, 'byte_size', m.byte_size)
  FROM farm.insurer_ai_report_visible(p_insurer) x
  JOIN farm.ai_reports a ON a.report_id = x.report_id
  JOIN farm.ai_report_versions v ON v.report_id = x.report_id AND v.version = x.version
  JOIN farm.media_assets m ON m.asset_id = v.insurer_asset_id AND m.organization_id = a.organization_id
   AND m.upload_purpose = 'AI_REPORT_INSURER'
  WHERE x.report_id = p_report
$$;
ALTER FUNCTION farm.insurer_ai_report_asset_of(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_report_asset_of(uuid, uuid) FROM PUBLIC;

-- ── 保险公司：报告列表 / 取文件（按 farm.current_insurer() 认人） ─────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_ai_reports() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT farm.insurer_ai_reports_of((farm.current_insurer() ->> 'insurer_id')::uuid)
$$;
ALTER FUNCTION farm.insurer_ai_reports() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_reports() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_ai_reports() TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_ai_report_asset(p_report uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT farm.insurer_ai_report_asset_of((farm.current_insurer() ->> 'insurer_id')::uuid, p_report)
$$;
ALTER FUNCTION farm.insurer_ai_report_asset(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_report_asset(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_ai_report_asset(uuid) TO huahai_farm_runtime;

-- ── 平台预览：以 p_insurer 的身份看报告列表 / 取文件（认人口径见 farm.ai_report_preview_insurer） ──────────
-- 不是平台预览上下文、保险公司不存在或不在用：列表两栏为空数组、取文件 NULL。
CREATE OR REPLACE FUNCTION farm.insurer_ai_reports_preview(p_insurer uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT farm.insurer_ai_reports_of(farm.ai_report_preview_insurer(p_insurer))
$$;
ALTER FUNCTION farm.insurer_ai_reports_preview(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_reports_preview(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_ai_reports_preview(uuid) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_ai_report_asset_preview(p_insurer uuid, p_report uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT farm.insurer_ai_report_asset_of(farm.ai_report_preview_insurer(p_insurer), p_report)
$$;
ALTER FUNCTION farm.insurer_ai_report_asset_preview(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_report_asset_preview(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_ai_report_asset_preview(uuid, uuid) TO huahai_farm_runtime;

-- ── 内部：当前养殖公司（调用人是在用成员或负责人、不在保险查看上下文） ─────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_member_company() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT farm.company()
  WHERE farm.company() IS NOT NULL AND farm.actor() IS NOT NULL
    AND nullif(pg_catalog.current_setting('farm.insurer_id', true), '') IS NULL
    AND (EXISTS (SELECT 1 FROM farm.company_memberships m
                 WHERE m.organization_id = farm.company() AND m.user_id = farm.actor() AND m.status = 'ACTIVE')
         OR farm.current_actor_is_company_permission_owner())
$$;
ALTER FUNCTION farm.ai_report_member_company() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_member_company() FROM PUBLIC;

-- ── 内部：当前养殖公司（已开通）此刻能看的报告——“先来的那一串占住它的窗口” ─────────────────────────
-- 同一基地可能有几家保险公司（几条授权）各出一串报告；保险期起始日不同时窗口还会错开。对公司只露一串，
-- 免得从条数或重叠的日期看出有几家在看。规则（列表与取文件共用本函数）：
--   0. 只算授权当前保险期的报告行（报告 insured_from = 授权此刻的 insured_from）；平台改了保险期，旧保险期的行
--      不参与排位、不占位、不当候选（同保险公司一侧一样消失），免得同一授权新旧两串错开显示；
--   1. 每个基地，把在这个基地有报告行的授权按“它在这个基地最早一行报告的 created_at”排先后，同时刻按 grant_id
--      小的在前（报告行正常运行中不删，排位一旦定了就不变）；
--   2. 报告 R 是候选，当且仅当这个基地没有排位在它的授权之前的授权、同周期种类、窗口与 R 重叠（两头都算，
--      a.start <= b.end AND b.start <= a.end）的报告行——任何状态都算，没有版本的（PENDING / EMPTY / FAILED）也算；
--   3. 候选的最新版带属本公司的公司版文件（AI_REPORT_COMPANY）才给；不带则这个窗口对公司就是没有
--      （同只有一家保险公司、那期没出报告一样），不拿排位靠后的报告顶上。
-- 效果：前一串还在出时，后一串与之重叠的窗口永远不出现；前一串停了（收回、保险期结束），后一串此后不重叠的窗口
-- 才出现。占位只看报告行不看版本，所以首次生成、后台重新生成都不会换掉公司看到的那份。
-- 没被选中的报告，其公司版文件编号对公司一律返回 NULL。不授给任何角色。
CREATE OR REPLACE FUNCTION farm.company_ai_report_picked()
RETURNS TABLE(report_id uuid, version int)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH org AS (
    SELECT x.organization_id
    FROM farm.company_ai_report_access x
    WHERE x.organization_id = farm.ai_report_member_company() AND x.enabled
  ), mine AS (
    -- 只算授权当前保险期的报告行（报告的 insured_from 等于授权此刻的 insured_from）；旧保险期的行不排位、不占位、
    -- 不当候选，同保险公司一侧一样随之消失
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
ALTER FUNCTION farm.company_ai_report_picked() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_report_picked() FROM PUBLIC;

-- ── 养殖公司：报告列表（没开通 items 为空；没有任何保险字段；同一窗口只一条） ─────────────────────
CREATE OR REPLACE FUNCTION farm.company_ai_reports() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object(
    'enabled', EXISTS (SELECT 1 FROM farm.company_ai_report_access x
                       WHERE x.organization_id = farm.ai_report_member_company() AND x.enabled),
    'items', coalesce((
      SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
          'report_id', a.report_id, 'station_id', a.station_id, 'station_name', s.name,
          'kind', a.period_kind, 'index', a.period_index,
          'period_start', pg_catalog.to_char(a.period_start, 'YYYY-MM-DD'),
          'period_end', pg_catalog.to_char(a.period_end, 'YYYY-MM-DD'),
          'company_no', a.company_no, 'version', v.version, 'generated_at', v.created_at,
          'asset_id', v.company_asset_id)
        ORDER BY a.period_start DESC, s.name, a.station_id, a.period_kind, a.report_id)
      FROM farm.company_ai_report_picked() p
      JOIN farm.ai_reports a ON a.report_id = p.report_id
      JOIN farm.ai_report_versions v ON v.report_id = p.report_id AND v.version = p.version
      JOIN iot.stations s ON s.station_id = a.station_id AND s.organization_id = a.organization_id), '[]'::jsonb))
$$;
ALTER FUNCTION farm.company_ai_reports() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_reports() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_ai_reports() TO huahai_farm_runtime;

-- ── 养殖公司：公司版文件属于哪个基地（只认被选中那份报告最新版的公司版文件，其余一律 NULL） ──────────
CREATE OR REPLACE FUNCTION farm.company_ai_report_asset_station(p_asset uuid) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT a.station_id
  FROM farm.company_ai_report_picked() p
  JOIN farm.ai_reports a ON a.report_id = p.report_id
  JOIN farm.ai_report_versions v ON v.report_id = p.report_id AND v.version = p.version
  WHERE p_asset IS NOT NULL AND v.company_asset_id = p_asset
  LIMIT 1
$$;
ALTER FUNCTION farm.company_ai_report_asset_station(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_report_asset_station(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_ai_report_asset_station(uuid) TO huahai_farm_runtime;

-- ── 补充授权（只给后台函数属主） ──────────────────────────────────────────────────
GRANT SELECT ON TABLE farm.ai_reports, farm.ai_report_jobs, farm.ai_report_versions TO huahai_admin_rpc_owner;
GRANT UPDATE (state, updated_at) ON TABLE farm.ai_reports TO huahai_admin_rpc_owner;
GRANT INSERT (report_id, organization_id, status, reason, requested_by_admin)
  ON TABLE farm.ai_report_jobs TO huahai_admin_rpc_owner;

-- ── 平台后台：某家保险公司的授权（保险期）与报告 ─────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_ai_report_list(p_insurer_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object(
    'grants', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
          'grant_id', g.grant_id, 'organization_name', o.name,
          'insured_from', to_char(g.insured_from, 'YYYY-MM-DD'),
          'insured_until', to_char(g.insured_until, 'YYYY-MM-DD'),
          'status', CASE WHEN g.status = 'REVOKED' THEN 'REVOKED'
                         WHEN now() < g.valid_from THEN 'PENDING'
                         WHEN now() >= g.valid_until THEN 'EXPIRED'
                         ELSE 'ACTIVE' END,
          'valid_until', to_char((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1, 'YYYY-MM-DD'))
        ORDER BY g.created_at DESC, g.grant_id)
      FROM farm.insurer_grants g
      JOIN iot.organizations o ON o.organization_id = g.organization_id
      WHERE g.insurer_id = p_insurer_id), '[]'::jsonb),
    'reports', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
          'report_id', a.report_id, 'grant_id', a.grant_id, 'organization_name', o.name, 'station_name', s.name,
          'kind', a.period_kind, 'index', a.period_index,
          'period_start', to_char(a.period_start, 'YYYY-MM-DD'), 'period_end', to_char(a.period_end, 'YYYY-MM-DD'),
          'state', a.state, 'latest_version', a.latest_version, 'generated_at', v.created_at,
          'job_status', j.status, 'job_error', j.error,
          'has_company_version', coalesce(v.company_asset_id IS NOT NULL, false))
        ORDER BY a.period_start DESC, o.name, s.name, a.period_kind, a.report_id)
      FROM farm.ai_reports a
      JOIN iot.organizations o ON o.organization_id = a.organization_id
      JOIN iot.stations s ON s.station_id = a.station_id
      LEFT JOIN farm.ai_report_versions v ON v.report_id = a.report_id AND v.version = a.latest_version
      LEFT JOIN LATERAL (
        SELECT jb.status, jb.error FROM farm.ai_report_jobs jb
        WHERE jb.report_id = a.report_id ORDER BY jb.created_at DESC, jb.job_id LIMIT 1) j ON true
      WHERE a.insurer_id = p_insurer_id), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_ai_report_list(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_ai_report_list(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_ai_report_list(uuid) TO huahai_admin_login;

-- ── 平台后台：重新生成 ─────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_ai_report_regenerate(p_report_id uuid, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.ai_reports%ROWTYPE;
  new_job uuid;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_report_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.ai_report.regenerate', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.ai_report.regenerate', key_hash,
    encode(public.digest(jsonb_build_object('report_id', p_report_id)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.ai_reports a WHERE a.report_id = p_report_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.state NOT IN ('EMPTY', 'FAILED', 'READY')
     OR EXISTS (SELECT 1 FROM farm.ai_report_jobs j
                WHERE j.report_id = p_report_id AND j.status IN ('PENDING', 'RUNNING')) THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFLICT';
  END IF;
  -- 部分唯一索引 ai_report_one_open 兜底并发：撞上同样按 CONFLICT 处理
  BEGIN
    INSERT INTO farm.ai_report_jobs(report_id, organization_id, status, reason, requested_by_admin)
    VALUES (p_report_id, item.organization_id, 'PENDING', 'ADMIN_REGENERATE', actor)
    RETURNING job_id INTO new_job;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFLICT';
  END;
  UPDATE farm.ai_reports a SET state = 'PENDING', updated_at = now() WHERE a.report_id = p_report_id;
  result := jsonb_build_object('report_id', p_report_id, 'state', 'PENDING', 'job_id', new_job);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.ai_report.regenerate', key_hash, command_value, 'ai_report',
    p_report_id, item.organization_id, jsonb_build_object('report_id', p_report_id, 'state', item.state), result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.ai_report.regenerate', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_ai_report_regenerate(uuid, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_ai_report_regenerate(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_ai_report_regenerate(uuid, jsonb) TO huahai_admin_login;

COMMIT;
