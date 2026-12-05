-- 092：病虫害知识库「AI 拍照识别」——后台识别进程的认领、状态迁移、用量写入，以及训练数据导出读取
--   （见 docs/plans/KB_AI_RECOGNITION_DESIGN_20261205.md §7.3、§7.6、§7.7；表在 090）。
--   函数（全部 SECURITY DEFINER、属主 huahai_owner、只授权 huahai_farm_runtime 执行）：
--     farm.kb_recognition_claim(p_priced_models)：先清扫“已开始且租约过期”的任务（补本次 UNKNOWN 用量；
--       第 1 次且后备可用 → 回排队换后备，否则终态 UNKNOWN），再领取最早一条排队中的、或“已领取未开始、租约已过期”的任务；
--       返回任务整行 + images，没有可领的返回 NULL。p_priced_models = worker 有单价的模型（只用于判断后备可用）。
--     farm.kb_recognition_transition(p_job, p_token, p_operation, p_body)：带租约令牌的状态迁移，
--       发出后的结论（SUCCEEDED / INVALID_RESULT / UNKNOWN / FALLBACK）在同一事务内写本次用量；返回更新后的任务行。
--     farm.kb_recognition_export_rows(p_company, p_since, p_until)：导出某公司时间段内已判断的记录（不含人名、手机号、备注、user_id）。
--   这三个函数是后台进程用的，跨公司，不读 farm.company()（没有 HTTP 路由）。
--   不自动重发：同一模型永不调两次；一条记录最多换一次后备（attempt_no 只能 1 → 2，库层约束兜底）。
--   每次真正发出的调用（写过 STARTED）恰好一条用量，(feature_code, source_id, attempt_no) 唯一。
--   属主 huahai_owner 在生产为安装超级用户，SECURITY DEFINER 下不受行级权限约束。
-- 不改任何已有函数 / 授权；不涉及历史投影函数指纹契约。
-- 可重复执行。回退：sql/baseline/next/rollback/092_kb_recognition_queue_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $require$
BEGIN
  IF to_regclass('farm.kb_recognition_jobs') IS NULL OR to_regclass('farm.model_usage_records') IS NULL THEN
    RAISE EXCEPTION '092 需要先执行 090_kb_recognition.sql';
  END IF;
END $require$;

-- ===== 认领 =====
CREATE OR REPLACE FUNCTION farm.kb_recognition_claim(p_priced_models text[]) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  expired farm.kb_recognition_jobs%ROWTYPE;
  selected farm.kb_recognition_jobs%ROWTYPE;
