-- 048：锦鲤“品相评分” Task 3——评分表、评分进程状态表、评分进程用的四个函数
--   （计划见 docs/plans/KOI_SCORING_PLAN_20261205.md 约定 D）。
--   表 farm.koi_photo_scores：每次评分一行（只评照片；分数按建任务时的模型版本和体长算）。
--     状态 QUEUED → RUNNING → SUCCEEDED / REJECTED / FAILED；状态一致性 CHECK：
--     SUCCEEDED 必有分数、档位、参照鱼条数、原始分；REJECTED 必有非空原因码；FAILED 必有失败码。
--     部分唯一索引 koi_photo_scores_once：同公司、同照片、同模型、同体长只留一条非 FAILED（失败后可重评）。
--     行级安全 ENABLE + FORCE，策略 company_boundary（同 044 / 061）；
--     运行账号 huahai_farm_runtime 只有 SELECT 和发起评分要写的那几列的 INSERT（organization_id、photo_id、
--     fish_id、model_version、variety、length_cm、requested_by；状态取默认 QUEUED），没有 UPDATE / DELETE，
--     也不能插状态、分数等列——状态推进只经下面的评分进程函数。
--   表 farm.koi_score_worker：评分进程报到（单行：模型版本、能评的品种与体长区间、最近心跳）。运行账号无任何表权限。
--   函数（SECURITY DEFINER，search_path 固定，REVOKE ALL FROM PUBLIC，只授 huahai_farm_runtime）：
--     farm.koi_score_claim(p_model_version, p_fresh)：系统任务身份；先清理（p_fresh 时在跑的记 INTERRUPTED、
--       租约过期记 TIMEOUT、排队中模型版本不同记 MODEL_CHANGED、照片已作废或鱼已删除记 PHOTO_GONE），
--       再取最早一条 QUEUED 改 RUNNING（租约 10 分钟），返回 {score_id, organization_id, lease_token, asset_id,
--       variety, length_cm}；没有任务返回 NULL。
--     farm.koi_score_finish(p_score, p_token, p_result)：系统任务身份；行须 RUNNING 且令牌相符，否则返回 false；
--       结果不合规（分数越界、档位不认识、原因码为空等）一律记 FAILED SCORER_ERROR。
--     farm.koi_score_beat(p_model_version, p_supported)：系统任务身份；upsert 报到行，beat_at = clock_timestamp()。
--     farm.koi_score_service()：不要求任务身份；没报到过返回 NULL，否则 {model_version, supported, ready}，
--       ready = 120 秒内有心跳。
--   跨公司读写：评分进程只有一个、不带公司上下文，要扫各公司的队列并读各公司的照片 / 鱼。
--     063 的 farm.pond_map_claim 用的是“专用属主角色 + 给该角色的放行策略 + 表授权”，那里的表全是新建的；
--     这里还要读已有的 farm.koi_fish_photos / farm.koi_fish，照搬就得改这两张已有表的策略和授权（计划不允许）。
--     所以四个函数的属主与 061 / 006 相同用 huahai_owner（生产与本地测试库都是安装超级用户，SECURITY DEFINER
--     下不受行级安全约束），函数内每条读写都显式按 organization_id 关联，不依赖 company_boundary；
--     运行账号直接读写表时仍受 company_boundary 约束。
-- 前提：044、046 已执行（farm.koi_fish、farm.koi_fish_photos 及 media_kind 列存在）。
-- 只加表和函数，不改任何已有表 / 函数 / 授权；不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。
-- 可重复执行。回退：sql/baseline/next/rollback/048_koi_photo_scores_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 评分记录 ────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_photo_scores (
    score_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    -- 照片表只有 photo_id 主键（没有公司 + 照片的唯一键），按主键引用；公司归属由鱼的组合外键与 RLS 保证
    photo_id uuid NOT NULL REFERENCES farm.koi_fish_photos(photo_id),
    fish_id uuid NOT NULL,
    model_version text NOT NULL,
    variety text NOT NULL,
    length_cm numeric(4,1) NOT NULL
      CONSTRAINT koi_photo_scores_length_check CHECK (length_cm BETWEEN 1.0 AND 150.0),
    state text NOT NULL DEFAULT 'QUEUED'
      CONSTRAINT koi_photo_scores_state_check
        CHECK (state = ANY (ARRAY['QUEUED', 'RUNNING', 'SUCCEEDED', 'REJECTED', 'FAILED'])),
    score smallint CONSTRAINT koi_photo_scores_score_check CHECK (score BETWEEN 0 AND 99),
    band text CONSTRAINT koi_photo_scores_band_check CHECK (band = ANY (ARRAY['TOP10', 'TOP25', 'TOP50', 'REST'])),
    reference_count integer CONSTRAINT koi_photo_scores_reference_count_check CHECK (reference_count >= 0),
    raw_score double precision,
    reject_reasons text[],
    failure_code text,
    requested_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_token uuid,
    lease_until timestamptz,
    started_at timestamptz,
    finished_at timestamptz,
    elapsed_ms integer CONSTRAINT koi_photo_scores_elapsed_check CHECK (elapsed_ms >= 0),
    FOREIGN KEY (organization_id, fish_id) REFERENCES farm.koi_fish(organization_id, fish_id),
    CONSTRAINT koi_photo_scores_result_check CHECK (
      (state <> 'SUCCEEDED'
        OR (score IS NOT NULL AND band IS NOT NULL AND reference_count IS NOT NULL AND raw_score IS NOT NULL))
      AND (state <> 'REJECTED' OR coalesce(cardinality(reject_reasons), 0) > 0)
      AND (state <> 'FAILED' OR failure_code IS NOT NULL))
);
COMMENT ON TABLE farm.koi_photo_scores IS
    '锦鲤照片品相评分（每次评分一行；分数按建任务时的模型版本与体长；状态推进只经 farm.koi_score_* 函数）';

