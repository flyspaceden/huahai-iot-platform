-- 042：锦鲤通道第 8 步——锦鲤默认预警线（接上探头自动开启一次）与鱼池每日摘要（设计见
--   docs/plans/KOI_CHANNEL_DESIGN_20261125.md，计划见 docs/plans/KOI_CHANNEL_PHASE1_PLAN_20261126.md Task 8）。
--   farm.alert_seed_defaults：取 005 的定义原样复制，只在开头加锦鲤分支——锦鲤公司补 10 条只有预警线的默认值
--     （严重线全空，不发短信；养殖场可在设置页自己加）；水产养殖公司仍是原来的 5 条，一个字不改。
--     仍是 ON CONFLICT DO NOTHING：已有默认值的公司（如水产养殖改成锦鲤）原有规则不动。属主、授权沿用原函数。
--   farm.koi_alert_seeded：记“这个鱼池这个指标已经自动开启过一次”，养殖场之后关掉或删掉不会被再次打开。
--   farm.koi_daily_summaries：鱼池每日摘要（AI / 规则文字），每塘每天一条。
--     两张表都开行级安全、按公司隔离（同 005 farm.alert_items 的 company_boundary），
--     运行账号只给 SELECT / INSERT（只追加，不改不删）。
--   farm.runtime_task_scopes：取 006 的定义原样复制，只加任务名 koi-routine（只挑锦鲤公司、且有在用的塘）。
--     属主、SECURITY DEFINER、search_path、授权（CREATE OR REPLACE 保留）不变。
--   系统任务账号（farm.ensure_runtime_task_actor，最新定义见 041）已有 iot.telemetry.read / iot.alerts.read /
--     iot.alerts.configure，足够写提醒项和摘要，本迁移不改它。
-- 不涉及历史投影函数指纹契约（以上对象都不在 sql/postgresql/farm/150*、159*、160* 的契约清单内）。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/042_koi_alert_defaults_and_summary_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 自动开启记录 ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_alert_seeded (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    metric_code integer NOT NULL,
    seeded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (organization_id, unit_id, metric_code),
    FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id)
);
COMMENT ON TABLE farm.koi_alert_seeded IS '锦鲤鱼池默认预警已自动开启过的指标（每塘每指标只自动开启一次）';

ALTER TABLE farm.koi_alert_seeded OWNER TO huahai_owner;
ALTER TABLE farm.koi_alert_seeded ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.koi_alert_seeded FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.koi_alert_seeded;
CREATE POLICY company_boundary ON farm.koi_alert_seeded
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.koi_alert_seeded FROM PUBLIC;
GRANT SELECT, INSERT ON farm.koi_alert_seeded TO huahai_farm_runtime;

-- ── 每日摘要 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_daily_summaries (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    summary_date date NOT NULL,
    source text NOT NULL CONSTRAINT koi_daily_summaries_source_check CHECK (source IN ('AI', 'RULE')),
    text text NOT NULL CONSTRAINT koi_daily_summaries_text_check CHECK (length(text) BETWEEN 1 AND 1000),
    facts jsonb NOT NULL,
    model text,
    prompt_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (organization_id, unit_id, summary_date),
    FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id)
);
COMMENT ON TABLE farm.koi_daily_summaries IS '锦鲤鱼池每日摘要（当地时间 6 点后生成；模型不可用时为规则文字）';

ALTER TABLE farm.koi_daily_summaries OWNER TO huahai_owner;
ALTER TABLE farm.koi_daily_summaries ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.koi_daily_summaries FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.koi_daily_summaries;
CREATE POLICY company_boundary ON farm.koi_daily_summaries
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.koi_daily_summaries FROM PUBLIC;
GRANT SELECT, INSERT ON farm.koi_daily_summaries TO huahai_farm_runtime;

