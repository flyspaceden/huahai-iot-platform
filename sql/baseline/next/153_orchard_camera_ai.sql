-- 153：果园摄像头第 2 期——AI 结论、每日存证摘要、任务范围
--   （计划 docs/plans/ORCHARD_CAMERA_PHASE2_PLAN_20261221.md“约定 A”；设计稿 ORCHARD_CAMERA_DESIGN_20261210.md §5.5、§5.6）。
--
--   新表（farm 模式，属主 huahai_owner，REVOKE PUBLIC，开启并强制行级安全，策略 company_boundary）：
--   farm.camera_ai_claims       发给模型之前的占位，主键 (photo_id, pass_no)：同一张照片同一步最多调一次。只追加。
--   farm.camera_ai_judgments    AI 结论，每张照片每一步一行，只追加。地块、视角、拍摄时间、照片指纹和写入时间由触发器抄，
--                               运行账号没有这几列的 INSERT 权限。
--     以上两张运行账号只有 SELECT、INSERT；触发器只放行本公司 AI 轮次的白天照片，不符合报 CAMERA_AI_NOT_ELIGIBLE。
--   farm.camera_evidence_days   每日摘要，一家公司一天一行，不许删；只有第三方凭证两列能从空一起填一次。运行账号只有 SELECT。
--   新视图 farm.orchard_phenology_days（security_invoker）：物候日记，全部来自结论表。
--   新函数（SECURITY DEFINER，只处理 farm.company()）：camera_evidence_seal、camera_evidence_check 给 huahai_farm_runtime；
--   下划线开头的是内部函数，不授给任何人。
--
--   摘要（格式 1）= 下面各行用换行符连接后的 sha256，空值写 '-'：
--     HH-CAMERA-EVIDENCE-v1|公司编号|YYYY-MM-DD|前一条摘要
--     P|照片表各列   （按 received_at 归到北京日期，按 photo_id 排序）
--     J|结论表各列   （按 created_at 归到北京日期，按 judgment_id 排序；params、raw_text、result 先取 sha256）
--   照片表、结论表的每一列都在里面。以后给它们加列要出新格式，不能改格式 1，否则旧日子全部对不上。
--   列里不会出现分隔符：自由文本先取哈希，其余文本列有正则或取值约束，并且不许正好是 '-'（会和空值混）。
--   时间写成微秒整数，不受 TimeZone、DateStyle 影响。
--
--   farm.runtime_task_scopes(...) 逐字继承 122 的原文（122 之后到 152 没有别的迁移改过它），只改两处：
--     · 加 'camera-ai' 一支；· 'camera-routine' 一支加上“相机都拆了，但还有照片或结论没进摘要”的公司。
--   以后再改这个函数的迁移要以本文件为原文。
--
-- 依赖 120、121、122。不改 farm.history_projection_contract 登记的对象，执行前后
-- farm._history_contract_ok() / farm._history_contract_hash() 不变。可重复执行。
-- 回退：sql/baseline/next/rollback/153_orchard_camera_ai_down.sql（三张新表有任何数据时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m153_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 前置检查
DO $$
BEGIN
  IF to_regclass('farm.camera_photos') IS NULL OR to_regclass('farm.camera_rounds') IS NULL THEN
    RAISE EXCEPTION '153 被拒绝：121 尚未执行（farm.camera_photos / camera_rounds 不存在），先执行 121'
      USING ERRCODE = '55000';
  END IF;
  IF NOT coalesce((SELECT p.prosrc LIKE '%-- 122：果园摄像头例行任务%' FROM pg_catalog.pg_proc p
                   WHERE p.oid = to_regprocedure('farm.runtime_task_scopes(text,uuid,uuid,integer)')), false) THEN
    RAISE EXCEPTION '153 被拒绝：farm.runtime_task_scopes 不是 122 的定义，先执行 122' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 占位 ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_ai_claims (
    photo_id uuid NOT NULL REFERENCES farm.camera_photos(photo_id),
    pass_no smallint NOT NULL,
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_ai_claims_pkey PRIMARY KEY (photo_id, pass_no),
    CONSTRAINT camera_ai_claims_pass_check CHECK (pass_no IN (1, 2))
);

