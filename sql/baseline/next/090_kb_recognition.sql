-- 090：病虫害知识库「AI 拍照识别」——四张表、上传用途、成员/建任务/读取/判断/照片可见函数
--   （见 docs/plans/KB_AI_RECOGNITION_DESIGN_20261205.md、KB_AI_RECOGNITION_API_CONTRACT_20261205.md）。
--   表（全部归 huahai_owner、ENABLE + FORCE RLS、策略 company_boundary、运行角色没有任何表权限）：
--     farm.kb_recognition_jobs：识别任务。建时冻结主模型 primary_model、后备模型 fallback_model（可空），
--       attempt_no 只能是 1（主模型）或 2（后备模型），库层约束保证一条记录最多换一次、不会两次用同一模型；
--       只有 SUCCEEDED 才有 result；同一 (公司, 发起人, client_job_id) 只有一条（幂等）。
--     farm.kb_recognition_images：任务的 1～3 张照片（引用 farm.media_assets 的 KB_RECOGNITION 照片）。
--     farm.kb_recognition_reviews：人工判断对错，只追加（更新、删除被 farm.reject_history_mutation 拒绝）。
--     farm.model_usage_records：每次真正发出的模型调用一行，(feature_code, source_id, attempt_no) 唯一，只追加。
--       本迁移只建表，写入在 092。
--   farm.media_assets 上传用途增加 'KB_RECOGNITION'（共 6 值）。
--   函数（全部 SECURITY DEFINER、属主 huahai_owner、只授权 huahai_farm_runtime 执行）：
--     farm.kb_recognition_member()：当前人是本公司 ACTIVE 成员（且业务账号 ACTIVE），或本公司权限负责人；
--     farm.kb_recognition_create(...)：建任务（平台身份只读、成员、品种、备注、塘、照片校验；同号同内容重放）；
--     farm.kb_recognition_retry(...)：按原记录的品种/塘/备注/照片建新记录，模型按当前配置重新冻结；
--     farm.kb_recognition_get(...) / farm.kb_recognition_list(...)：按查看口径读任务（看不到返回 NULL / 不列出）；
--     farm.kb_recognition_add_review(...)：判对错（只接受 COMPANY / PLATFORM 口径，只判 SUCCEEDED 记录）；
--     farm.kb_recognition_asset_visible(...)：照片是否被本公司一条在该口径下可见的识别记录引用。
--   查看口径 p_view：MINE / COMPANY 要求 farm.kb_recognition_member()；PLATFORM 要求 farm.platform_super_admin='true'
--     且 farm.admin_id、farm.actor() 都非空。MINE 只看“自己发起的，或关联了自己能看的塘的”记录。
--   内部辅助函数 farm._kb_recognition_*（不授权给运行角色）。
--   属主 huahai_owner 在生产为安装超级用户，SECURITY DEFINER 下不受行级权限约束，
--     所以函数内所有读写都显式按 farm.company() 过滤，不依赖表上的 company_boundary 策略。
-- 不改任何已有函数 / 授权；不涉及历史投影函数指纹契约（新函数不在契约清单内）。
-- 可重复执行。回退：sql/baseline/next/rollback/090_kb_recognition_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS farm.kb_recognition_jobs (
  job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
  created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
  origin text NOT NULL CHECK (origin IN ('MINIAPP', 'ADMIN_WEB')),
  admin_user_id uuid REFERENCES iam.admin_users(user_id),
  client_job_id uuid NOT NULL,
  request_hash text NOT NULL,
  species_key text NOT NULL CHECK (species_key IN ('fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood')),
  unit_id uuid,
  note text NOT NULL DEFAULT '' CHECK (char_length(note) <= 200),
  state text NOT NULL DEFAULT 'QUEUED'
    CHECK (state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED_BEFORE_ATTEMPT', 'UNKNOWN', 'INVALID_RESULT')),
  primary_model text NOT NULL,
  fallback_model text CHECK (fallback_model IS NULL OR fallback_model <> primary_model),
  attempt_no smallint NOT NULL DEFAULT 1 CHECK (attempt_no IN (1, 2)),
  model text NOT NULL,
  primary_called boolean NOT NULL DEFAULT false,
  fallback_reason text,
  provider text,
  prompt_version text,
  knowledge_version text,
  input_price numeric(12,6),
  output_price numeric(12,6),
  lease_token uuid,
  lease_until timestamptz,
  attempts integer NOT NULL DEFAULT 0,
  attempt_started_at timestamptz,
  error_code text,
  result jsonb,
  image_kind text CHECK (image_kind IS NULL OR image_kind IN ('PHONE_PHOTO', 'MICROSCOPE', 'UNKNOWN')),
  image_clear boolean,
  retry_of uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  version bigint NOT NULL DEFAULT 1,
  CONSTRAINT kb_recognition_jobs_origin_admin_check CHECK ((origin = 'ADMIN_WEB') = (admin_user_id IS NOT NULL)),
  CONSTRAINT kb_recognition_jobs_result_check CHECK ((state = 'SUCCEEDED') = (result IS NOT NULL)),
  -- 第 1 次一定是主模型；第 2 次一定是建时冻结的后备模型（且后备 ≠ 主模型）：同一记录最多换一次、不会两次用同一模型
  CONSTRAINT kb_recognition_jobs_attempt_model_check CHECK (
    (attempt_no = 1 AND model = primary_model)
    OR (attempt_no = 2 AND fallback_model IS NOT NULL AND model = fallback_model)),
  CONSTRAINT kb_recognition_jobs_fallback_reason_check CHECK ((attempt_no = 2) = (fallback_reason IS NOT NULL)),
  UNIQUE (organization_id, job_id),
  UNIQUE (organization_id, created_by, client_job_id),
  FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id),
  FOREIGN KEY (organization_id, retry_of) REFERENCES farm.kb_recognition_jobs(organization_id, job_id)
);
CREATE INDEX IF NOT EXISTS kb_recognition_jobs_state_idx ON farm.kb_recognition_jobs (state, created_at);
CREATE INDEX IF NOT EXISTS kb_recognition_jobs_list_idx
  ON farm.kb_recognition_jobs (organization_id, created_at DESC, job_id DESC);