-- ── 默认阈值：锦鲤分支（005 定义原样复制，只多开头的锦鲤分支） ─────────────────────────
CREATE OR REPLACE FUNCTION farm.alert_seed_defaults(org uuid)
RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path TO 'pg_catalog' AS $$
DECLARE n integer;
BEGIN
  IF org IS NULL OR org IS DISTINCT FROM farm.company() THEN
    RAISE EXCEPTION 'alert_seed_defaults: org must be the current company' USING ERRCODE = '42501';
  END IF;
  -- 锦鲤公司：10 条只有预警线的默认值（严重线留空，不发短信）
  IF farm.company_business_type() = 'KOI' THEN
    WITH ins AS (
      INSERT INTO farm.alert_defaults(organization_id, metric_code, warn_low, warn_high, crit_low, crit_high, sustain_minutes)
      SELECT org, v.metric_code, v.warn_low, v.warn_high, NULL, NULL, v.sustain_minutes
      FROM (VALUES
        (41201, 4::numeric,     30::numeric,    15),
        (41206, 5::numeric,     NULL::numeric,  5),
        (41202, 6.5::numeric,   9.0::numeric,   15),
        (41207, NULL::numeric,  0.25::numeric,  30),
        (41208, NULL::numeric,  0.25::numeric,  30),
        (41212, NULL::numeric,  80::numeric,    30),
        (41213, 200::numeric,   500::numeric,   30),
        (41210, NULL::numeric,  5000::numeric,  30),
        (41203, NULL::numeric,  20::numeric,    30),
        (41209, NULL::numeric,  20000::numeric, 30)
      ) AS v(metric_code, warn_low, warn_high, sustain_minutes)
      ON CONFLICT (organization_id, metric_code) DO NOTHING
      RETURNING 1)
    SELECT count(*)::integer INTO n FROM ins;
    RETURN n;
  END IF;
  WITH ins AS (
    INSERT INTO farm.alert_defaults(organization_id, metric_code, warn_low, warn_high, crit_low, crit_high, sustain_minutes)
    SELECT org, v.metric_code, v.warn_low, v.warn_high, v.crit_low, v.crit_high, v.sustain_minutes
    FROM (VALUES
      (41206, 4::numeric,    NULL::numeric, 3::numeric,   NULL::numeric, 5),
      (41201, 15::numeric,   32::numeric,   12::numeric,  34::numeric,   15),
      (41202, 6.5::numeric,  9.0::numeric,  6.0::numeric, 9.5::numeric,  15),
      (41207, NULL::numeric, 0.5::numeric,  NULL::numeric, 1.0::numeric, 30),
      (41208, NULL::numeric, 0.2::numeric,  NULL::numeric, 0.5::numeric, 30)
    ) AS v(metric_code, warn_low, warn_high, crit_low, crit_high, sustain_minutes)
    ON CONFLICT (organization_id, metric_code) DO NOTHING
    RETURNING 1)
  SELECT count(*)::integer INTO n FROM ins;
  RETURN n;
END $$;

-- ── 任务公司范围：加 koi-routine（006 定义原样复制，只多任务名和对应分支） ─────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine')
  OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 32
  OR (p_after_company IS NULL AND p_after_station IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 RETURN QUERY
 SELECT o.organization_id,w.station_id FROM iot.organizations o
 LEFT JOIN farm.alert_weather_sources w ON p_task='weather' AND w.organization_id=o.organization_id
  AND w.provider='TENCENT_LOCATION'
 WHERE o.status='ACTIVE'
 AND (EXISTS(SELECT 1 FROM farm.site_settings s WHERE s.organization_id=o.organization_id
             AND s.farm_enabled_at IS NOT NULL)
      OR EXISTS(SELECT 1 FROM farm.quality_report_jobs j WHERE j.organization_id=o.organization_id)
      OR EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id))
 AND (p_after_company IS NULL OR (o.organization_id,coalesce(w.station_id,'00000000-0000-0000-0000-000000000000'::uuid))
       >(p_after_company,coalesce(p_after_station,'00000000-0000-0000-0000-000000000000'::uuid)))
 AND CASE p_task
  WHEN 'weather' THEN w.station_id IS NOT NULL AND EXISTS(
   SELECT 1 FROM iot.stations s WHERE s.station_id=w.station_id AND s.organization_id=o.organization_id
     AND s.status='ACTIVE')
  WHEN 'quality-reports' THEN EXISTS(SELECT 1 FROM farm.quality_report_jobs j
    JOIN farm.quality_reports r USING(organization_id,report_id) WHERE j.organization_id=o.organization_id
    AND j.target_generation=r.expected_generation AND
     (j.status='PENDING' OR j.status IN('RUNNING','FAILED') AND j.lease_until<=clock_timestamp())
    AND NOT(r.report_type='BATCH' AND r.latest_version IS NULL AND EXISTS(
      SELECT 1 FROM iot.production_batches b WHERE b.batch_id=r.batch_id AND b.status='ACTIVE')))
  WHEN 'lab-documents' THEN EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id
    AND (j.status='PENDING' OR j.status='RUNNING' AND j.lease_until<=clock_timestamp())
    AND (j.preflight_retry_at IS NULL OR j.preflight_retry_at<=clock_timestamp()))
  WHEN 'notifications' THEN
    EXISTS(SELECT 1 FROM farm.alert_logs l WHERE l.organization_id=o.organization_id AND l.planned_at IS NULL)
    OR EXISTS(SELECT 1 FROM farm.alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='SENDING' OR (d.status='PENDING'
           AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=clock_timestamp()))))
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id
      AND a.condition='ACTIVE' AND a.severity='CRITICAL' AND a.handling='NONE'
      AND ((a.remind_count<3 AND coalesce(a.last_remind_at,a.opened_at)<=clock_timestamp()-interval '30 minutes')
        OR (a.notified_manager_at IS NULL
            AND coalesce(a.critical_since,a.opened_at)<=clock_timestamp()-interval '30 minutes')))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

COMMIT;