-- ── 结论 ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_ai_judgments (
    judgment_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    photo_id uuid NOT NULL REFERENCES farm.camera_photos(photo_id),
    pass_no smallint NOT NULL,
    role text NOT NULL,
    status text NOT NULL,
    error_code text,
    next_step text,
    model text,
    model_reported text,
    prompt_version text,
    knowledge_version text,
    params jsonb,
    raw_text text,
    result jsonb,
    input_tokens integer,
    image_tokens integer,
    output_tokens integer,
    cost_yuan numeric(12,6),
    -- 以下由触发器抄，不收调用方给的值
    unit_id uuid NOT NULL,
    camera_id uuid NOT NULL,
    preset_no smallint,
    view_id uuid NOT NULL,
    sample_tree_id uuid,
    captured_at timestamptz NOT NULL,
    photo_sha256 text NOT NULL,
    created_at timestamptz NOT NULL,
    CONSTRAINT camera_ai_judgments_pkey PRIMARY KEY (judgment_id),
    CONSTRAINT camera_ai_judgments_pass_key UNIQUE (photo_id, pass_no),
    CONSTRAINT camera_ai_judgments_role_check CHECK (
      (pass_no = 1 AND role = 'SCREEN') OR (pass_no = 2 AND role IN ('REVIEW', 'SPOT'))),
    CONSTRAINT camera_ai_judgments_status_check
      CHECK (status IN ('SUCCEEDED', 'INVALID_RESULT', 'FAILED', 'NOT_RUN')),
    CONSTRAINT camera_ai_judgments_error_check CHECK (
      (status = 'SUCCEEDED') = (error_code IS NULL) AND error_code ~ '^CAMERA_AI_[A-Z0-9_]{1,60}$'),
    -- 第 1 步没成就必须交复核：漏写了这张照片永远没人再看，结论又改不了
    CONSTRAINT camera_ai_judgments_next_check CHECK (
      CASE WHEN pass_no = 1 AND status IN ('FAILED', 'INVALID_RESULT') THEN next_step IS NOT DISTINCT FROM 'REVIEW'
           ELSE next_step IS NULL OR (pass_no = 1 AND status = 'SUCCEEDED' AND next_step IN ('REVIEW', 'SPOT'))
      END),
    -- 正好是 '-' 的值在摘要里和空值分不开
    CONSTRAINT camera_ai_judgments_model_check CHECK (model ~ '^[A-Za-z0-9_.:-]{1,128}$' AND model <> '-'),
    CONSTRAINT camera_ai_judgments_reported_check
      CHECK (model_reported ~ '^[A-Za-z0-9_.:-]{1,128}$' AND model_reported <> '-'),
    -- 知识库版本形如 crop:3、koi:1+pathogen:2
    CONSTRAINT camera_ai_judgments_versions_check CHECK (
      prompt_version ~ '^[A-Za-z0-9_.:+-]{1,128}$' AND prompt_version <> '-'
      AND knowledge_version ~ '^[A-Za-z0-9_.:+-]{1,128}$' AND knowledge_version <> '-'),
    CONSTRAINT camera_ai_judgments_answered_check CHECK (
      status NOT IN ('SUCCEEDED', 'INVALID_RESULT')
      OR (model IS NOT NULL AND prompt_version IS NOT NULL AND knowledge_version IS NOT NULL
          AND params IS NOT NULL AND raw_text IS NOT NULL)),
    CONSTRAINT camera_ai_judgments_params_check CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT camera_ai_judgments_raw_check CHECK (char_length(raw_text) <= 20000),
    CONSTRAINT camera_ai_judgments_result_check CHECK (
      (status = 'SUCCEEDED') = (result IS NOT NULL) AND jsonb_typeof(result) = 'object'),
    CONSTRAINT camera_ai_judgments_usage_check
      -- numeric 里 NaN 比什么都大，混进一条，合计成本就全成了 NaN
      CHECK (input_tokens >= 0 AND image_tokens >= 0 AND output_tokens >= 0 AND cost_yuan >= 0
             AND cost_yuan <> 'NaN')
);