CREATE INDEX IF NOT EXISTS kb_recognition_jobs_unit_idx ON farm.kb_recognition_jobs (organization_id, unit_id);

CREATE TABLE IF NOT EXISTS farm.kb_recognition_images (
  organization_id uuid NOT NULL,
  job_id uuid NOT NULL,
  position integer NOT NULL CHECK (position BETWEEN 1 AND 3),
  asset_id uuid NOT NULL,
  sha256 text NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
  content_type text NOT NULL,
  width integer NOT NULL CHECK (width > 0),
  height integer NOT NULL CHECK (height > 0),
  PRIMARY KEY (job_id, position),
  UNIQUE (job_id, asset_id),
  FOREIGN KEY (organization_id, job_id) REFERENCES farm.kb_recognition_jobs(organization_id, job_id),
  FOREIGN KEY (organization_id, asset_id) REFERENCES farm.media_assets(organization_id, asset_id)
);
CREATE INDEX IF NOT EXISTS kb_recognition_images_asset_idx ON farm.kb_recognition_images (organization_id, asset_id);

CREATE TABLE IF NOT EXISTS farm.kb_recognition_reviews (
  review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  job_id uuid NOT NULL,
  reviewer_id uuid NOT NULL REFERENCES farm.business_users(user_id),
  reviewer_origin text NOT NULL CHECK (reviewer_origin IN ('COMPANY', 'PLATFORM')),
  admin_user_id uuid,
  client_command_id uuid NOT NULL,
  request_hash text NOT NULL,
  verdict text NOT NULL CHECK (verdict IN ('CORRECT', 'WRONG')),
  answer jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (job_id, reviewer_id, client_command_id),
  FOREIGN KEY (organization_id, job_id) REFERENCES farm.kb_recognition_jobs(organization_id, job_id)
);