-- 同照片、同模型、同体长只留一条非 FAILED（失败后可重评）
CREATE UNIQUE INDEX IF NOT EXISTS koi_photo_scores_once
    ON farm.koi_photo_scores (organization_id, photo_id, model_version, length_cm) WHERE state <> 'FAILED';
-- 评分进程取任务 / 清理
CREATE INDEX IF NOT EXISTS koi_photo_scores_queue
    ON farm.koi_photo_scores (requested_at) WHERE state IN ('QUEUED', 'RUNNING');
-- 鱼详情（照片分数、分数走势）与单张照片的最新一条
CREATE INDEX IF NOT EXISTS koi_photo_scores_fish_idx ON farm.koi_photo_scores (organization_id, fish_id);
CREATE INDEX IF NOT EXISTS koi_photo_scores_photo_idx
    ON farm.koi_photo_scores (organization_id, photo_id, requested_at DESC);

ALTER TABLE farm.koi_photo_scores OWNER TO huahai_owner;
ALTER TABLE farm.koi_photo_scores ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.koi_photo_scores FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.koi_photo_scores;
CREATE POLICY company_boundary ON farm.koi_photo_scores
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.koi_photo_scores FROM PUBLIC;
-- 先收回全部（表级收回连带收回列级；重复执行时保证只剩 SELECT 和下面几列的 INSERT）
REVOKE ALL ON farm.koi_photo_scores FROM huahai_farm_runtime;
GRANT SELECT ON farm.koi_photo_scores TO huahai_farm_runtime;
GRANT INSERT (organization_id, photo_id, fish_id, model_version, variety, length_cm, requested_by)
    ON farm.koi_photo_scores TO huahai_farm_runtime;

-- ── 评分进程报到（单行） ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_score_worker (
    singleton boolean PRIMARY KEY DEFAULT true CONSTRAINT koi_score_worker_singleton_check CHECK (singleton),
    model_version text,
    supported jsonb,
    beat_at timestamptz
);
COMMENT ON TABLE farm.koi_score_worker IS
    '锦鲤品相评分进程报到（单行：模型版本、能评的品种与体长区间、最近心跳；只经 farm.koi_score_beat 写）';
ALTER TABLE farm.koi_score_worker OWNER TO huahai_owner;
REVOKE ALL ON farm.koi_score_worker FROM PUBLIC;
REVOKE ALL ON farm.koi_score_worker FROM huahai_farm_runtime;