-- ── 每日摘要 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_evidence_days (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    day date NOT NULL,
    format smallint NOT NULL,
    photo_count integer NOT NULL,
    judgment_count integer NOT NULL,
    prev_day date,
    prev_digest text,
    digest text NOT NULL,
    sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    tsa_token text,
    tsa_provider text,
    CONSTRAINT camera_evidence_days_pkey PRIMARY KEY (organization_id, day),
    CONSTRAINT camera_evidence_days_format_check CHECK (format = 1),
    CONSTRAINT camera_evidence_days_count_check CHECK (photo_count >= 0 AND judgment_count >= 0),
    CONSTRAINT camera_evidence_days_prev_check
      CHECK ((prev_day IS NULL) = (prev_digest IS NULL) AND prev_day < day),
    CONSTRAINT camera_evidence_days_digest_check
      CHECK (digest ~ '^[0-9a-f]{64}$' AND prev_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_evidence_days_tsa_check CHECK ((tsa_token IS NULL) = (tsa_provider IS NULL))
);

CREATE INDEX IF NOT EXISTS camera_photos_received_idx ON farm.camera_photos (organization_id, received_at);
CREATE INDEX IF NOT EXISTS camera_ai_judgments_created_idx ON farm.camera_ai_judgments (organization_id, created_at);
CREATE INDEX IF NOT EXISTS camera_ai_judgments_unit_idx
    ON farm.camera_ai_judgments (organization_id, unit_id, captured_at);

-- ── 能不能交给 AI ─────────────────────────────────────────────────────────────────
-- 照片是这家公司 AI 轮次的白天照片；第 2 步还要第 1 步说了要做。返回第 1 步的 next_step（第 1 步时为空）
CREATE OR REPLACE FUNCTION farm._camera_ai_eligible(p_organization uuid, p_photo uuid, p_pass smallint) RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  step text;
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM farm.camera_photos p
    JOIN farm.camera_rounds r ON r.organization_id = p.organization_id AND r.round_id = p.round_id
    WHERE p.photo_id = p_photo AND p.organization_id = p_organization AND p.kind = 'DAY_ROUND' AND r.ai_round
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_AI_NOT_ELIGIBLE' USING ERRCODE = '23514';
  END IF;
  IF p_pass = 2 THEN
    SELECT j.next_step INTO step FROM farm.camera_ai_judgments j WHERE j.photo_id = p_photo AND j.pass_no = 1;
    IF step IS NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:CAMERA_AI_NOT_ELIGIBLE' USING ERRCODE = '23514';
    END IF;
  END IF;
  RETURN step;
END
$$;

CREATE OR REPLACE FUNCTION farm.camera_ai_claims_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM farm._camera_ai_eligible(NEW.organization_id, NEW.photo_id, NEW.pass_no);
  -- 另一个进程刚记了“未分析”时不许再占：会白调一次模型，结论还写不进去。用唯一冲突的码，和没抢到一样处理
  IF EXISTS (SELECT 1 FROM farm.camera_ai_judgments j WHERE j.photo_id = NEW.photo_id AND j.pass_no = NEW.pass_no) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_AI_ALREADY_JUDGED' USING ERRCODE = '23505';
  END IF;
  NEW.claimed_at := clock_timestamp();
  RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION farm.camera_ai_judgments_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  step text;
BEGIN
  step := farm._camera_ai_eligible(NEW.organization_id, NEW.photo_id, NEW.pass_no);
  IF (NEW.pass_no = 2 AND NEW.role IS DISTINCT FROM step)
     OR (NEW.status IS DISTINCT FROM 'NOT_RUN' AND NOT EXISTS (
           SELECT 1 FROM farm.camera_ai_claims c WHERE c.photo_id = NEW.photo_id AND c.pass_no = NEW.pass_no)) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_AI_NOT_ELIGIBLE' USING ERRCODE = '23514';
  END IF;
  SELECT p.unit_id, p.camera_id, v.preset_no, p.view_id, v.sample_tree_id, p.captured_at, p.sha256
    INTO STRICT NEW.unit_id, NEW.camera_id, NEW.preset_no, NEW.view_id, NEW.sample_tree_id, NEW.captured_at,
                NEW.photo_sha256
  FROM farm.camera_photos p JOIN farm.camera_views v ON v.view_id = p.view_id
  WHERE p.photo_id = NEW.photo_id;
  NEW.created_at := clock_timestamp();
  RETURN NEW;
END
$$;

-- 摘要行：不许删，只有第三方凭证两列能从空一起填一次
CREATE OR REPLACE FUNCTION farm.camera_evidence_days_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  rest farm.camera_evidence_days%ROWTYPE;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    rest := NEW;
    rest.tsa_token := NULL;
    rest.tsa_provider := NULL;
    -- OLD 两列都空时才可能相等，所以填过一次就再也改不了
    IF rest IS NOT DISTINCT FROM OLD AND NEW.tsa_token IS NOT NULL AND NEW.tsa_provider IS NOT NULL THEN
      RETURN NEW;
    END IF;
  END IF;
  RAISE EXCEPTION 'HUAI_REASON:CAMERA_EVIDENCE_IMMUTABLE' USING ERRCODE = '23514';
END
$$;

DROP TRIGGER IF EXISTS camera_ai_claims_guard ON farm.camera_ai_claims;
CREATE TRIGGER camera_ai_claims_guard BEFORE INSERT ON farm.camera_ai_claims
    FOR EACH ROW EXECUTE FUNCTION farm.camera_ai_claims_guard();
DROP TRIGGER IF EXISTS camera_ai_judgments_guard ON farm.camera_ai_judgments;
CREATE TRIGGER camera_ai_judgments_guard BEFORE INSERT ON farm.camera_ai_judgments
    FOR EACH ROW EXECUTE FUNCTION farm.camera_ai_judgments_guard();
DROP TRIGGER IF EXISTS camera_evidence_days_guard ON farm.camera_evidence_days;
CREATE TRIGGER camera_evidence_days_guard BEFORE UPDATE OR DELETE ON farm.camera_evidence_days
    FOR EACH ROW EXECUTE FUNCTION farm.camera_evidence_days_guard();

-- ── 属主、只追加、行级安全、授权 ────────────────────────────────────────────────────
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['camera_ai_claims', 'camera_ai_judgments', 'camera_evidence_days'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE farm.%I FROM PUBLIC', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
    EXECUTE format('CREATE POLICY company_boundary ON farm.%I '
                   'USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company())', t);
    EXECUTE format('GRANT SELECT ON TABLE farm.%I TO huahai_farm_runtime', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['camera_ai_claims', 'camera_ai_judgments'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS immutable_history ON farm.%I', t);
    EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I '
                   'FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()', t);
  END LOOP;
END $$;
GRANT INSERT ON TABLE farm.camera_ai_claims TO huahai_farm_runtime;
GRANT INSERT (judgment_id, organization_id, photo_id, pass_no, role, status, error_code, next_step, model,
              model_reported, prompt_version, knowledge_version, params, raw_text, result, input_tokens,
              image_tokens, output_tokens, cost_yuan)
  ON TABLE farm.camera_ai_judgments TO huahai_farm_runtime;

-- ── 物候日记 ─────────────────────────────────────────────────────────────────────
-- 归并的键里带地块：视角当天改挂到别的地块时两块地各留各的，按地块查也能用上索引
CREATE OR REPLACE VIEW farm.orchard_phenology_days WITH (security_invoker = true) AS
SELECT DISTINCT ON (d.organization_id, d.unit_id, d.day, d.sample_tree_id, d.pano_camera, d.pano_preset)
       d.organization_id, d.unit_id, d.day,
       CASE WHEN d.sample_tree_id IS NULL THEN 'PANORAMA' ELSE 'TREE' END AS purpose,
       d.sample_tree_id, d.camera_id, d.preset_no, d.photo_id, d.judgment_id, d.captured_at,
       d.result->>'phenology' AS phenology, d.result->>'flower' AS flower, d.result->>'fruit' AS fruit
FROM (
  SELECT j.*, (j.captured_at AT TIME ZONE 'Asia/Shanghai')::date AS day,
         CASE WHEN j.sample_tree_id IS NULL THEN j.camera_id END AS pano_camera,
         CASE WHEN j.sample_tree_id IS NULL THEN j.preset_no END AS pano_preset
  FROM farm.camera_ai_judgments j
  -- 每张照片的最终结论：第 2 步成功取第 2 步，否则取成功的第 1 步
  WHERE j.status = 'SUCCEEDED'
    AND (j.pass_no = 2 OR NOT EXISTS (
          SELECT 1 FROM farm.camera_ai_judgments k
          WHERE k.photo_id = j.photo_id AND k.pass_no = 2 AND k.status = 'SUCCEEDED'))
) d
WHERE d.result->'usable' = 'true'::jsonb
ORDER BY d.organization_id, d.unit_id, d.day, d.sample_tree_id, d.pano_camera, d.pano_preset,
         (coalesce(d.result->>'phenology', 'UNKNOWN') <> 'UNKNOWN') DESC, d.captured_at DESC, d.photo_id DESC;
ALTER VIEW farm.orchard_phenology_days OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.orchard_phenology_days FROM PUBLIC;
GRANT SELECT ON TABLE farm.orchard_phenology_days TO huahai_farm_runtime;

-- ── 每日摘要 ─────────────────────────────────────────────────────────────────────
-- 北京时间过了凌晨 2 点才算前一天：给跨零点还没提交的写入留出时间
CREATE OR REPLACE FUNCTION farm._camera_evidence_last_day(p_now timestamptz) RETURNS date
    LANGUAGE sql IMMUTABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT ((p_now AT TIME ZONE 'Asia/Shanghai') - interval '2 hours')::date - 1
$$;

CREATE OR REPLACE FUNCTION farm._camera_evidence_digest(
    p_organization uuid, p_day date, p_format smallint, p_prev_digest text,
    OUT photo_count integer, OUT judgment_count integer, OUT digest text)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  day_start timestamptz := p_day::timestamp AT TIME ZONE 'Asia/Shanghai';
  day_end timestamptz := (p_day + 1)::timestamp AT TIME ZONE 'Asia/Shanghai';
  photo_lines text;
  judgment_lines text;
BEGIN
  IF p_format IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'HUAI_REASON:CAMERA_EVIDENCE_FORMAT_UNKNOWN'; END IF;

  SELECT count(*), string_agg(concat_ws('|', 'P',
      p.photo_id, p.gateway_id, p.camera_id, p.view_id, p.unit_id, coalesce(p.round_id::text, '-'), p.kind,
      (extract(epoch FROM p.captured_at) * 1000000)::bigint, (extract(epoch FROM p.received_at) * 1000000)::bigint,
      p.asset_id, coalesce(p.thumb_asset_id::text, '-'), p.sha256, p.width, p.height),
    E'\n' ORDER BY p.photo_id)
  INTO photo_count, photo_lines
  FROM farm.camera_photos p
  WHERE p.organization_id = p_organization AND p.received_at >= day_start AND p.received_at < day_end;

  SELECT count(*), string_agg(concat_ws('|', 'J',
      j.judgment_id, j.photo_id, j.pass_no, j.role, j.status, coalesce(j.error_code, '-'), coalesce(j.next_step, '-'),
      coalesce(j.model, '-'), coalesce(j.model_reported, '-'), coalesce(j.prompt_version, '-'),
      coalesce(j.knowledge_version, '-'),
      coalesce(encode(sha256(convert_to(j.params::text, 'UTF8')), 'hex'), '-'),
      coalesce(encode(sha256(convert_to(j.raw_text, 'UTF8')), 'hex'), '-'),
      coalesce(encode(sha256(convert_to(j.result::text, 'UTF8')), 'hex'), '-'),
      coalesce(j.input_tokens::text, '-'), coalesce(j.image_tokens::text, '-'), coalesce(j.output_tokens::text, '-'),
      coalesce(j.cost_yuan::text, '-'), j.unit_id, j.camera_id, coalesce(j.preset_no::text, '-'), j.view_id,
      coalesce(j.sample_tree_id::text, '-'), (extract(epoch FROM j.captured_at) * 1000000)::bigint, j.photo_sha256,
      (extract(epoch FROM j.created_at) * 1000000)::bigint),
    E'\n' ORDER BY j.judgment_id)
  INTO judgment_count, judgment_lines
  FROM farm.camera_ai_judgments j
  WHERE j.organization_id = p_organization AND j.created_at >= day_start AND j.created_at < day_end;

  digest := encode(sha256(convert_to(concat_ws(E'\n',
    concat_ws('|', 'HH-CAMERA-EVIDENCE-v1', p_organization, to_char(p_day::timestamp, 'YYYY-MM-DD'), coalesce(p_prev_digest, '-')),
    photo_lines, judgment_lines), 'UTF8')), 'hex');
END
$$;

-- 从公司第一张照片那天起每天一条，没有照片的日子也写；漏掉的按顺序补，最多 p_limit 天。返回新写的天数
CREATE OR REPLACE FUNCTION farm.camera_evidence_seal(p_limit integer) RETURNS integer
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  org uuid := farm.company();
  last_day date := farm._camera_evidence_last_day(clock_timestamp());
  before_day date;
  before_digest text;
  this_day date;
  made record;
  written integer := 0;
BEGIN
  IF org IS NULL OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 31 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('camera-evidence:' || org::text, 0));
  SELECT e.day, e.digest INTO before_day, before_digest
  FROM farm.camera_evidence_days e WHERE e.organization_id = org ORDER BY e.day DESC LIMIT 1;
  IF before_day IS NULL THEN
    SELECT (min(p.received_at) AT TIME ZONE 'Asia/Shanghai')::date INTO this_day
    FROM farm.camera_photos p WHERE p.organization_id = org;
  ELSE
    this_day := before_day + 1;
  END IF;
  -- 还没有照片时 this_day 为空，一天都不写
  WHILE this_day <= last_day AND written < p_limit LOOP
    SELECT * INTO made FROM farm._camera_evidence_digest(org, this_day, 1::smallint, before_digest);
    INSERT INTO farm.camera_evidence_days(organization_id, day, format, photo_count, judgment_count,
                                          prev_day, prev_digest, digest)
    VALUES (org, this_day, 1, made.photo_count, made.judgment_count, before_day, before_digest, made.digest);
    before_day := this_day;
    before_digest := made.digest;
    this_day := this_day + 1;
    written := written + 1;
  END LOOP;
  RETURN written;
END
$$;

-- 重算某一天，和存下的比；再看和前一条接不接得上，然后从这天起逐天重算、逐天比链接，一直到最新一天。
-- 只比这天不够：把内容、当天摘要和后一天一起改掉，这天自己就对得上了，断口只是往后挪。
-- broken_day 是第一个对不上的日子。查不出的只有把那天到最新一天的摘要全部重算（或删掉重补），那要靠平台外留的摘要来比
CREATE OR REPLACE FUNCTION farm.camera_evidence_check(p_day date) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  org uuid := farm.company();
  kept farm.camera_evidence_days%ROWTYPE;
  earlier farm.camera_evidence_days%ROWTYPE;
  before_it farm.camera_evidence_days%ROWTYPE;
  later farm.camera_evidence_days%ROWTYPE;
  made record;
  made_later record;
  verdict text := 'MATCH';
  broken date;
BEGIN
  IF org IS NULL OR p_day IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT * INTO kept FROM farm.camera_evidence_days e WHERE e.organization_id = org AND e.day = p_day;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('day', p_day, 'state', 'NOT_SEALED', 'digest', NULL, 'recomputed', NULL, 'broken_day', NULL,
                              'photo_count', NULL, 'judgment_count', NULL, 'sealed_at', NULL);
  END IF;
  SELECT * INTO made FROM farm._camera_evidence_digest(org, p_day, kept.format, kept.prev_digest);
  -- 前一条取库里紧挨着的那条，不按 prev_day 去找：前一条被删、或 prev_day 被改都看得出来
  SELECT * INTO earlier FROM farm.camera_evidence_days e
  WHERE e.organization_id = org AND e.day < p_day ORDER BY e.day DESC LIMIT 1;
  IF (made.digest, made.photo_count, made.judgment_count)
       IS DISTINCT FROM (kept.digest, kept.photo_count, kept.judgment_count) THEN
    verdict := 'CHANGED';
  ELSIF (earlier.day, earlier.digest) IS DISTINCT FROM (kept.prev_day, kept.prev_digest) THEN
    broken := p_day;
  ELSE
    before_it := kept;
    FOR later IN SELECT * FROM farm.camera_evidence_days e
                 WHERE e.organization_id = org AND e.day > p_day ORDER BY e.day LOOP
      SELECT * INTO made_later FROM farm._camera_evidence_digest(org, later.day, later.format, later.prev_digest);
      IF (later.prev_day, later.prev_digest) IS DISTINCT FROM (before_it.day, before_it.digest)
         OR (made_later.digest, made_later.photo_count, made_later.judgment_count)
              IS DISTINCT FROM (later.digest, later.photo_count, later.judgment_count) THEN
        broken := later.day;
        EXIT;
      END IF;
      before_it := later;
    END LOOP;
  END IF;
  IF broken IS NOT NULL THEN verdict := 'CHAIN_BROKEN'; END IF;
  RETURN jsonb_build_object('day', p_day, 'state', verdict, 'digest', kept.digest, 'recomputed', made.digest,
                            'broken_day', broken,
                            'photo_count', kept.photo_count, 'judgment_count', kept.judgment_count,
                            'sealed_at', kept.sealed_at);
END
$$;

DO $$
DECLARE
  f text;
BEGIN
  FOREACH f IN ARRAY ARRAY[
    '_camera_ai_eligible(uuid,uuid,smallint)', 'camera_ai_claims_guard()', 'camera_ai_judgments_guard()',
    'camera_evidence_days_guard()', '_camera_evidence_last_day(timestamptz)',
    '_camera_evidence_digest(uuid,date,smallint,text)', 'camera_evidence_seal(integer)', 'camera_evidence_check(date)'
  ] LOOP
    EXECUTE format('ALTER FUNCTION farm.%s OWNER TO huahai_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION farm.%s FROM PUBLIC', f);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION farm.camera_evidence_seal(integer) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.camera_evidence_check(date) TO huahai_farm_runtime;

-- ── 任务范围：122 原文，只加 camera-ai 一支、改 camera-routine 一支 ────────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine',
  'ai-reports','camera-routine','camera-ai')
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
    -- 100：有在用的地块（土壤预警），或有配了测点的气象站（基地天气预警）
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
      AND u.status='ACTIVE' AND u.unit_type='FIELD')
    OR EXISTS(SELECT 1 FROM farm.alert_weather_sources ws WHERE ws.organization_id=o.organization_id
      AND cardinality(ws.observed_point_ids)>0)
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  -- 095：AI 分析报告任务：这家公司有未收回、已填保险期的授权，或有可领的报告任务（授权失效后由任务进程收尾）
  WHEN 'ai-reports' THEN EXISTS(SELECT 1 FROM farm.insurer_grants g WHERE g.organization_id=o.organization_id
    AND g.status='ACTIVE' AND g.insured_from IS NOT NULL)
    OR EXISTS(SELECT 1 FROM farm.ai_report_jobs j WHERE j.organization_id=o.organization_id
      AND (j.status IN('PENDING','RUNNING')
        OR (j.status='FAILED' AND j.attempts<3 AND j.lease_until<=clock_timestamp())))
  -- 122：果园摄像头例行任务（生成拍照轮次）：有在用相机的公司
  WHEN 'camera-routine' THEN EXISTS(SELECT 1 FROM farm.cameras c
    WHERE c.organization_id=o.organization_id AND c.status='ACTIVE')
    -- 153：相机都拆了，但还有照片或结论没进每日摘要
    OR EXISTS(SELECT 1 FROM farm.camera_photos p WHERE p.organization_id=o.organization_id
      AND p.received_at>=coalesce((SELECT (max(e.day)+1)::timestamp AT TIME ZONE 'Asia/Shanghai'
        FROM farm.camera_evidence_days e WHERE e.organization_id=o.organization_id),'-infinity'))
    OR EXISTS(SELECT 1 FROM farm.camera_ai_judgments j WHERE j.organization_id=o.organization_id
      AND j.created_at>=coalesce((SELECT (max(e.day)+1)::timestamp AT TIME ZONE 'Asia/Shanghai'
        FROM farm.camera_evidence_days e WHERE e.organization_id=o.organization_id),'-infinity'))
  -- 153：AI 看照片：平台 7 天内收到、还没做第 1 步或在等第 2 步的照片
  WHEN 'camera-ai' THEN EXISTS(SELECT 1 FROM farm.camera_photos p
    JOIN farm.camera_rounds r ON r.organization_id=p.organization_id AND r.round_id=p.round_id AND r.ai_round
    LEFT JOIN farm.camera_ai_judgments j1 ON j1.photo_id=p.photo_id AND j1.pass_no=1
    WHERE p.organization_id=o.organization_id AND p.kind='DAY_ROUND'
      AND p.received_at>=clock_timestamp()-interval '7 days'
      AND (j1.photo_id IS NULL OR (j1.next_step IS NOT NULL AND NOT EXISTS(SELECT 1 FROM farm.camera_ai_judgments j2
        WHERE j2.photo_id=p.photo_id AND j2.pass_no=2))))
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m153_contract) THEN
    RAISE EXCEPTION '153 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