CREATE TABLE IF NOT EXISTS farm.model_usage_records (
  usage_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
  actor_id uuid REFERENCES farm.business_users(user_id),
  feature_code text NOT NULL CHECK (feature_code ~ '^[A-Z][A-Z0-9_]{1,63}$'),
  source_id uuid NOT NULL,
  attempt_no smallint NOT NULL DEFAULT 1 CHECK (attempt_no >= 1),
  provider text NOT NULL,
  model text NOT NULL,
  outcome text NOT NULL CHECK (outcome IN ('SUCCEEDED', 'FAILED', 'UNKNOWN')),
  input_tokens integer,
  image_tokens integer,
  output_tokens integer,
  input_price numeric(12,6) NOT NULL,
  output_price numeric(12,6) NOT NULL,
  cost_yuan numeric(18,6),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  -- 每次调用一行；识别最多 2 行（attempt_no 上限由任务表约束）
  UNIQUE (feature_code, source_id, attempt_no)
);

DROP TRIGGER IF EXISTS immutable_history ON farm.kb_recognition_reviews;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.kb_recognition_reviews
  FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
DROP TRIGGER IF EXISTS immutable_history ON farm.model_usage_records;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.model_usage_records
  FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

DO $tables$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['kb_recognition_jobs', 'kb_recognition_images', 'kb_recognition_reviews', 'model_usage_records'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
    EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING (organization_id = farm.company()) '
                   'WITH CHECK (organization_id = farm.company())', t);
    EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC', t);
    EXECUTE format('REVOKE ALL ON farm.%I FROM huahai_farm_runtime', t);
  END LOOP;
END $tables$;

-- 上传用途增加 KB_RECOGNITION（原 5 值保留）
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check CHECK (
  upload_purpose IS NULL OR upload_purpose IN
    ('POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION'));

-- ===== 内部辅助（不授权给运行角色）=====

-- 查看口径本身是否成立（不看具体记录）
CREATE OR REPLACE FUNCTION farm._kb_recognition_view_ok(p_view text) RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF farm.company() IS NULL OR farm.actor() IS NULL THEN
    RETURN false;
  END IF;
  IF p_view IN ('MINE', 'COMPANY') THEN
    RETURN farm.kb_recognition_member();
  END IF;
  IF p_view = 'PLATFORM' THEN
    RETURN current_setting('farm.platform_super_admin', true) = 'true'
       AND nullif(current_setting('farm.admin_id', true), '') IS NOT NULL;
  END IF;
  RETURN false;
END $$;

-- 口径成立后，单条记录是否可见（MINE：自己发起的，或关联了自己能看的塘的）
CREATE OR REPLACE FUNCTION farm._kb_recognition_row_ok(p_view text, p_created_by uuid, p_unit uuid) RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF p_view <> 'MINE' THEN
    RETURN true;
  END IF;
  RETURN p_created_by = farm.actor() OR (p_unit IS NOT NULL AND farm.can_read_unit(p_unit));
END $$;

