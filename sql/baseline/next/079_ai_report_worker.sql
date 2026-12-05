-- 079：承保基地 AI 分析报告第 1 期——生成任务（ai-reports）用的函数
--   （计划 docs/plans/INSURER_AI_REPORT_PHASE1_PLAN_20261205.md Task 8 与“数据约定 A”里“给谁 = 任务”的函数，
--   设计 docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md §4、§13.2）。
--
--   任务进程用的函数（只授 huahai_farm_runtime；都按 farm.company() 限定在当前公司，别家公司的任务、授权、报告
--   一律当作不存在）：
--   farm.ai_report_grants() → [{grant_id, insurer_id, insured_from, insured_until, station_ids:[…]}]
--        当前公司里可出报告的授权，station_ids = 这条授权里至少有一口在用塘的基地（升序）；没有返回 []
--   farm.ai_report_enqueue(p_grant, p_station, p_kind, p_index, p_start, p_end) → report_id
--        可出报告且 p_end 早于北京今天时，建报告（insurer_id / organization_id / insured_from 一律取自授权行，
--        不取参数；p_start..p_end 须落在授权此刻的保险期内）和一条 SCHEDULED 任务；已存在、不可出、未到期、
--        不在保险期内返回 NULL。编号：先生成 report_id，再
--        insurer_no = 'AIR-' || M/Q/Y || 两位期次 || '-' || 期初 yyyymmdd || '-' || upper(sha256(report_id||':I') 前 6 位)，
--        company_no 前缀 AIC-、末尾取 sha256(report_id||':C')
--   farm.ai_report_claim() → {job_id, lease_token, report_id, grant_id, station_id, kind, index, period_start,
--        period_end, insurer_no, company_no, data_cutoff_at, attempts, reason, next_version, llm_attempted_at,
--        llm_input_sha256, llm_result} | NULL
--        先把租约已过期且已领满 3 次的 RUNNING 任务收尾成 FAILED（报告也 FAILED，已有版本不动）；
--        再 FOR UPDATE SKIP LOCKED 领一条：PENDING；RUNNING 且租约已过期且 attempts < 3；FAILED 且 attempts < 3 且到了重试时间
--        （lease_until，同 108 的写法）且这份报告没有别的未完成任务、也没有更新的任务。租约 600 秒、attempts+1；
--        data_cutoff_at 只在第一次领取时写（之后重领不变）；next_version = latest_version + 1
--   farm.ai_report_renew(p_job, p_token) → boolean       续租 600 秒；租约不对或已过期返回 false
--   farm.ai_report_context(p_job, p_token) → {station:{station_id, name, time_zone}, insurer_name, company_name,
--        company_enabled, categories, units:[{unit_id, name, code}], weather_versions:[{version, observed_point_ids,
--        from_ms, until_ms}]}；units = 此刻这条授权在这个基地里的在用塘口（按名称）；weather_versions = 本基地
--        data_cutoff_at 前生效、与本期窗口重叠的气象来源版本，from_ms / until_ms 已裁到窗口内。
--        本期窗口 = 期初前一天 00:00 到期末次日 00:00（北京时间），覆盖气象日（前一日 20:00 起）和自然日
--   farm.ai_report_channel_rows(p_job, p_token, p_unit, since_ms, until_ms)
--   farm.ai_report_weather_rows(p_job, p_token, p_station, p_version, since_ms, until_ms)
--        函数体取 farm.quality_report_channel_rows / quality_report_weather_rows 的现行定义（110，含 141 对读数
--        函数加的时间上下界），只把“任务和租约的检查”换成 farm.ai_report_job_scope（RUNNING、令牌相符、
--        租约未过期、data_cutoff_at 已写），把“单元 / 基地是否允许”换成 ai_report_context 的范围（塘口在授权里、
--        基地是这份报告的基地、时间在本期窗口内）；received_at <= data_cutoff_at、单次最多 31 天等其余照旧。
--        返回列与原函数完全相同。原来的两个函数不改。
--   farm.ai_report_save_llm(p_job, p_token, p_input_sha256, p_result)  p_result 为 NULL：记 llm_attempted_at
--        与输入摘要（调模型前）；否则记结果
--   farm.ai_report_finish(p_job, p_token, p_version jsonb) → int
--        同一 content_sha256 已有版本时不新增、返回那一版；否则写新版本（llm_* 缺省 0、data_cutoff_at 取任务的）。
--        unit_ids 须非空且都在授权此刻的范围内；insurer_asset_id / company_asset_id 须是本公司、用途分别为
--        AI_REPORT_INSURER / AI_REPORT_COMPANY 的文件，否则 VALIDATION_FAILED。报告 READY、任务 SUCCEEDED
--   farm.ai_report_empty(p_job, p_token)        报告 EMPTY、任务 SUCCEEDED，不写版本
--   farm.ai_report_fail(p_job, p_token, p_error, p_retry_seconds)  任务 FAILED（error 为 NULL 记空串）；
--        p_retry_seconds（1–86400）给了且 attempts < 3 时到点可重领；否则不再重试，报告也 FAILED
--   租约不对（别家公司、令牌不符、不是 RUNNING、已过期）：context / save_llm / finish / empty / fail 报
--   HUAI_REASON:REPORT_LEASE_CONFLICT；读数两个函数报 HUAI_REASON:RESOURCE_NOT_FOUND（同原函数）。
--   授权此刻已不可出（收回、去掉 DOCUMENTS、塘都停用等），或报告的保险期起始日已不是授权此刻的 insured_from：
--   context 报 HUAI_REASON:RESOURCE_NOT_FOUND，读数两个函数也拒绝，finish 报 VALIDATION_FAILED。
--
--   可出报告的条件（grants / enqueue / context 共用，见内部函数 farm.ai_report_scope_units）：授权未收回、保险期
--   已填、categories 含 DOCUMENTS；保险公司 ACTIVE；公司 ACTIVE、水产养殖、不是测试公司（source_type 不是
--   TEST_GENERATOR、data_truth 不是 TEST_ONLY）；基地在用、不是测试基地，且在这条授权里至少有一口在用的塘
--   （授权展开照 070 的 farm.insurer_grant_unit_rows）。不看授权有效期。
--
--   内部函数（不授运行账号）：
--   farm.ai_report_scope_units(p_grant, p_station)  可出报告时返回授权在这个基地的在用塘口，否则 0 行
--   farm.ai_report_job_scope(p_job, p_token)  租约有效时返回 {station_id, unit_ids, period_from_ms,
--        period_until_ms, data_cutoff_at}，否则 0 行；只授 huahai_farm_iot_read_owner（读数两个函数的属主）
--   farm.ai_report_lock_job(p_job, p_token)   锁住租约有效的任务行，否则 REPORT_LEASE_CONFLICT
--
--   改动的已有函数：
--   farm.runtime_task_scopes  取 076 的定义逐字保留，只改两处：允许的任务名加 'ai-reports'；CASE 加一支
--        WHEN 'ai-reports' THEN 这家公司有未收回、已填保险期的授权，或有可领的报告任务（授权后来收回 / 清空
--        保险期时，任务进程仍会领到它，context 报 RESOURCE_NOT_FOUND 后不再重试地记失败，不会一直 PENDING）。属主、SECURITY DEFINER、search_path、授权不变；
--        它不在历史投影函数指纹契约内（见 076 的核对）。
--
-- 属主：读数两个函数 huahai_farm_iot_read_owner，其余 huahai_owner（照 108 的 quality_report_* 租约函数）；
-- 一律 SECURITY DEFINER + 全限定名 + REVOKE ALL FROM PUBLIC，只授 huahai_farm_runtime。不授 BYPASSRLS。
-- 依赖 078（报告三张表、保险期两栏、AI 报告文件用途）、070（farm.insurer_grant_unit_rows）、076（runtime_task_scopes
-- 原文）、110 / 141（两个读数函数的现行定义）。不改任何表；不在历史投影函数指纹契约内。
-- 可重复执行。回退：sql/baseline/next/rollback/079_ai_report_worker_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：078 必须已执行
DO $$
BEGIN
  IF to_regclass('farm.ai_report_jobs') IS NULL OR to_regclass('farm.ai_report_versions') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                    WHERE a.attrelid = 'farm.insurer_grants'::regclass AND a.attname = 'insured_from'
                      AND NOT a.attisdropped) THEN
    RAISE EXCEPTION '079 被拒绝：078 尚未执行，先执行 078' USING ERRCODE = '55000';
  END IF;
