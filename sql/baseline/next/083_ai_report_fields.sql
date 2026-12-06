-- 083：地块底座第 2 期——AI 分析报告加上地块
--   （计划 docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md Task 10 与“数据约定 A”的 083；
--   作物名按补充 docs/plans/INSURER_FIELD_CROPS_ADDENDUM_20261205.md“A'”从 farm.crops 连表取）。
--
--   已核对：这两个函数在 079 之后没有被重定义过（080、081、082 都没有改它们；基线快照
--   sql/baseline/live_schema_before_20261114.sql 里没有它们），现行定义即 079_ai_report_worker.sql 的原文。
--   下面两个函数逐字继承 079 的原文，只改写明的几处：
--
--   farm.ai_report_scope_units(p_grant, p_station)   只改一处：u.unit_type = 'POND' → u.unit_type IN ('POND','FIELD')。
--        “可出报告”的条件因此从“至少有一口在用的塘”变成“至少有一个在用的塘或地块”。
--        farm.ai_report_grants / farm.ai_report_enqueue / farm.ai_report_job_scope / farm.ai_report_finish 和
--        两个读数函数都经这个内部函数判断范围，跟着变，本迁移不重写它们（计划写的“重定义 grants、enqueue”
--        在这里由改内部函数一处完成，结果相同）。返回列不变（unit_id, name, code）。
--        公司仍须是水产养殖（070 的 farm.insurer_grant_unit_rows），不新增公司类型。
--   farm.ai_report_context(p_job, p_token)            只改 units 每项的内容：在 unit_id / name / code 之外多
--        unit_type（POND / FIELD）、crop_code、crop_name（从 farm.crops 连表取）、soil_texture（SAND / LOAM / CLAY）、
--        field_capacity_pct（文本，如 "32.00"）；塘口和没填档案的地块后四项为 null。排序、其余键不变。
--        地块档案 farm.field_profiles 开了强制行级安全（organization_id = farm.company()），本函数在任务会话里调用，
--        只读得到本公司的档案。
--   属主、SECURITY DEFINER、search_path、授权照旧（scope_units 不授运行账号；context 只授 huahai_farm_runtime）。
--
-- 依赖 079（两个函数的原文）、081（farm.field_profiles、farm.crops）；前置检查见下。不改表、不改数据；
-- 不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/083_ai_report_fields_down.sql（两个函数还原为 079 原文）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：079 和 081 必须已执行
DO $$
BEGIN
  IF to_regprocedure('farm.ai_report_context(uuid,uuid)') IS NULL
     OR to_regprocedure('farm.ai_report_scope_units(uuid,uuid)') IS NULL THEN
    RAISE EXCEPTION '083 被拒绝：079 尚未执行，先执行 079' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.field_profiles') IS NULL OR to_regclass('farm.crops') IS NULL THEN
    RAISE EXCEPTION '083 被拒绝：081 尚未执行，先执行 081' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 内部：可出报告时，授权在这个基地的在用塘口和地块 ──────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_scope_units(p_grant uuid, p_station uuid)