-- ── 评分进程取任务（跨公司） ────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.koi_score_claim(p_model_version text, p_fresh boolean DEFAULT false)
    RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE picked farm.koi_photo_scores%ROWTYPE; photo_asset uuid;
BEGIN
  PERFORM farm.runtime_task_session();
  -- 只有一个评分进程：刚启动时还在跑的都是上次遗留的
  IF p_fresh IS TRUE THEN
    UPDATE farm.koi_photo_scores
       SET state = 'FAILED', failure_code = 'INTERRUPTED', finished_at = clock_timestamp()
     WHERE state = 'RUNNING';
  END IF;
  UPDATE farm.koi_photo_scores
     SET state = 'FAILED', failure_code = 'TIMEOUT', finished_at = clock_timestamp()
   WHERE state = 'RUNNING' AND lease_until <= clock_timestamp();
  UPDATE farm.koi_photo_scores
     SET state = 'FAILED', failure_code = 'MODEL_CHANGED', finished_at = clock_timestamp()
   WHERE state = 'QUEUED' AND model_version <> p_model_version;
  UPDATE farm.koi_photo_scores s
     SET state = 'FAILED', failure_code = 'PHOTO_GONE', finished_at = clock_timestamp()
   WHERE s.state = 'QUEUED'
     AND NOT EXISTS (
       SELECT 1 FROM farm.koi_fish_photos p
         JOIN farm.koi_fish f ON f.organization_id = p.organization_id AND f.fish_id = p.fish_id
        WHERE p.organization_id = s.organization_id AND p.photo_id = s.photo_id
          AND p.voided_at IS NULL AND f.deleted_at IS NULL);

  SELECT * INTO picked FROM farm.koi_photo_scores
   WHERE state = 'QUEUED'
   ORDER BY requested_at, score_id
   FOR UPDATE SKIP LOCKED LIMIT 1;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  UPDATE farm.koi_photo_scores
     SET state = 'RUNNING', lease_token = gen_random_uuid(),
         lease_until = clock_timestamp() + interval '10 minutes', started_at = clock_timestamp()
   WHERE score_id = picked.score_id
  RETURNING * INTO picked;
  SELECT p.asset_id INTO photo_asset FROM farm.koi_fish_photos p
   WHERE p.organization_id = picked.organization_id AND p.photo_id = picked.photo_id;
  RETURN jsonb_build_object(
    'score_id', picked.score_id, 'organization_id', picked.organization_id, 'lease_token', picked.lease_token,
    'asset_id', photo_asset, 'variety', picked.variety, 'length_cm', picked.length_cm);
END $$;

-- ── 评分进程交结果 ──────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.koi_score_finish(p_score uuid, p_token uuid, p_result jsonb) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  target farm.koi_photo_scores%ROWTYPE;
  outcome text := p_result->>'state';
  v_elapsed integer;
  v_reasons text[];