-- 任务行 JSON（get / list 每项）。时间为 UTC、带微秒（列表游标需要精确的 created_at）。
CREATE OR REPLACE FUNCTION farm._kb_recognition_job_json(j farm.kb_recognition_jobs) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE ts constant text := 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"';
BEGIN
  RETURN jsonb_build_object(
    'job_id', j.job_id,
    'organization_id', j.organization_id,
    'species_key', j.species_key,
    'unit_id', j.unit_id,
    'unit_name', (SELECT u.name FROM farm.production_units u
                  WHERE u.organization_id = j.organization_id AND u.unit_id = j.unit_id),
    'note', j.note,
    'origin', j.origin,
    'state', j.state,
    'error_code', j.error_code,
    'model', j.model,
    'attempt_no', j.attempt_no,
    'prompt_version', j.prompt_version,
    'knowledge_version', j.knowledge_version,
    'result', j.result,
    'image_kind', j.image_kind,
    'created_at', to_char(j.created_at AT TIME ZONE 'UTC', ts),
    'finished_at', to_char(j.finished_at AT TIME ZONE 'UTC', ts),
    'created_by', j.created_by,
    'creator_name', (SELECT b.display_name FROM farm.business_users b WHERE b.user_id = j.created_by),
    'retry_of', j.retry_of,
    'images', coalesce((
      SELECT jsonb_agg(jsonb_build_object('index', i.position, 'asset_id', i.asset_id,
                                          'width', i.width, 'height', i.height) ORDER BY i.position)
      FROM farm.kb_recognition_images i
      WHERE i.organization_id = j.organization_id AND i.job_id = j.job_id), '[]'::jsonb),
    -- 平台最新的判断优先，否则公司最新的；不返回判断历史
    'review', (
      SELECT jsonb_build_object('verdict', r.verdict, 'answer', r.answer, 'reviewer_origin', r.reviewer_origin,
                                'reviewer_name', b.display_name,
                                'reviewed_at', to_char(r.created_at AT TIME ZONE 'UTC', ts))
      FROM farm.kb_recognition_reviews r
      LEFT JOIN farm.business_users b ON b.user_id = r.reviewer_id
      WHERE r.organization_id = j.organization_id AND r.job_id = j.job_id
      ORDER BY (r.reviewer_origin = 'PLATFORM') DESC, r.created_at DESC, r.review_id DESC
      LIMIT 1));
END $$;

-- 照片清单校验：[{asset_id,width,height}]，1～3 个、不重复、本人上传的已校验 KB_RECOGNITION 照片
CREATE OR REPLACE FUNCTION farm._kb_recognition_check_images(p_images jsonb) RETURNS void
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE item jsonb; n integer; ok integer;
BEGIN
  IF p_images IS NULL OR jsonb_typeof(p_images) <> 'array' THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_ASSET_INVALID' USING ERRCODE = '22023';
  END IF;
  n := jsonb_array_length(p_images);
  IF n < 1 OR n > 3 THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_ASSET_INVALID' USING ERRCODE = '22023';
  END IF;
  FOR item IN SELECT value FROM jsonb_array_elements(p_images) LOOP
    IF jsonb_typeof(item) <> 'object'
       OR coalesce(item->>'asset_id', '') !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
       OR jsonb_typeof(item->'width') IS DISTINCT FROM 'number'
       OR jsonb_typeof(item->'height') IS DISTINCT FROM 'number'
       OR (item->>'width') !~ '^[1-9][0-9]{0,8}$'
       OR (item->>'height') !~ '^[1-9][0-9]{0,8}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_ASSET_INVALID' USING ERRCODE = '22023';
    END IF;
  END LOOP;
  SELECT count(DISTINCT a.asset_id) INTO ok
  FROM jsonb_array_elements(p_images) e
  JOIN farm.media_assets a ON a.organization_id = farm.company() AND a.asset_id = (e.value->>'asset_id')::uuid
  WHERE a.uploaded_by = farm.actor() AND a.upload_purpose = 'KB_RECOGNITION' AND a.upload_state = 'VERIFIED'
    AND a.content_type IN ('image/jpeg', 'image/png') AND a.byte_size <= 20000000
    AND a.sha256 ~ '^[a-f0-9]{64}$';
  -- 每个都合格且互不重复
  IF ok <> n THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_ASSET_INVALID' USING ERRCODE = '22023';
  END IF;
END $$;

-- ===== 对外函数 =====

CREATE OR REPLACE FUNCTION farm.kb_recognition_member() RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid;
BEGIN
  org := farm.company();
  who := farm.actor();
  IF org IS NULL OR who IS NULL THEN
    RETURN false;
  END IF;
  RETURN EXISTS (
           SELECT 1 FROM farm.company_memberships m
           JOIN farm.business_users b ON b.user_id = m.user_id
           WHERE m.organization_id = org AND m.user_id = who AND m.status = 'ACTIVE' AND b.status = 'ACTIVE')
      OR coalesce(farm.current_actor_is_company_permission_owner(), false);
