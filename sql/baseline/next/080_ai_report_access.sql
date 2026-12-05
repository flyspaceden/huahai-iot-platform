-- 080：承保基地 AI 分析报告第 1 期——保险公司、养殖公司、平台后台的读取函数与“重新生成”
--   （计划 docs/plans/INSURER_AI_REPORT_PHASE1_PLAN_20261205.md Task 9 与“数据约定 A”，
--   设计 docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md §4、§13.2）。
--
--   保险公司此刻可见的报告（farm.insurer_ai_reports 与 farm.insurer_ai_report_asset 共用，内部函数
--   farm.insurer_ai_report_visible()）：
--     · 调用人是这家保险公司的在用人员（farm.current_insurer()：按 farm.actor() 认人，大屏幕账号 actor 为空、不算）；
--       保险公司 ACTIVE；
--     · 报告的授权未收回、此刻在有效期内、categories 含 DOCUMENTS（farm.insurer_grant_unit_rows 展开 + 时间条件，
--       展开同时要求养殖公司、基地、塘口在用）；
--     · 报告的 insured_from 等于授权此刻的 insured_from（平台改了保险期，旧保险期的报告随之消失）；
--     · 报告已有版本（看 latest_version 指向的最新版本，不看 state：重新生成进行中或失败 / 无数据时旧版照常可见；
--       从没出过版本的报告不可见）；最新版本的 unit_ids 不为空，且每一口都在这条授权此刻展开的单元里、属于报告的基地；
--     · 最新版本快照的 payload.categories 是数组，且是授权此刻 categories 的子集（关掉报告里任何一节对应的种类，
--       整份报告就不可见；没有这一栏的版本一律不可见）；
--     · 养殖公司、基地都不是测试数据（source_type <> 'TEST_GENERATOR' 且 data_truth <> 'TEST_ONLY'）。
--     任一条件不满足：列表里没有、取文件返回 NULL（接口层回 404）。
--   养殖公司（farm.company_ai_reports 与 farm.company_ai_report_asset_station）：
--     · 按 farm.company() 认公司；调用人须是这家公司的在用成员或公司负责人，且不在保险查看上下文（farm.insurer_id 为空）；
--     · 公司已开通（farm.company_ai_report_access.enabled）；只给已有版本且最新版带公司版文件的报告
--       （同样不看 state，重新生成期间旧版照常可见）；
--     · 返回里没有任何保险字段（grant_id、insurer_id、insurer_no、保险公司名都不出现）；
--     · 取文件只认最新版的公司版文件（AI_REPORT_COMPANY），保险公司版文件编号返回 NULL。
--     基地级的查看范围由接口层按返回的 station_id 再判断。
--   以上四个函数属主 huahai_owner，只授 huahai_farm_runtime。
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
-- 依赖 078（报告表、开关表、保险期两栏）、070（farm.insurer_grant_unit_rows、admin_rpc.insurer_command_key /
-- insurer_write_audit）、072（farm.current_insurer）；不依赖 079（与 079 先后执行、先后回退都可以）。
-- 不改表结构、不改已有函数、不改数据；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/080_ai_report_access_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：078 必须已执行
DO $$
BEGIN
  IF to_regclass('farm.ai_report_versions') IS NULL
     OR to_regprocedure('admin_rpc.company_ai_report_access_set(uuid,boolean,bigint,text,jsonb)') IS NULL THEN
    RAISE EXCEPTION '080 被拒绝：078 尚未执行，先执行 078' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 内部：当前保险人员此刻可见的报告（最新版本） ─────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_ai_report_visible()
RETURNS TABLE(report_id uuid, version int)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT (farm.current_insurer() ->> 'insurer_id')::uuid AS insurer_id
  ), live AS (
    SELECT r.grant_id, r.unit_id, r.station_id
    FROM me CROSS JOIN LATERAL farm.insurer_grant_unit_rows(me.insurer_id) r
    WHERE me.insurer_id IS NOT NULL AND r.valid_from <= now() AND now() < r.valid_until
      AND 'DOCUMENTS' = ANY (r.categories)
  )
  SELECT a.report_id, v.version
  FROM me
  JOIN farm.ai_reports a ON a.insurer_id = me.insurer_id
  JOIN farm.insurer_grants g ON g.grant_id = a.grant_id AND g.insurer_id = me.insurer_id
  JOIN farm.ai_report_versions v ON v.report_id = a.report_id AND v.version = a.latest_version
  JOIN iot.organizations o ON o.organization_id = a.organization_id
  JOIN iot.stations s ON s.station_id = a.station_id
  WHERE g.insured_from = a.insured_from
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
ALTER FUNCTION farm.insurer_ai_report_visible() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_report_visible() FROM PUBLIC;