BEGIN
  PERFORM farm.runtime_task_session();
  SELECT * INTO target FROM farm.koi_photo_scores WHERE score_id = p_score FOR UPDATE;
  IF NOT FOUND OR target.state <> 'RUNNING' OR p_token IS NULL OR target.lease_token IS DISTINCT FROM p_token THEN
    RETURN false;
  END IF;
  -- 耗时：非负整数才记，否则留空
  IF jsonb_typeof(p_result->'elapsed_ms') = 'number'
     AND (p_result->>'elapsed_ms')::numeric BETWEEN 0 AND 2147483646 THEN
    v_elapsed := round((p_result->>'elapsed_ms')::numeric)::integer;
  END IF;

  IF outcome = 'SUCCEEDED'
     AND jsonb_typeof(p_result->'score') = 'number'
     AND (p_result->>'score')::numeric BETWEEN 0 AND 99
     AND (p_result->>'score')::numeric = trunc((p_result->>'score')::numeric)
     AND p_result->>'band' = ANY (ARRAY['TOP10', 'TOP25', 'TOP50', 'REST'])
     AND jsonb_typeof(p_result->'reference_count') = 'number'
     AND (p_result->>'reference_count')::numeric BETWEEN 0 AND 2147483647
     AND (p_result->>'reference_count')::numeric = trunc((p_result->>'reference_count')::numeric)
     AND jsonb_typeof(p_result->'raw_score') = 'number'
     AND abs((p_result->>'raw_score')::numeric) < 1e300 THEN
    UPDATE farm.koi_photo_scores
       SET state = 'SUCCEEDED', score = (p_result->>'score')::numeric::smallint, band = p_result->>'band',
           reference_count = (p_result->>'reference_count')::numeric::integer,
           raw_score = (p_result->>'raw_score')::double precision,
           finished_at = clock_timestamp(), elapsed_ms = v_elapsed
     WHERE score_id = p_score;
    RETURN true;
  END IF;

  IF outcome = 'REJECTED' AND jsonb_typeof(p_result->'reasons') = 'array' THEN
    -- 原因码须是非空字符串；数组为空或有一项不合规都按评分器出错处理
    SELECT array_agg(r.value #>> '{}' ORDER BY r.ordinality) INTO v_reasons
      FROM jsonb_array_elements(p_result->'reasons') WITH ORDINALITY AS r(value, ordinality)
     WHERE jsonb_typeof(r.value) = 'string' AND btrim(r.value #>> '{}') <> '';
    IF coalesce(cardinality(v_reasons), 0) > 0
       AND cardinality(v_reasons) = jsonb_array_length(p_result->'reasons') THEN
      UPDATE farm.koi_photo_scores
         SET state = 'REJECTED', reject_reasons = v_reasons, finished_at = clock_timestamp(), elapsed_ms = v_elapsed
       WHERE score_id = p_score;
      RETURN true;
    END IF;
  END IF;

  IF outcome = 'FAILED' AND jsonb_typeof(p_result->'failure_code') = 'string'
     AND btrim(p_result->>'failure_code') <> '' THEN
    UPDATE farm.koi_photo_scores
       SET state = 'FAILED', failure_code = left(p_result->>'failure_code', 100),
           finished_at = clock_timestamp(), elapsed_ms = v_elapsed
     WHERE score_id = p_score;
    RETURN true;
  END IF;

  -- 状态不认识或值不合规
  UPDATE farm.koi_photo_scores
     SET state = 'FAILED', failure_code = 'SCORER_ERROR', finished_at = clock_timestamp(), elapsed_ms = v_elapsed
   WHERE score_id = p_score;
  RETURN true;
END $$;

-- ── 评分进程报到 / 心跳 ──────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.koi_score_beat(p_model_version text, p_supported jsonb) RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM farm.runtime_task_session();
  INSERT INTO farm.koi_score_worker AS w (singleton, model_version, supported, beat_at)
  VALUES (true, p_model_version, p_supported, clock_timestamp())
  ON CONFLICT (singleton) DO UPDATE
    SET model_version = EXCLUDED.model_version, supported = EXCLUDED.supported, beat_at = EXCLUDED.beat_at;
END $$;

-- ── 评分服务状态（接口用，不要求任务身份） ──────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.koi_score_service() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE result jsonb;
BEGIN
  SELECT jsonb_build_object(
           'model_version', w.model_version, 'supported', w.supported,
           'ready', coalesce(w.beat_at > clock_timestamp() - interval '120 seconds', false))
    INTO result
  FROM farm.koi_score_worker w WHERE w.singleton;
  RETURN result;
END $$;

ALTER FUNCTION farm.koi_score_claim(text, boolean) OWNER TO huahai_owner;
ALTER FUNCTION farm.koi_score_finish(uuid, uuid, jsonb) OWNER TO huahai_owner;
ALTER FUNCTION farm.koi_score_beat(text, jsonb) OWNER TO huahai_owner;
ALTER FUNCTION farm.koi_score_service() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.koi_score_claim(text, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION farm.koi_score_finish(uuid, uuid, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION farm.koi_score_beat(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION farm.koi_score_service() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.koi_score_claim(text, boolean) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.koi_score_finish(uuid, uuid, jsonb) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.koi_score_beat(text, jsonb) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.koi_score_service() TO huahai_farm_runtime;

COMMIT;