END $$;

CREATE OR REPLACE FUNCTION farm.kb_recognition_create(
    p_client_job_id uuid, p_species_key text, p_unit_id uuid, p_note text, p_model text, p_fallback_model text,
    p_images jsonb, p_request_hash text) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid; admin uuid; found_job record; new_job uuid; fallback text;
BEGIN
  IF current_setting('farm.platform_super_admin', true) = 'true' THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_PLATFORM_READONLY' USING ERRCODE = '42501';
  END IF;
  org := farm.company();
  who := farm.actor();
  IF org IS NULL OR who IS NULL OR NOT farm.kb_recognition_member() THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN' USING ERRCODE = '42501';
  END IF;
  -- 幂等：同一 (公司, 发起人, client_job_id) 同内容重放，内容不同冲突
  SELECT j.job_id, j.request_hash INTO found_job FROM farm.kb_recognition_jobs j
  WHERE j.organization_id = org AND j.created_by = who AND j.client_job_id = p_client_job_id;
  IF FOUND THEN
    IF found_job.request_hash = p_request_hash THEN
      RETURN jsonb_build_object('job_id', found_job.job_id, 'replayed', true);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT';
  END IF;
  IF p_species_key IS NULL
     OR p_species_key NOT IN ('fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood') THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_SPECIES_INVALID' USING ERRCODE = '22023';
  END IF;
  IF char_length(coalesce(p_note, '')) > 200 THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_NOTE_TOO_LONG' USING ERRCODE = '22023';
  END IF;
  IF p_unit_id IS NOT NULL AND (
       NOT EXISTS (SELECT 1 FROM farm.production_units u WHERE u.organization_id = org AND u.unit_id = p_unit_id)
       OR NOT farm.can_read_unit(p_unit_id)) THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_UNIT_NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  PERFORM farm._kb_recognition_check_images(p_images);
  admin := nullif(current_setting('farm.admin_id', true), '')::uuid;
  -- 模型名不进 request_hash：改配置后同号重发仍算同一条
  fallback := nullif(p_fallback_model, '');
  IF fallback = p_model THEN
    fallback := NULL;
  END IF;
  INSERT INTO farm.kb_recognition_jobs AS j (
    organization_id, created_by, origin, admin_user_id, client_job_id, request_hash, species_key, unit_id, note,
    primary_model, fallback_model, attempt_no, model)
  VALUES (org, who, CASE WHEN admin IS NULL THEN 'MINIAPP' ELSE 'ADMIN_WEB' END, admin, p_client_job_id,
          p_request_hash, p_species_key, p_unit_id, coalesce(p_note, ''), p_model, fallback, 1, p_model)
  ON CONFLICT (organization_id, created_by, client_job_id) DO NOTHING
  RETURNING j.job_id INTO new_job;
  IF new_job IS NULL THEN
    -- 并发的同号请求先写入了
    SELECT j.job_id, j.request_hash INTO found_job FROM farm.kb_recognition_jobs j
    WHERE j.organization_id = org AND j.created_by = who AND j.client_job_id = p_client_job_id;
    IF found_job.request_hash = p_request_hash THEN
      RETURN jsonb_build_object('job_id', found_job.job_id, 'replayed', true);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT';
  END IF;
  INSERT INTO farm.kb_recognition_images (organization_id, job_id, position, asset_id, sha256, content_type, width, height)
  SELECT org, new_job, e.ordinality::integer, a.asset_id, a.sha256, a.content_type,
         (e.value->>'width')::integer, (e.value->>'height')::integer
  FROM jsonb_array_elements(p_images) WITH ORDINALITY e
  JOIN farm.media_assets a ON a.organization_id = org AND a.asset_id = (e.value->>'asset_id')::uuid;
  RETURN jsonb_build_object('job_id', new_job, 'replayed', false);
