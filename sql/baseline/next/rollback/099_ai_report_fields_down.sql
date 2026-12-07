-- 回退 099_ai_report_fields：farm.ai_report_scope_units 与 farm.ai_report_context 还原为 095 的原文
-- （只认 POND；context 的 units 每项只有 unit_id / name / code），属主与授权不变。不改表、不删数据：
-- 已生成的报告和版本（含地块的）留在 094 的表里，查看时的授权核对（096）不按单元类型判断，照常可见；
-- 回退后只有地块、没有在用塘口的基地不再出新报告，这类报告正在跑的任务会因 context 报 RESOURCE_NOT_FOUND 记失败。
-- 拒绝执行的情形：
--   · 执行角色不能改这两个函数（既不是超级用户、也不是 huahai_owner 的成员）：CREATE OR REPLACE 要求函数属主；
--   · 095 不在（两个函数不存在）：本脚本只还原，不重新建出 095 的函数，先执行 095 或改为回退 095。
-- 回退顺序：先回代码（ai-reports 任务进程：快照 v2 / ENGINE v2 → v1），再执行本脚本；之后才能回退 097
-- （097 的回退守卫在本脚本执行前会因 context 引用 farm.field_profiles / farm.crops 拒绝执行）。
-- 不涉及历史投影函数指纹契约。可重复执行（099 未执行时把两个函数重写为同一原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫：两个函数的属主是 huahai_owner
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user), false)
     AND NOT pg_catalog.pg_has_role(current_user, 'huahai_owner', 'MEMBER') THEN
    RAISE EXCEPTION '099 回退被拒绝：当前角色 % 不能改属主为 huahai_owner 的函数；请用超级用户或 huahai_owner 执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 095 必须还在：本脚本只还原两个函数的原文，不替已回退的 095 重新建函数
DO $$
BEGIN
  IF to_regprocedure('farm.ai_report_context(uuid,uuid)') IS NULL
     OR to_regprocedure('farm.ai_report_scope_units(uuid,uuid)') IS NULL THEN
    RAISE EXCEPTION '099 回退被拒绝：095 的函数不在（已回退 095？），本脚本无事可做' USING ERRCODE = '55000';
  END IF;
END $$;

-- 以下两段逐字取自 095_ai_report_worker.sql
-- ── 内部：可出报告时，授权在这个基地的在用塘口 ────────────────────────────────────────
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
  JOIN farm.insurer_grant_unit_rows(g.insurer_id) r ON r.grant_id = g.grant_id AND r.station_id = s.station_id
  JOIN farm.production_units u ON u.unit_id = r.unit_id AND u.unit_type = 'POND'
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
  SELECT jsonb_agg(jsonb_build_object('unit_id', u.unit_id, 'name', u.name, 'code', u.code)
                   ORDER BY u.name, u.unit_id)
  INTO v_units FROM farm.ai_report_scope_units(r.grant_id, r.station_id) u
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