-- ── 保险公司：报告列表 ───────────────────────────────────────────────────────────
-- grants：此刻可见、已填保险期、含 DOCUMENTS 的授权 × 基地（基地里至少一口授权内在用塘；测试公司、测试基地不列，
-- 它们不会出报告）；供接口层算“下一期”。reports：此刻可见的报告，新的在前。
CREATE OR REPLACE FUNCTION farm.insurer_ai_reports() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT (farm.current_insurer() ->> 'insurer_id')::uuid AS insurer_id
  ), live AS (
    SELECT DISTINCT r.grant_id, r.organization_id, r.station_id
    FROM me CROSS JOIN LATERAL farm.insurer_grant_unit_rows(me.insurer_id) r
    WHERE me.insurer_id IS NOT NULL AND r.valid_from <= now() AND now() < r.valid_until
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
      FROM farm.insurer_ai_report_visible() x
      JOIN farm.ai_reports a ON a.report_id = x.report_id
      JOIN farm.ai_report_versions v ON v.report_id = x.report_id AND v.version = x.version), '[]'::jsonb))
$$;
ALTER FUNCTION farm.insurer_ai_reports() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_reports() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_ai_reports() TO huahai_farm_runtime;

-- ── 保险公司：取保险公司版文件（此刻不可见一律 NULL） ─────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_ai_report_asset(p_report uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object('asset_id', m.asset_id, 'organization_id', m.organization_id,
                                       'content_type', m.content_type, 'byte_size', m.byte_size)
  FROM farm.insurer_ai_report_visible() x
  JOIN farm.ai_reports a ON a.report_id = x.report_id
  JOIN farm.ai_report_versions v ON v.report_id = x.report_id AND v.version = x.version
  JOIN farm.media_assets m ON m.asset_id = v.insurer_asset_id AND m.organization_id = a.organization_id
   AND m.upload_purpose = 'AI_REPORT_INSURER'
  WHERE x.report_id = p_report
$$;
ALTER FUNCTION farm.insurer_ai_report_asset(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_ai_report_asset(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_ai_report_asset(uuid) TO huahai_farm_runtime;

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

-- ── 养殖公司：报告列表（没开通 items 为空；没有任何保险字段） ─────────────────────────────
CREATE OR REPLACE FUNCTION farm.company_ai_reports() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH org AS (
    SELECT farm.ai_report_member_company() AS organization_id
  ), opened AS (
    SELECT org.organization_id FROM org
    JOIN farm.company_ai_report_access x ON x.organization_id = org.organization_id AND x.enabled
  )
  SELECT pg_catalog.jsonb_build_object(
    'enabled', EXISTS (SELECT 1 FROM opened),
    'items', coalesce((
      SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
          'report_id', a.report_id, 'station_id', a.station_id, 'station_name', s.name,
          'kind', a.period_kind, 'index', a.period_index,
          'period_start', pg_catalog.to_char(a.period_start, 'YYYY-MM-DD'),
          'period_end', pg_catalog.to_char(a.period_end, 'YYYY-MM-DD'),
          'company_no', a.company_no, 'version', v.version, 'generated_at', v.created_at,
          'asset_id', v.company_asset_id)
        ORDER BY a.period_start DESC, s.name, a.station_id, a.period_kind, a.report_id)
      FROM opened
      JOIN farm.ai_reports a ON a.organization_id = opened.organization_id
      JOIN farm.ai_report_versions v ON v.report_id = a.report_id AND v.version = a.latest_version
      JOIN iot.stations s ON s.station_id = a.station_id AND s.organization_id = a.organization_id
      WHERE v.company_asset_id IS NOT NULL), '[]'::jsonb))
$$;
ALTER FUNCTION farm.company_ai_reports() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_ai_reports() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_ai_reports() TO huahai_farm_runtime;

-- ── 养殖公司：公司版文件属于哪个基地（不是本公司开通后某份报告最新版的公司版文件一律 NULL） ──────────
CREATE OR REPLACE FUNCTION farm.company_ai_report_asset_station(p_asset uuid) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT a.station_id
  FROM (SELECT farm.ai_report_member_company() AS organization_id) org
  JOIN farm.company_ai_report_access x ON x.organization_id = org.organization_id AND x.enabled
  JOIN farm.ai_reports a ON a.organization_id = org.organization_id
  JOIN farm.ai_report_versions v ON v.report_id = a.report_id AND v.version = a.latest_version
  JOIN farm.media_assets m ON m.asset_id = v.company_asset_id AND m.organization_id = a.organization_id
   AND m.upload_purpose = 'AI_REPORT_COMPANY'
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