BEGIN
  -- 1 清扫：已开始且租约过期（进程被杀、发布重启）。调用已经发出，结果未知，同一模型绝不重发。
  FOR expired IN
    SELECT * FROM farm.kb_recognition_jobs
     WHERE state = 'RUNNING' AND attempt_started_at IS NOT NULL AND lease_until <= clock_timestamp()
     ORDER BY created_at, job_id
     FOR UPDATE SKIP LOCKED
  LOOP
    -- 先补本次 UNKNOWN 用量（attempt_no、model、单价都取任务行当前值，即 STARTED 时的快照）
    INSERT INTO farm.model_usage_records(organization_id, actor_id, feature_code, source_id, attempt_no, provider, model,
                                         outcome, input_price, output_price)
    VALUES (expired.organization_id, expired.created_by, 'KB_RECOGNITION', expired.job_id, expired.attempt_no,
            expired.provider, expired.model, 'UNKNOWN', expired.input_price, expired.output_price)
    ON CONFLICT (feature_code, source_id, attempt_no) DO NOTHING;
    IF expired.attempt_no = 1 AND expired.fallback_model IS NOT NULL
       AND expired.fallback_model = ANY(coalesce(p_priced_models, ARRAY[]::text[])) THEN
      -- 第 1 次（主模型）且后备可用：回排队，由后备模型再调一次（保留原 created_at，优先被领走）
      UPDATE farm.kb_recognition_jobs j
         SET state = 'QUEUED', attempt_no = 2, model = j.fallback_model,
             fallback_reason = 'KB_RECOGNITION_ATTEMPT_UNKNOWN', error_code = NULL, attempt_started_at = NULL,
             lease_token = NULL, lease_until = NULL, provider = NULL, input_price = NULL, output_price = NULL,
             version = j.version + 1
       WHERE j.job_id = expired.job_id;
    ELSE
      -- 第 2 次（后备）或没有可用后备：终态结果未知，永不再领取
      UPDATE farm.kb_recognition_jobs j
         SET state = 'UNKNOWN', error_code = 'KB_RECOGNITION_ATTEMPT_UNKNOWN',
             finished_at = clock_timestamp(), version = j.version + 1
       WHERE j.job_id = expired.job_id AND j.state = 'RUNNING';
    END IF;
  END LOOP;

  -- 2 领取：排队中的，或“已领取但还没开始、租约已过期”的（未发出，可安全重领）
  SELECT * INTO selected FROM farm.kb_recognition_jobs
   WHERE state = 'QUEUED'
      OR (state = 'RUNNING' AND attempt_started_at IS NULL AND lease_until <= clock_timestamp())
   ORDER BY created_at, job_id
   FOR UPDATE SKIP LOCKED
   LIMIT 1;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  UPDATE farm.kb_recognition_jobs
     SET state = 'RUNNING', lease_token = gen_random_uuid(), lease_until = clock_timestamp() + interval '90 seconds',
         attempts = attempts + 1, version = version + 1
   WHERE job_id = selected.job_id
  RETURNING * INTO selected;
  RETURN to_jsonb(selected) || jsonb_build_object('images', coalesce((
    SELECT jsonb_agg(jsonb_build_object('position', i.position, 'asset_id', i.asset_id,
                                        'sha256', i.sha256, 'content_type', i.content_type) ORDER BY i.position)
      FROM farm.kb_recognition_images i
     WHERE i.organization_id = selected.organization_id AND i.job_id = selected.job_id), '[]'::jsonb));
END $$;