RETURNS TABLE(unit_id uuid, name text, code text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT u.unit_id, u.name, u.code
  FROM farm.insurer_grants g
  JOIN farm.insurers i ON i.insurer_id = g.insurer_id AND i.status = 'ACTIVE'
  JOIN iot.organizations o ON o.organization_id = g.organization_id
   AND o.source_type <> 'TEST_GENERATOR' AND o.data_truth <> 'TEST_ONLY'
  JOIN iot.stations s ON s.station_id = p_station AND s.organization_id = g.organization_id
   AND s.source_type <> 'TEST_GENERATOR' AND s.data_truth <> 'TEST_ONLY'
  -- 070 的展开已限定：授权未收回、公司在用且是水产养殖、基地在用、单元在用
  -- 083：塘口和地块都算
  JOIN farm.insurer_grant_unit_rows(g.insurer_id) r ON r.grant_id = g.grant_id AND r.station_id = s.station_id
  JOIN farm.production_units u ON u.unit_id = r.unit_id AND u.unit_type IN ('POND', 'FIELD')
  WHERE g.grant_id = p_grant AND g.organization_id = farm.company() AND g.status = 'ACTIVE'
    AND g.insured_from IS NOT NULL AND 'DOCUMENTS' = ANY (g.categories)
$$;
ALTER FUNCTION farm.ai_report_scope_units(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_scope_units(uuid, uuid) FROM PUBLIC;

-- ── 取数上下文 ───────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_context(p_job uuid, p_token uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  r farm.ai_reports%ROWTYPE;
  g farm.insurer_grants%ROWTYPE;
  l record;
  v_units jsonb;
BEGIN
  SELECT * INTO l FROM farm.ai_report_job_scope(p_job, p_token);
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
  SELECT x.* INTO r FROM farm.ai_reports x JOIN farm.ai_report_jobs j ON j.report_id = x.report_id
  WHERE j.job_id = p_job;
  SELECT * INTO g FROM farm.insurer_grants x WHERE x.grant_id = r.grant_id;
  -- 083：每项多 unit_type 和地块档案（作物名从 farm.crops 取）；塘口和没填档案的地块后四项为 null
  SELECT jsonb_agg(jsonb_build_object('unit_id', u.unit_id, 'name', u.name, 'code', u.code,
                                      'unit_type', pu.unit_type,
                                      'crop_code', CASE WHEN pu.unit_type = 'FIELD' THEN fp.crop_code END,
                                      'crop_name', CASE WHEN pu.unit_type = 'FIELD' THEN c.name END,
                                      'soil_texture', CASE WHEN pu.unit_type = 'FIELD' THEN fp.soil_texture END,
                                      'field_capacity_pct',
                                      CASE WHEN pu.unit_type = 'FIELD' THEN fp.field_capacity_pct::text END)
                   ORDER BY u.name, u.unit_id)
  INTO v_units FROM farm.ai_report_scope_units(r.grant_id, r.station_id) u
  JOIN farm.production_units pu ON pu.unit_id = u.unit_id
  LEFT JOIN farm.field_profiles fp ON fp.organization_id = r.organization_id AND fp.unit_id = u.unit_id
  LEFT JOIN farm.crops c ON c.crop_code = fp.crop_code
  WHERE u.unit_id = ANY (l.unit_ids);
  IF v_units IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN jsonb_build_object(
    'station', (SELECT jsonb_build_object('station_id', s.station_id, 'name', s.name, 'time_zone', 'Asia/Shanghai')
                FROM iot.stations s WHERE s.station_id = r.station_id),
    'insurer_name', (SELECT i.name FROM farm.insurers i WHERE i.insurer_id = r.insurer_id),
    'company_name', (SELECT o.name FROM iot.organizations o WHERE o.organization_id = r.organization_id),
    'company_enabled', coalesce((SELECT a.enabled FROM farm.company_ai_report_access a
                                 WHERE a.organization_id = r.organization_id), false),
    'categories', to_jsonb(g.categories),
    'units', v_units,
    'weather_versions', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
               'version', p.version, 'observed_point_ids', to_jsonb(p.observed_point_ids),
               'from_ms', greatest((extract(epoch FROM p.updated_at) * 1000)::bigint, l.period_from_ms),
               'until_ms', CASE WHEN p.next_at = 'infinity'::timestamptz THEN l.period_until_ms
                                ELSE least((extract(epoch FROM p.next_at) * 1000)::bigint, l.period_until_ms) END)
             ORDER BY p.updated_at, p.version)
      FROM (SELECT v.version, v.observed_point_ids, v.updated_at,
                   lead(v.updated_at, 1, 'infinity'::timestamptz) OVER (ORDER BY v.updated_at, v.version) AS next_at
            FROM farm.alert_weather_source_versions v
            WHERE v.organization_id = r.organization_id AND v.station_id = r.station_id
              AND v.updated_at <= l.data_cutoff_at) p
      WHERE p.next_at > p.updated_at  -- 同一时刻的多个版本只取最后一个，不给零宽的窗口
        AND (extract(epoch FROM p.updated_at) * 1000)::bigint < l.period_until_ms
        AND (p.next_at = 'infinity'::timestamptz OR (extract(epoch FROM p.next_at) * 1000)::bigint > l.period_from_ms)),
      '[]'::jsonb));
END
$$;
ALTER FUNCTION farm.ai_report_context(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_context(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_context(uuid, uuid) TO huahai_farm_runtime;

COMMIT;