END $$;

CREATE OR REPLACE FUNCTION farm.kb_recognition_retry(
    p_view text, p_source uuid, p_client_job_id uuid, p_model text, p_fallback_model text, p_request_hash text)
    RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid; admin uuid; src farm.kb_recognition_jobs; found_job record; new_job uuid; fallback text;
BEGIN
  IF current_setting('farm.platform_super_admin', true) = 'true' THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_PLATFORM_READONLY' USING ERRCODE = '42501';
  END IF;
  org := farm.company();
  who := farm.actor();
  IF p_view NOT IN ('MINE', 'COMPANY') OR NOT farm._kb_recognition_view_ok(p_view) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  SELECT * INTO src FROM farm.kb_recognition_jobs j WHERE j.organization_id = org AND j.job_id = p_source;
  IF NOT FOUND OR NOT farm._kb_recognition_row_ok(p_view, src.created_by, src.unit_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  SELECT j.job_id, j.request_hash INTO found_job FROM farm.kb_recognition_jobs j
  WHERE j.organization_id = org AND j.created_by = who AND j.client_job_id = p_client_job_id;
  IF FOUND THEN
    IF found_job.request_hash = p_request_hash THEN
      RETURN jsonb_build_object('job_id', found_job.job_id, 'replayed', true);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT';
  END IF;
  admin := nullif(current_setting('farm.admin_id', true), '')::uuid;
  -- 模型不复制：按当前配置重新冻结主/后备，从主模型重新开始
  fallback := nullif(p_fallback_model, '');
  IF fallback = p_model THEN
    fallback := NULL;
  END IF;
  INSERT INTO farm.kb_recognition_jobs AS j (
    organization_id, created_by, origin, admin_user_id, client_job_id, request_hash, species_key, unit_id, note,
    primary_model, fallback_model, attempt_no, model, retry_of)
  VALUES (org, who, CASE WHEN admin IS NULL THEN 'MINIAPP' ELSE 'ADMIN_WEB' END, admin, p_client_job_id,
          p_request_hash, src.species_key, src.unit_id, src.note, p_model, fallback, 1, p_model, src.job_id)
  ON CONFLICT (organization_id, created_by, client_job_id) DO NOTHING
  RETURNING j.job_id INTO new_job;
  IF new_job IS NULL THEN
    SELECT j.job_id, j.request_hash INTO found_job FROM farm.kb_recognition_jobs j
    WHERE j.organization_id = org AND j.created_by = who AND j.client_job_id = p_client_job_id;
    IF found_job.request_hash = p_request_hash THEN
      RETURN jsonb_build_object('job_id', found_job.job_id, 'replayed', true);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT';
  END IF;
  -- 照片行原样复制（不再核上传者、不再核塘可见）
  INSERT INTO farm.kb_recognition_images (organization_id, job_id, position, asset_id, sha256, content_type, width, height)
  SELECT org, new_job, i.position, i.asset_id, i.sha256, i.content_type, i.width, i.height
  FROM farm.kb_recognition_images i
  WHERE i.organization_id = org AND i.job_id = src.job_id;
  RETURN jsonb_build_object('job_id', new_job, 'replayed', false);
END $$;

CREATE OR REPLACE FUNCTION farm.kb_recognition_get(p_view text, p_job uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE j farm.kb_recognition_jobs;
BEGIN
  IF NOT farm._kb_recognition_view_ok(p_view) THEN
    RETURN NULL;
  END IF;
  SELECT * INTO j FROM farm.kb_recognition_jobs x WHERE x.organization_id = farm.company() AND x.job_id = p_job;
  IF NOT FOUND OR NOT farm._kb_recognition_row_ok(p_view, j.created_by, j.unit_id) THEN
    RETURN NULL;
  END IF;
  RETURN farm._kb_recognition_job_json(j);
END $$;

CREATE OR REPLACE FUNCTION farm.kb_recognition_list(
    p_view text, p_mine boolean, p_filters jsonb, p_after jsonb, p_limit integer) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; f jsonb; after_at timestamptz; after_job uuid; mine boolean;
BEGIN
  IF NOT farm._kb_recognition_view_ok(p_view) THEN
    RETURN '[]'::jsonb;
  END IF;
  org := farm.company();
  f := coalesce(p_filters, '{}'::jsonb);
  -- MINE 口径本来就只看自己的；PLATFORM / COMPANY 加 mine 过滤时同一规则
  mine := p_view = 'MINE' OR coalesce(p_mine, false);
  IF p_after IS NOT NULL THEN
    after_at := (p_after->>'created_at')::timestamptz;
    after_job := (p_after->>'job_id')::uuid;
  END IF;
  RETURN coalesce((
    SELECT jsonb_agg(farm._kb_recognition_job_json(s.jr) ORDER BY s.created_at DESC, s.job_id DESC)
    FROM (
      SELECT x AS jr, x.created_at, x.job_id FROM farm.kb_recognition_jobs x
      WHERE x.organization_id = org
        AND (NOT mine OR farm._kb_recognition_row_ok('MINE', x.created_by, x.unit_id))
        AND (f->>'species_key' IS NULL OR x.species_key = f->>'species_key')
        AND (f->>'state' IS NULL OR x.state = f->>'state')
        AND (f->>'unit_id' IS NULL OR x.unit_id = (f->>'unit_id')::uuid)
        AND (f->>'reviewed' IS NULL
             OR (f->>'reviewed' = 'yes') = EXISTS (
                  SELECT 1 FROM farm.kb_recognition_reviews r
                  WHERE r.organization_id = x.organization_id AND r.job_id = x.job_id))
        -- 按北京时间整日，含两端
        AND (f->>'from' IS NULL
             OR x.created_at >= ((f->>'from')::date)::timestamp AT TIME ZONE 'Asia/Shanghai')
        AND (f->>'to' IS NULL
             OR x.created_at < ((f->>'to')::date + 1)::timestamp AT TIME ZONE 'Asia/Shanghai')
        AND (after_at IS NULL OR (x.created_at, x.job_id) < (after_at, after_job))
      ORDER BY x.created_at DESC, x.job_id DESC
      LIMIT greatest(coalesce(p_limit, 0), 0)) s), '[]'::jsonb);
END $$;

CREATE OR REPLACE FUNCTION farm.kb_recognition_add_review(
    p_view text, p_job uuid, p_client_command_id uuid, p_verdict text, p_answer jsonb, p_request_hash text)
    RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid; j farm.kb_recognition_jobs; found_review record; new_review uuid;
BEGIN
  IF p_view IS NULL OR p_view NOT IN ('COMPANY', 'PLATFORM') THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN' USING ERRCODE = '42501';
  END IF;
  IF NOT farm._kb_recognition_view_ok(p_view) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  org := farm.company();
  who := farm.actor();
  SELECT * INTO j FROM farm.kb_recognition_jobs x WHERE x.organization_id = org AND x.job_id = p_job;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  SELECT r.review_id, r.request_hash INTO found_review FROM farm.kb_recognition_reviews r
  WHERE r.organization_id = org AND r.job_id = p_job AND r.reviewer_id = who AND r.client_command_id = p_client_command_id;
  IF FOUND THEN
    IF found_review.request_hash = p_request_hash THEN
      RETURN jsonb_build_object('review_id', found_review.review_id, 'replayed', true);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT';
  END IF;
  IF j.state <> 'SUCCEEDED' THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_NOT_REVIEWABLE';
  END IF;
  -- 答案内容由 Python 校验；库只核形状
  IF p_answer IS NULL OR jsonb_typeof(p_answer) <> 'object'
     OR coalesce(p_answer->>'type', '') NOT IN ('ENTRY', 'NOT_IN_LIBRARY', 'UNCLEAR')
     OR p_verdict IS NULL OR p_verdict NOT IN ('CORRECT', 'WRONG') THEN
    RAISE EXCEPTION 'HUAI_REASON:KB_RECOGNITION_ANSWER_INVALID' USING ERRCODE = '22023';
  END IF;
  INSERT INTO farm.kb_recognition_reviews AS r (
    organization_id, job_id, reviewer_id, reviewer_origin, admin_user_id, client_command_id, request_hash, verdict, answer)
  VALUES (org, p_job, who, CASE WHEN p_view = 'PLATFORM' THEN 'PLATFORM' ELSE 'COMPANY' END,
          CASE WHEN p_view = 'PLATFORM' THEN nullif(current_setting('farm.admin_id', true), '')::uuid END,
          p_client_command_id, p_request_hash, p_verdict, p_answer)
  ON CONFLICT (job_id, reviewer_id, client_command_id) DO NOTHING
  RETURNING r.review_id INTO new_review;
  IF new_review IS NULL THEN
    SELECT r.review_id, r.request_hash INTO found_review FROM farm.kb_recognition_reviews r
    WHERE r.organization_id = org AND r.job_id = p_job AND r.reviewer_id = who
      AND r.client_command_id = p_client_command_id;
    IF found_review.request_hash = p_request_hash THEN
      RETURN jsonb_build_object('review_id', found_review.review_id, 'replayed', true);
    END IF;
    RAISE EXCEPTION 'HUAI_REASON:COMMAND_PAYLOAD_CONFLICT';
  END IF;
  RETURN jsonb_build_object('review_id', new_review, 'replayed', false);
END $$;

CREATE OR REPLACE FUNCTION farm.kb_recognition_asset_visible(p_view text, p_asset uuid) RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF NOT farm._kb_recognition_view_ok(p_view) THEN
    RETURN false;
  END IF;
  RETURN EXISTS (
    SELECT 1 FROM farm.kb_recognition_images i
    JOIN farm.kb_recognition_jobs j ON j.organization_id = i.organization_id AND j.job_id = i.job_id
    WHERE i.organization_id = farm.company() AND i.asset_id = p_asset
      AND farm._kb_recognition_row_ok(p_view, j.created_by, j.unit_id));
END $$;

-- ===== 属主与授权 =====
DO $grants$
DECLARE fn text;
BEGIN
  FOREACH fn IN ARRAY ARRAY[
    'farm._kb_recognition_view_ok(text)',
    'farm._kb_recognition_row_ok(text,uuid,uuid)',
    'farm._kb_recognition_job_json(farm.kb_recognition_jobs)',
    'farm._kb_recognition_check_images(jsonb)',
    'farm.kb_recognition_member()',
    'farm.kb_recognition_create(uuid,text,uuid,text,text,text,jsonb,text)',
    'farm.kb_recognition_retry(text,uuid,uuid,text,text,text)',
    'farm.kb_recognition_get(text,uuid)',
    'farm.kb_recognition_list(text,boolean,jsonb,jsonb,integer)',
    'farm.kb_recognition_add_review(text,uuid,uuid,text,jsonb,text)',
    'farm.kb_recognition_asset_visible(text,uuid)'] LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM huahai_farm_runtime', fn);
  END LOOP;
  FOREACH fn IN ARRAY ARRAY[
    'farm.kb_recognition_member()',
    'farm.kb_recognition_create(uuid,text,uuid,text,text,text,jsonb,text)',
    'farm.kb_recognition_retry(text,uuid,uuid,text,text,text)',
    'farm.kb_recognition_get(text,uuid)',
    'farm.kb_recognition_list(text,boolean,jsonb,jsonb,integer)',
    'farm.kb_recognition_add_review(text,uuid,uuid,text,jsonb,text)',
    'farm.kb_recognition_asset_visible(text,uuid)'] LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO huahai_farm_runtime', fn);
  END LOOP;
END $grants$;

COMMIT;