END $$;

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

-- ── 内部：租约有效时，这份报告的基地、塘口、本期窗口与数据截止时间 ──────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_job_scope(p_job uuid, p_token uuid)
RETURNS TABLE(station_id uuid, unit_ids uuid[], period_from_ms bigint, period_until_ms bigint,
              data_cutoff_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT r.station_id,
         -- 报告须属于授权此刻的保险期（保险期改过后，旧保险期的任务不能再读数、出报告）
         ARRAY(SELECT x.unit_id FROM farm.ai_report_scope_units(r.grant_id, r.station_id) x
               WHERE EXISTS (SELECT 1 FROM farm.insurer_grants g
                             WHERE g.grant_id = r.grant_id AND g.insured_from = r.insured_from)
               ORDER BY x.unit_id),
         (extract(epoch FROM ((r.period_start - 1)::timestamp AT TIME ZONE 'Asia/Shanghai')) * 1000)::bigint,
         (extract(epoch FROM ((r.period_end + 1)::timestamp AT TIME ZONE 'Asia/Shanghai')) * 1000)::bigint,
         j.data_cutoff_at
  FROM farm.ai_report_jobs j JOIN farm.ai_reports r ON r.report_id = j.report_id
  WHERE j.job_id = p_job AND j.organization_id = farm.company() AND r.organization_id = j.organization_id
    AND j.status = 'RUNNING' AND j.lease_token = p_token AND j.lease_until > clock_timestamp()
    AND j.data_cutoff_at IS NOT NULL
$$;
ALTER FUNCTION farm.ai_report_job_scope(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_job_scope(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_job_scope(uuid, uuid) TO huahai_farm_iot_read_owner;

-- ── 内部：锁住租约有效的任务行 ─────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_lock_job(p_job uuid, p_token uuid) RETURNS farm.ai_report_jobs
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  j farm.ai_report_jobs%ROWTYPE;
BEGIN
  SELECT * INTO j FROM farm.ai_report_jobs x
  WHERE x.job_id = p_job AND x.organization_id = farm.company() AND x.status = 'RUNNING'
    AND x.lease_token = p_token AND x.lease_until > clock_timestamp() AND x.data_cutoff_at IS NOT NULL
  FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
  RETURN j;
END
$$;
ALTER FUNCTION farm.ai_report_lock_job(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_lock_job(uuid, uuid) FROM PUBLIC;

-- ── 可出报告的授权 ─────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_grants() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
           'grant_id', x.grant_id, 'insurer_id', x.insurer_id,
           'insured_from', to_char(x.insured_from, 'YYYY-MM-DD'),
           'insured_until', to_char(x.insured_until, 'YYYY-MM-DD'),
           'station_ids', to_jsonb(x.station_ids)) ORDER BY x.grant_id), '[]'::jsonb)
  FROM (
    SELECT g.grant_id, g.insurer_id, g.insured_from, g.insured_until,
           ARRAY(SELECT DISTINCT r.station_id FROM farm.insurer_grant_unit_rows(g.insurer_id) r
                 WHERE r.grant_id = g.grant_id
                   AND EXISTS (SELECT 1 FROM farm.ai_report_scope_units(g.grant_id, r.station_id))
                 ORDER BY r.station_id) AS station_ids
    FROM farm.insurer_grants g
    WHERE g.organization_id = farm.company() AND g.status = 'ACTIVE' AND g.insured_from IS NOT NULL
      AND 'DOCUMENTS' = ANY (g.categories)
  ) x
  WHERE cardinality(x.station_ids) > 0
$$;
ALTER FUNCTION farm.ai_report_grants() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_grants() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_grants() TO huahai_farm_runtime;

-- ── 建报告和定时任务 ─────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_enqueue(
    p_grant uuid, p_station uuid, p_kind text, p_index int, p_start date, p_end date) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  g farm.insurer_grants%ROWTYPE;
  v_report uuid := gen_random_uuid();
  v_stem text;
  v_inserted uuid;
BEGIN
  IF p_grant IS NULL OR p_station IS NULL OR p_kind IS NULL OR p_kind NOT IN ('MONTH', 'QUARTER', 'YEAR')
     OR p_index IS NULL OR p_index NOT BETWEEN 1 AND 99 OR p_start IS NULL OR p_end IS NULL OR p_end < p_start THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF farm.company() IS NULL OR p_end >= (clock_timestamp() AT TIME ZONE 'Asia/Shanghai')::date THEN
    RETURN NULL;
  END IF;
  -- 锁住授权行（不让保险期在建报告的同时被改），保险公司、公司、保险期一律取自授权行
  SELECT * INTO g FROM farm.insurer_grants x
  WHERE x.grant_id = p_grant AND x.organization_id = farm.company() FOR SHARE;
  IF NOT FOUND OR g.insured_from IS NULL OR p_start < g.insured_from OR p_end > g.insured_until
     OR NOT EXISTS (SELECT 1 FROM farm.ai_report_scope_units(p_grant, p_station)) THEN
    RETURN NULL;
  END IF;
  v_stem := CASE p_kind WHEN 'MONTH' THEN 'M' WHEN 'QUARTER' THEN 'Q' ELSE 'Y' END
            || lpad(p_index::text, 2, '0') || '-' || to_char(p_start, 'YYYYMMDD') || '-';
  INSERT INTO farm.ai_reports(report_id, grant_id, insurer_id, organization_id, station_id, insured_from,
                              period_kind, period_index, period_start, period_end, insurer_no, company_no)
  VALUES (v_report, g.grant_id, g.insurer_id, g.organization_id, p_station, g.insured_from,
          p_kind, p_index, p_start, p_end,
          'AIR-' || v_stem || upper(left(encode(sha256(convert_to(v_report::text || ':I', 'UTF8')), 'hex'), 6)),
          'AIC-' || v_stem || upper(left(encode(sha256(convert_to(v_report::text || ':C', 'UTF8')), 'hex'), 6)))
  ON CONFLICT ON CONSTRAINT ai_reports_period_key DO NOTHING
  RETURNING report_id INTO v_inserted;
  IF v_inserted IS NULL THEN RETURN NULL; END IF;
  INSERT INTO farm.ai_report_jobs(report_id, organization_id, reason)
  VALUES (v_inserted, g.organization_id, 'SCHEDULED');
  RETURN v_inserted;
END
$$;
ALTER FUNCTION farm.ai_report_enqueue(uuid, uuid, text, int, date, date) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_enqueue(uuid, uuid, text, int, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_enqueue(uuid, uuid, text, int, date, date) TO huahai_farm_runtime;

-- ── 领任务 ─────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_claim() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  v_job uuid;
  j farm.ai_report_jobs%ROWTYPE;
  r farm.ai_reports%ROWTYPE;
BEGIN
  IF farm.company() IS NULL THEN RETURN NULL; END IF;
  -- 先收尾：租约已过期且已领满 3 次的任务（进程反复中断）不再重领，任务和报告都记 FAILED；已有版本不动
  WITH dead AS (
    UPDATE farm.ai_report_jobs x
    SET status = 'FAILED', error = '租约多次过期（生成进程反复中断），已领满 3 次，不再重试',
        lease_token = NULL, lease_until = NULL, updated_at = clock_timestamp()
    WHERE x.job_id IN (SELECT d.job_id FROM farm.ai_report_jobs d
                       WHERE d.organization_id = farm.company() AND d.status = 'RUNNING' AND d.attempts >= 3
                         AND d.lease_until <= clock_timestamp()
                       FOR UPDATE SKIP LOCKED)
    RETURNING x.report_id)
  UPDATE farm.ai_reports rp SET state = 'FAILED', updated_at = clock_timestamp()
  WHERE rp.report_id IN (SELECT dead.report_id FROM dead);

  SELECT x.job_id INTO v_job FROM farm.ai_report_jobs x
  WHERE x.organization_id = farm.company()
    AND (x.status = 'PENDING'
         OR (x.status = 'RUNNING' AND x.attempts < 3 AND x.lease_until <= clock_timestamp())
         OR (x.status = 'FAILED' AND x.attempts < 3 AND x.lease_until <= clock_timestamp()
             AND NOT EXISTS (SELECT 1 FROM farm.ai_report_jobs o
                             WHERE o.report_id = x.report_id AND o.job_id <> x.job_id
                               AND (o.status IN ('PENDING', 'RUNNING') OR o.created_at > x.created_at))))
  ORDER BY x.created_at, x.job_id
  LIMIT 1
  FOR UPDATE SKIP LOCKED;
  IF v_job IS NULL THEN RETURN NULL; END IF;
  UPDATE farm.ai_report_jobs x
  SET status = 'RUNNING', lease_token = gen_random_uuid(), lease_until = clock_timestamp() + interval '600 seconds',
      attempts = x.attempts + 1, data_cutoff_at = coalesce(x.data_cutoff_at, clock_timestamp()),
      updated_at = clock_timestamp()
  WHERE x.job_id = v_job
  RETURNING * INTO j;
  SELECT * INTO r FROM farm.ai_reports x WHERE x.report_id = j.report_id;
  RETURN jsonb_build_object(
    'job_id', j.job_id, 'lease_token', j.lease_token, 'report_id', r.report_id, 'grant_id', r.grant_id,
    'station_id', r.station_id, 'kind', r.period_kind, 'index', r.period_index,
    'period_start', to_char(r.period_start, 'YYYY-MM-DD'), 'period_end', to_char(r.period_end, 'YYYY-MM-DD'),
    'insurer_no', r.insurer_no, 'company_no', r.company_no, 'data_cutoff_at', j.data_cutoff_at,
    'attempts', j.attempts, 'reason', j.reason, 'next_version', coalesce(r.latest_version, 0) + 1,
    'llm_attempted_at', j.llm_attempted_at, 'llm_input_sha256', j.llm_input_sha256, 'llm_result', j.llm_result);
END
$$;
ALTER FUNCTION farm.ai_report_claim() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_claim() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_claim() TO huahai_farm_runtime;

-- ── 续租 ─────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_renew(p_job uuid, p_token uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  UPDATE farm.ai_report_jobs x
  SET lease_until = clock_timestamp() + interval '600 seconds', updated_at = clock_timestamp()
  WHERE x.job_id = p_job AND x.organization_id = farm.company() AND x.status = 'RUNNING'
    AND x.lease_token = p_token AND x.lease_until > clock_timestamp();
  RETURN FOUND;
END
$$;
ALTER FUNCTION farm.ai_report_renew(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_renew(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_renew(uuid, uuid) TO huahai_farm_runtime;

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

-- ── 记模型调用 ───────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_save_llm(p_job uuid, p_token uuid, p_input_sha256 text, p_result jsonb)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  j farm.ai_report_jobs%ROWTYPE;
BEGIN
  j := farm.ai_report_lock_job(p_job, p_token);
  IF p_input_sha256 IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  IF p_result IS NULL THEN
    -- 调模型之前：先记下“已尝试”，进程崩溃后重领也不会再调一次
    UPDATE farm.ai_report_jobs x
    SET llm_attempted_at = clock_timestamp(), llm_input_sha256 = p_input_sha256, llm_result = NULL,
        updated_at = clock_timestamp()
    WHERE x.job_id = j.job_id;
  ELSE
    UPDATE farm.ai_report_jobs x
    SET llm_attempted_at = coalesce(x.llm_attempted_at, clock_timestamp()), llm_input_sha256 = p_input_sha256,
        llm_result = p_result, updated_at = clock_timestamp()
    WHERE x.job_id = j.job_id;
  END IF;
END
$$;
ALTER FUNCTION farm.ai_report_save_llm(uuid, uuid, text, jsonb) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_save_llm(uuid, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_save_llm(uuid, uuid, text, jsonb) TO huahai_farm_runtime;

-- ── 写版本 ─────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_finish(p_job uuid, p_token uuid, p_version jsonb) RETURNS int
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  j farm.ai_report_jobs%ROWTYPE;
  r farm.ai_reports%ROWTYPE;
  v_units uuid[];
  v_insurer_asset uuid;
  v_company_asset uuid;
  v_version int;
BEGIN
  j := farm.ai_report_lock_job(p_job, p_token);
  SELECT * INTO r FROM farm.ai_reports x WHERE x.report_id = j.report_id FOR UPDATE;
  IF p_version IS NULL OR jsonb_typeof(p_version) <> 'object' OR jsonb_typeof(p_version -> 'unit_ids') <> 'array'
     OR jsonb_typeof(p_version -> 'payload') <> 'object' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  v_units := ARRAY(SELECT DISTINCT e::uuid FROM jsonb_array_elements_text(p_version -> 'unit_ids') e ORDER BY 1);
  v_insurer_asset := (p_version ->> 'insurer_asset_id')::uuid;
  v_company_asset := (p_version ->> 'company_asset_id')::uuid;
  -- 版本里的塘须都在授权此刻的范围内；文件须是本公司、用途对得上的报告文件
  IF cardinality(v_units) = 0
     OR EXISTS (SELECT 1 FROM unnest(v_units) u(unit_id)
                WHERE NOT EXISTS (SELECT 1 FROM farm.ai_report_job_scope(p_job, p_token) s
                                  WHERE u.unit_id = ANY (s.unit_ids)))
     OR NOT EXISTS (SELECT 1 FROM farm.media_assets a WHERE a.asset_id = v_insurer_asset
                      AND a.organization_id = r.organization_id AND a.upload_purpose = 'AI_REPORT_INSURER')
     OR (v_company_asset IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM farm.media_assets a WHERE a.asset_id = v_company_asset
             AND a.organization_id = r.organization_id AND a.upload_purpose = 'AI_REPORT_COMPANY')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;

  SELECT v.version INTO v_version FROM farm.ai_report_versions v
  WHERE v.report_id = r.report_id AND v.content_sha256 = p_version ->> 'content_sha256';
  IF v_version IS NULL THEN
    v_version := coalesce(r.latest_version, 0) + 1;
    INSERT INTO farm.ai_report_versions(report_id, version, content_sha256, payload, unit_ids, insurer_asset_id,
                                        company_asset_id, insurer_pdf_sha256, company_pdf_sha256, llm_calls,
                                        llm_input_tokens, llm_output_tokens, data_cutoff_at)
    VALUES (r.report_id, v_version, p_version ->> 'content_sha256', p_version -> 'payload', v_units,
            v_insurer_asset, v_company_asset, p_version ->> 'insurer_pdf_sha256',
            p_version ->> 'company_pdf_sha256', coalesce((p_version ->> 'llm_calls')::int, 0),
            coalesce((p_version ->> 'llm_input_tokens')::int, 0),
            coalesce((p_version ->> 'llm_output_tokens')::int, 0), j.data_cutoff_at);
  END IF;
  UPDATE farm.ai_reports x
  SET latest_version = greatest(coalesce(x.latest_version, 0), v_version), state = 'READY',
      updated_at = clock_timestamp()
  WHERE x.report_id = r.report_id;
  UPDATE farm.ai_report_jobs x
  SET status = 'SUCCEEDED', result_version = v_version, lease_token = NULL, lease_until = NULL, error = '',
      updated_at = clock_timestamp()
  WHERE x.job_id = j.job_id;
  RETURN v_version;
END
$$;
ALTER FUNCTION farm.ai_report_finish(uuid, uuid, jsonb) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_finish(uuid, uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_finish(uuid, uuid, jsonb) TO huahai_farm_runtime;

-- ── 整期没有合格读数 ───────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_empty(p_job uuid, p_token uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  j farm.ai_report_jobs%ROWTYPE;
BEGIN
  j := farm.ai_report_lock_job(p_job, p_token);
  UPDATE farm.ai_reports x SET state = 'EMPTY', updated_at = clock_timestamp() WHERE x.report_id = j.report_id;
  UPDATE farm.ai_report_jobs x
  SET status = 'SUCCEEDED', lease_token = NULL, lease_until = NULL, error = '', updated_at = clock_timestamp()
  WHERE x.job_id = j.job_id;
END
$$;
ALTER FUNCTION farm.ai_report_empty(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_empty(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_empty(uuid, uuid) TO huahai_farm_runtime;

-- ── 失败 ─────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.ai_report_fail(p_job uuid, p_token uuid, p_error text, p_retry_seconds int)
RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  j farm.ai_report_jobs%ROWTYPE;
  v_final boolean;
BEGIN
  j := farm.ai_report_lock_job(p_job, p_token);
  IF p_retry_seconds IS NOT NULL AND p_retry_seconds NOT BETWEEN 1 AND 86400 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 不再重试：调用方说不重试，或已领满 3 次（claim 不会再领它）
  v_final := p_retry_seconds IS NULL OR j.attempts >= 3;
  UPDATE farm.ai_report_jobs x
  SET status = 'FAILED', error = left(coalesce(p_error, ''), 2000), lease_token = NULL,
      lease_until = CASE WHEN v_final THEN NULL ELSE clock_timestamp() + make_interval(secs => p_retry_seconds) END,
      updated_at = clock_timestamp()
  WHERE x.job_id = j.job_id;
  IF v_final THEN
    UPDATE farm.ai_reports x SET state = 'FAILED', updated_at = clock_timestamp() WHERE x.report_id = j.report_id;
  END IF;
END
$$;
ALTER FUNCTION farm.ai_report_fail(uuid, uuid, text, int) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ai_report_fail(uuid, uuid, text, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_fail(uuid, uuid, text, int) TO huahai_farm_runtime;

-- ── 读数：水质（函数体取 farm.quality_report_channel_rows 的现行定义，只换租约与范围检查） ───────────────
CREATE OR REPLACE FUNCTION farm.ai_report_channel_rows(selected_job uuid, selected_token uuid, selected_unit uuid, since_ms bigint, until_ms bigint)
 RETURNS TABLE(event_id uuid, observed_at_ms bigint, received_at timestamp with time zone, frozen jsonb, provenance jsonb, channel jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $function$
DECLARE cutoff timestamptz;target uuid;latest_only boolean:=false;selected_gateway uuid:=NULL;selected_channel text:=NULL;selected_metric integer:=NULL;
BEGIN
 -- 079：任务和租约查 farm.ai_report_jobs，单元和时间范围按 ai_report_context 的范围（本期前后各一天内）
 SELECT l.data_cutoff_at INTO cutoff FROM farm.ai_report_job_scope(selected_job,selected_token) l
 WHERE selected_unit=ANY(l.unit_ids) AND since_ms IS NOT NULL AND until_ms IS NOT NULL
  AND since_ms>=l.period_from_ms AND until_ms<=l.period_until_ms;
 IF NOT FOUND OR cutoff IS NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT u.station_id INTO target FROM farm.production_units u
 WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit;
 IF latest_only IS NULL OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

 RETURN QUERY
 WITH managed AS MATERIALIZED (
  SELECT r.event_id,r.observed_at_ms,r.received_at,
   r.frozen||jsonb_build_object('data_truth',e.frozen->'data_truth','test_only',e.frozen->'test_only') AS frozen,
   r.provenance,r.channel FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric) r
  JOIN iot.channel_ingest e ON e.event_id=r.event_id
  WHERE r.received_at<=cutoff
 ), eligible AS MATERIALIZED (
  SELECT e.*,g.auth_status,g.node_id AS current_node,g.station_id AS current_station,g.gateway_code,
   v.node_id AS archived_node,v.station_id AS archived_station,v.revision,v.payload_hash AS config_hash,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.screen_pond_channel_identity(e.event_id) AS identity
  FROM (
   SELECT e.* FROM iot.channel_ingest e
   WHERE NOT latest_only AND e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
    AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
    AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
    AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
    AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   OFFSET 0
  ) e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations s ON s.station_id=e.station_id AND s.organization_id=farm.company()
  JOIN iot.stations current_station ON current_station.station_id=g.station_id
   AND current_station.organization_id=s.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
  AND e.received_at<=cutoff
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id'
   AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
   AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
   AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND NOT EXISTS(SELECT 1 FROM managed r WHERE r.event_id=e.event_id)
 ), evidence AS MATERIALIZED (
  SELECT e.*,bindings.unit_count,bindings.only_unit,
   farm.legacy_pond_target(selected_unit,'CHANNEL_EVENT',e.event_id::text) AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',now()) AS logical_now
  FROM eligible e CROSS JOIN LATERAL (
   SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit
   FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company() AND b.station_id=target
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))
  ) bindings
  WHERE NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
   to_timestamp(e.observed_at_ms/1000.0))
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN unit_count=1 AND only_unit=selected_unit::text THEN 'EXPLICIT_POINT_BINDING'
   WHEN unit_count=0 AND imported IS NOT NULL AND imported->'original_identity'=identity
    AND imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity::text,'UTF8'),'sha256'),'hex')
    AND e.observed_at_ms<=extract(epoch FROM (imported->>'cutoff_at')::timestamptz)*1000
   THEN 'LEGACY_CONFIRMED' END AS basis
  FROM evidence e
  WHERE (logical_then IS NULL OR logical_then->>'resolution_state'='RESOLVED'
    AND logical_then->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR e.auth_status='ACTIVE' AND current_node=archived_node
    AND current_station=archived_station AND reported_revision=revision AND reported_hash=config_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true'
    AND logical_now->>'resolution_state'='RESOLVED' AND logical_now->>'unit_id'=selected_unit::text
    AND logical_now->>'current_gateway_id'=e.gateway_id::text)
 ), legacy AS (
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
   jsonb_build_object('managed',false,'resolution_state','RESOLVED','unit_id',selected_unit,
    'business_station_id',target,'basis',basis,'is_current',latest_only,
    'manifest_id',CASE WHEN basis='LEGACY_CONFIRMED' THEN imported->'manifest_id' END,
    'control_eligible',false) AS provenance,
   jsonb_build_object('gateway_id',e.gateway_id,'gateway_code',e.gateway_code,
    'gateway_name',CASE WHEN latest_only THEN e.gateway_code ELSE '历史盒子' END,
    'channel_id',e.c->>'channel_id','asset_id',e.d->>'asset_id','point_id',e.d->>'point_id',
    'metric_code',CASE WHEN e.o->>'metric_code' ~ '^[1-9][0-9]{4}$' THEN (e.o->>'metric_code')::integer END,
    'unit',e.o->>'unit','config_revision',e.revision,
    'binding_revision',CASE WHEN e.c->>'binding_revision' ~ '^[1-9][0-9]{0,17}$' THEN (e.c->>'binding_revision')::bigint END,
    'point_name',NULL,'bus_id',e.d->>'bus_id') AS channel
  FROM attributed e WHERE basis IS NOT NULL
 )
 SELECT r.* FROM managed r
 UNION ALL
 SELECT r.* FROM legacy r WHERE NOT latest_only OR NOT EXISTS(
  SELECT 1 FROM legacy n WHERE n.channel->>'gateway_id'=r.channel->>'gateway_id'
   AND n.channel->>'channel_id'=r.channel->>'channel_id'
   AND (n.observed_at_ms,n.event_id)>(r.observed_at_ms,r.event_id));
END $function$;
ALTER FUNCTION farm.ai_report_channel_rows(uuid,uuid,uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.ai_report_channel_rows(uuid,uuid,uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_channel_rows(uuid,uuid,uuid,bigint,bigint) TO huahai_farm_runtime;

-- ── 读数：气象（函数体取 farm.quality_report_weather_rows 的现行定义，只换租约与范围检查） ───────────────
CREATE OR REPLACE FUNCTION farm.ai_report_weather_rows(selected_job uuid, selected_token uuid, selected_station uuid, selected_version bigint, since_ms bigint, until_ms bigint)
 RETURNS TABLE(event_id uuid, observed_at_ms bigint, received_at timestamp with time zone, frozen jsonb, provenance jsonb, source_context jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $function$
DECLARE cutoff timestamptz;window_from_ms bigint;window_until_ms bigint;
 points uuid[];source_start timestamptz;source_end timestamptz;
BEGIN
 -- 079：任务和租约查 farm.ai_report_jobs，基地须是这份报告的基地且授权里仍有在用的塘
 SELECT l.data_cutoff_at,l.period_from_ms,l.period_until_ms INTO cutoff,window_from_ms,window_until_ms
 FROM farm.ai_report_job_scope(selected_job,selected_token) l
 WHERE l.station_id=selected_station AND cardinality(l.unit_ids)>0;
 IF NOT FOUND OR cutoff IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_version IS NULL OR selected_version<1 OR since_ms IS NULL OR until_ms IS NULL
 OR since_ms<0 OR until_ms>4102444800000 OR since_ms>=until_ms OR until_ms-since_ms>2678400000
 OR since_ms<window_from_ms OR until_ms>window_until_ms THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT v.observed_point_ids,v.updated_at INTO points,source_start
 FROM farm.alert_weather_source_versions v WHERE v.organization_id=farm.company()
 AND v.station_id=selected_station AND v.version=selected_version AND v.updated_at<=cutoff;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT min(v.updated_at) INTO source_end FROM farm.alert_weather_source_versions v
 WHERE v.organization_id=farm.company() AND v.station_id=selected_station AND v.updated_at<=cutoff
 AND (v.updated_at,v.version)>(source_start,selected_version);
 source_end:=coalesce(source_end,'infinity'::timestamptz);
 IF cardinality(points)>30 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF coalesce(cardinality(points),0)=0 THEN RETURN; END IF;
 RETURN QUERY
 WITH approved_metrics AS MATERIALIZED (
  SELECT value AS definition FROM jsonb_array_elements(iot.runtime_metric_catalog())
 ), eligible AS MATERIALIZED (
  SELECT e.*,v.node_id AS archived_node,v.station_id AS archived_station,v.payload_hash AS config_digest,
   v.revision,d,c,o,metric.definition AS metric_definition,
   to_jsonb(business)->>'source_type' AS station_source_type,
   to_jsonb(business)->>'data_truth' AS station_data_truth,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=selected_station
   AND business.organization_id=technical.organization_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  JOIN approved_metrics metric ON metric.definition->>'code'=e.frozen->>'metric_code'
   AND metric.definition->>'unit'=e.frozen->>'unit'
   AND metric.definition->>'value_type' IN('NUMBER','INTEGER')
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE technical.organization_id=farm.company() AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.received_at<=cutoff AND e.stored_at<=cutoff
   AND e.observed_at_ms>=since_ms AND e.observed_at_ms<until_ms
   AND to_timestamp(e.observed_at_ms/1000.0)>=source_start
   AND to_timestamp(e.observed_at_ms/1000.0)<source_end
   AND e.frozen->>'point_id'=ANY(ARRAY(SELECT x::text FROM unnest(points) x))
   AND e.frozen->>'metric_code' ~ '^[1-9][0-9]{4}$'
   -- 15项既有环境指标按其固定物理含义共享；不把所有OTHER或水质放进基地环境。
   AND (e.frozen->>'metric_code'=ANY(ARRAY['41101','41102','41103','41104','41105','41107','41108',
     '41111','41112','41115','41116','41117','41118','41119','41120'])
    OR (e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
       unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
     AND iot.metric_execution_contract_valid(metric.definition->'metadata')
     AND metric.definition#>>'{metadata,execution_contract,source_family}'='WEATHER_OBSERVED'
     AND metric.definition#>>'{metadata,execution_contract,wire_schema}'='HH-MQTT-v2'
     AND metric.definition#>>'{metadata,execution_contract,decoder}'='MODBUS_RTU_NUMERIC_V1'
     AND e.frozen->>'metric_source_family'='WEATHER_OBSERVED'
     AND e.frozen->>'metric_version_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     AND e.frozen->>'metric_version' ~ '^[1-9][0-9]*$'
     AND jsonb_typeof(e.frozen->'rule_sources')='array'
     AND (e.frozen->'rule_sources') ? 'WEATHER_OBSERVED'))
   AND NOT e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
    unnest(iot.runtime_metric_source_codes('WATER')) x))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.config_digest::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer)
   ELSE jsonb_build_object('managed',false,'resolution_state','RESOLVED','basis','ARCHIVED_BASE_CONFIGURATION') END AS attribution
  FROM eligible e
 ), before_actual_history AS MATERIALIZED (
  -- 当前已经纳管不等于旧样本采集时已有实际移动历史；不凭技术base永久兜底。
  SELECT e.*,farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',
    to_timestamp(e.observed_at_ms/1000.0)) AS logical_then
  FROM attributed e WHERE e.managed AND e.attribution->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
   AND NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
    to_timestamp(e.observed_at_ms/1000.0))
 ), historical_proof AS MATERIALIZED (
  SELECT e.event_id,CASE
   WHEN e.logical_then->>'resolution_state'='RESOLVED'
    AND e.logical_then->>'station_id'=selected_station::text
    THEN e.logical_then||jsonb_build_object('business_station_id',selected_station)
   WHEN e.logical_then IS NULL AND NOT EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))
    THEN (SELECT jsonb_build_object('resolution_state','RESOLVED','business_station_id',selected_station,
      'basis','LEGACY_CONFIRMED','manifest_id',m.manifest_id,'manifest_hash',m.manifest_hash)
     FROM farm.legacy_pond_import_items i JOIN farm.legacy_pond_imports m USING(manifest_id)
     WHERE i.organization_id=farm.company() AND i.station_id=selected_station
      AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text AND m.recorded_at<=cutoff
      AND e.observed_at_ms<=extract(epoch FROM m.cutoff_at)*1000
      AND i.original_identity=farm.screen_pond_channel_identity(e.event_id)
      AND i.original_identity_hash=encode(public.digest(
       convert_to(i.original_identity::text,'UTF8'),'sha256'),'hex'))
   END AS proof
  FROM before_actual_history e
 ), matched AS (
  SELECT DISTINCT ON(e.event_id) e.*,coalesce(p.proof,e.attribution) AS proven
  FROM attributed e LEFT JOIN historical_proof p USING(event_id)
  WHERE (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=selected_station::text)
   OR (NOT managed AND archived_station=selected_station)
   OR p.proof->>'resolution_state'='RESOLVED'
  ORDER BY e.event_id
 )
 SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
  jsonb_build_object('managed',e.managed,'resolution_state','RESOLVED',
   'business_station_id',selected_station,'basis',e.proven->'basis',
   'deployment_period_id',e.proven->'deployment_period_id','deployment_version',e.proven->'deployment_version',
   'installation_period_id',e.proven->'installation_period_id','installation_version',e.proven->'installation_version',
   'effective_from',e.proven->'effective_from','effective_until',e.proven->'effective_until',
   'manifest_id',e.proven->'manifest_id','manifest_hash',e.proven->'manifest_hash',
   'physical_asset_id',e.proven->'physical_asset_id'),
  jsonb_build_object('station_id',selected_station,'source_version',selected_version,
   'metric_governance',jsonb_build_object('code',e.metric_definition->'code',
    'unit',e.metric_definition->'unit','value_type',e.metric_definition->'value_type',
    'version_id',e.metric_definition->'version_id','version_no',e.metric_definition->'version_no',
    'execution_contract',e.metric_definition#>'{metadata,execution_contract}'),
   'station_source_type_at_query',e.station_source_type,
   'station_data_truth_at_query',e.station_data_truth,'input_source','WEATHER_OBSERVED')
 FROM matched e ORDER BY e.observed_at_ms,e.event_id;
END $function$;

ALTER FUNCTION farm.ai_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.ai_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ai_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) TO huahai_farm_runtime;

-- ── 任务公司范围：076 定义逐字保留，只加任务名 'ai-reports' 与它的一支 ───────────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine',
  'ai-reports')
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
    -- 076：有到期的保险接收人发送记录（待发，或失败未满 3 次且到了重试时间），或超过 30 分钟的 SENDING 待收尾
    OR EXISTS(SELECT 1 FROM farm.insurer_alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='PENDING' OR (d.status='FAILED' AND d.attempts<3 AND d.next_attempt_at<=clock_timestamp())
        OR (d.status='SENDING' AND d.updated_at<=clock_timestamp()-interval '30 minutes')))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  -- 079：AI 分析报告任务：这家公司有未收回、已填保险期的授权，或有可领的报告任务（授权失效后由任务进程收尾）
  WHEN 'ai-reports' THEN EXISTS(SELECT 1 FROM farm.insurer_grants g WHERE g.organization_id=o.organization_id
    AND g.status='ACTIVE' AND g.insured_from IS NOT NULL)
    OR EXISTS(SELECT 1 FROM farm.ai_report_jobs j WHERE j.organization_id=o.organization_id
      AND (j.status IN('PENDING','RUNNING')
        OR (j.status='FAILED' AND j.attempts<3 AND j.lease_until<=clock_timestamp())))
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

COMMIT;