-- ===== 状态迁移 =====
CREATE OR REPLACE FUNCTION farm.kb_recognition_transition(p_job uuid, p_token uuid, p_operation text,
                                                          p_body jsonb DEFAULT '{}'::jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  selected farm.kb_recognition_jobs%ROWTYPE;
  v_body jsonb := coalesce(p_body, '{}'::jsonb);
  v_started boolean;
  v_error text := v_body->>'error_code';
  v_usage_outcome text;   -- 非空 = 本次操作要写用量（调用已发出）
  v_usage jsonb;
  v_input integer;
  v_image integer;
  v_output integer;
  v_cost numeric;
  v_final text;
BEGIN
  SELECT * INTO selected FROM farm.kb_recognition_jobs
   WHERE job_id = p_job AND lease_token = p_token
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
  END IF;

  IF p_operation = 'READ' THEN
    RETURN to_jsonb(selected);
  END IF;

  -- 其余操作都要求：识别中，且错误码（如有）格式正确
  IF selected.state <> 'RUNNING'
     OR (v_error IS NOT NULL AND v_error !~ '^KB_RECOGNITION_[A-Z0-9_]{1,48}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
  END IF;
  v_started := selected.attempt_started_at IS NOT NULL;

  IF p_operation = 'STARTED' THEN
    -- 写“已开始”标记后调用即视为已发出；之后任何失败都不会用同一模型重发
    IF selected.lease_until <= clock_timestamp() OR v_started
       OR coalesce(v_body->>'provider', '') = '' OR coalesce(v_body->>'prompt_version', '') = ''
       OR coalesce(v_body->>'knowledge_version', '') = ''
       OR jsonb_typeof(v_body->'input_price') IS DISTINCT FROM 'number'
       OR jsonb_typeof(v_body->'output_price') IS DISTINCT FROM 'number'
       OR (v_body->>'input_price')::numeric < 0 OR (v_body->>'output_price')::numeric < 0 THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
    UPDATE farm.kb_recognition_jobs
       SET provider = v_body->>'provider', prompt_version = v_body->>'prompt_version',
           knowledge_version = v_body->>'knowledge_version',
           input_price = (v_body->>'input_price')::numeric, output_price = (v_body->>'output_price')::numeric,
           attempt_started_at = clock_timestamp(),
           primary_called = primary_called OR attempt_no = 1,
           version = version + 1
     WHERE job_id = p_job
    RETURNING * INTO selected;
    RETURN to_jsonb(selected);
  END IF;

  -- 发出后的结论：要求已开始；先确定本次用量的 outcome
  IF p_operation = 'SUCCEEDED' THEN
    IF NOT v_started OR jsonb_typeof(v_body->'result') IS DISTINCT FROM 'object'
       OR pg_column_size(v_body->'result') > 200000 THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
    v_usage_outcome := 'SUCCEEDED';
  ELSIF p_operation = 'INVALID_RESULT' THEN
    IF NOT v_started OR v_error IS NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
    v_usage_outcome := 'SUCCEEDED';   -- 模型正常返回了，只是内容不合格
  ELSIF p_operation = 'UNKNOWN' THEN
    IF NOT v_started OR v_error IS NULL OR coalesce(v_body->>'usage_outcome', '') NOT IN ('FAILED', 'UNKNOWN') THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
    v_usage_outcome := v_body->>'usage_outcome';
  ELSIF p_operation = 'FALLBACK' THEN
    -- 已发出后换后备：只允许第 1 次、且建时冻结了后备
    IF NOT v_started OR selected.attempt_no <> 1 OR selected.fallback_model IS NULL OR v_error IS NULL
       OR coalesce(v_body->>'usage_outcome', '') NOT IN ('SUCCEEDED', 'FAILED', 'UNKNOWN') THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
    v_usage_outcome := v_body->>'usage_outcome';
  ELSIF p_operation = 'FALLBACK_BEFORE_ATTEMPT' THEN
    -- 主模型自身配置问题（不在白名单 / 没单价）：未发出，直接换后备，不写用量
    IF v_started OR selected.attempt_no <> 1 OR selected.fallback_model IS NULL
       OR coalesce(v_error, '') NOT IN ('KB_RECOGNITION_MODEL_INVALID', 'KB_RECOGNITION_PRICE_MISSING') THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
  ELSIF p_operation = 'FAILED_BEFORE_ATTEMPT' THEN
    IF v_started OR v_error IS NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
  ELSE
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
  END IF;

  -- 本次用量：attempt_no、model、单价都取任务行当前快照（必须在改任务行之前写）
  IF v_usage_outcome IS NOT NULL THEN
    v_usage := CASE WHEN jsonb_typeof(v_body->'usage') = 'object' THEN v_body->'usage' ELSE '{}'::jsonb END;
    v_input := (v_usage->>'input_tokens')::integer;
    v_image := (v_usage->>'image_tokens')::integer;
    v_output := (v_usage->>'output_tokens')::integer;
    IF v_input < 0 OR v_image < 0 OR v_output < 0 THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_LEASE_CONFLICT';
    END IF;
    IF v_input IS NOT NULL AND v_output IS NOT NULL THEN
      v_cost := round((v_input * selected.input_price + v_output * selected.output_price) / 1000000.0, 6);
    END IF;
    INSERT INTO farm.model_usage_records(organization_id, actor_id, feature_code, source_id, attempt_no, provider, model,
                                         outcome, input_tokens, image_tokens, output_tokens,
                                         input_price, output_price, cost_yuan)
    VALUES (selected.organization_id, selected.created_by, 'KB_RECOGNITION', selected.job_id, selected.attempt_no,
            selected.provider, selected.model, v_usage_outcome, v_input, v_image, v_output,
            selected.input_price, selected.output_price, v_cost)
    ON CONFLICT (feature_code, source_id, attempt_no) DO NOTHING;
  END IF;

  IF p_operation = 'SUCCEEDED' THEN
    UPDATE farm.kb_recognition_jobs
       SET state = 'SUCCEEDED', result = v_body->'result', image_kind = v_body->>'image_kind',
           image_clear = (v_body->>'image_clear')::boolean, error_code = NULL,
           finished_at = clock_timestamp(), version = version + 1
     WHERE job_id = p_job
    RETURNING * INTO selected;
  ELSIF p_operation IN ('INVALID_RESULT', 'UNKNOWN') THEN
    UPDATE farm.kb_recognition_jobs
       SET state = p_operation, error_code = v_error, finished_at = clock_timestamp(), version = version + 1
     WHERE job_id = p_job
    RETURNING * INTO selected;
  ELSIF p_operation IN ('FALLBACK', 'FALLBACK_BEFORE_ATTEMPT') THEN
    -- 回排队，由后备模型调一次（primary_called 保持原值）
    UPDATE farm.kb_recognition_jobs j
       SET state = 'QUEUED', attempt_no = 2, model = j.fallback_model, fallback_reason = v_error, error_code = NULL,
           attempt_started_at = NULL, lease_token = NULL, lease_until = NULL, provider = NULL,
           input_price = NULL, output_price = NULL, version = j.version + 1
     WHERE j.job_id = p_job
    RETURNING * INTO selected;
  ELSE
    -- FAILED_BEFORE_ATTEMPT：主模型已调过的第 2 次发出前失败 → 终态取第 1 次的结论
    IF selected.attempt_no = 2 AND selected.primary_called THEN
      v_final := CASE WHEN selected.fallback_reason = 'KB_RECOGNITION_RESULT_INVALID'
                      THEN 'INVALID_RESULT' ELSE 'UNKNOWN' END;
    ELSE
      v_final := 'FAILED_BEFORE_ATTEMPT';
    END IF;
    UPDATE farm.kb_recognition_jobs
       SET state = v_final, error_code = v_error, finished_at = clock_timestamp(), version = version + 1
     WHERE job_id = p_job
    RETURNING * INTO selected;
  END IF;
  RETURN to_jsonb(selected);
END $$;

-- ===== 训练数据导出读取 =====
CREATE OR REPLACE FUNCTION farm.kb_recognition_export_rows(p_company uuid, p_since timestamp with time zone,
                                                           p_until timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  -- 只导出至少有一条判断的记录；不含任何人名、手机号、备注、user_id
  RETURN coalesce((
    SELECT jsonb_agg(jsonb_build_object(
             'job_id', j.job_id,
             'species_key', j.species_key,
             'model', j.model,
             'knowledge_version', j.knowledge_version,
             'image_kind', j.image_kind,
             'result', j.result,
             'created_at', j.created_at,
             'images', coalesce((
               SELECT jsonb_agg(jsonb_build_object('position', i.position, 'asset_id', i.asset_id,
                                                   'sha256', i.sha256, 'content_type', i.content_type)
                                ORDER BY i.position)
                 FROM farm.kb_recognition_images i
                WHERE i.organization_id = j.organization_id AND i.job_id = j.job_id), '[]'::jsonb),
             'reviews', (
               SELECT jsonb_agg(jsonb_build_object('verdict', r.verdict, 'answer', r.answer,
                                                   'reviewer_origin', r.reviewer_origin, 'created_at', r.created_at)
                                ORDER BY r.created_at, r.review_id)
                 FROM farm.kb_recognition_reviews r
                WHERE r.organization_id = j.organization_id AND r.job_id = j.job_id))
           ORDER BY j.created_at, j.job_id)
      FROM farm.kb_recognition_jobs j
     WHERE j.organization_id = p_company AND j.created_at >= p_since AND j.created_at < p_until
       AND EXISTS (SELECT 1 FROM farm.kb_recognition_reviews r
                    WHERE r.organization_id = j.organization_id AND r.job_id = j.job_id)), '[]'::jsonb);
END $$;

-- ===== 属主与授权 =====
DO $grants$
DECLARE fn text;
BEGIN
  FOREACH fn IN ARRAY ARRAY[
    'farm.kb_recognition_claim(text[])',
    'farm.kb_recognition_transition(uuid,uuid,text,jsonb)',
    'farm.kb_recognition_export_rows(uuid,timestamp with time zone,timestamp with time zone)'] LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO huahai_farm_runtime', fn);
  END LOOP;
END $grants$;

COMMIT;
