-- 回退 093_kb_recognition_koi：品种 CHECK 恢复成 090 的 6 个值，建任务 / 重新识别两个函数恢复成 090 原文。
-- 闸门：库里已有锦鲤（koi）识别记录时拒绝回退、不动任何数据——这些是训练数据，不能删，
--   也不能让 CHECK 与已有数据冲突。需要回退请先从备份恢复或与负责人确认处理办法。
-- 先停识别单元（kb-recognition）和新后端，再执行本文件。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $gate$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.kb_recognition_jobs WHERE species_key = 'koi') THEN
    RAISE EXCEPTION '093 回退被拒绝：库里已有锦鲤识别记录（训练数据，不能删）。需要回退请先从备份恢复或与负责人确认处理办法';
  END IF;
END $gate$;

ALTER TABLE farm.kb_recognition_jobs
  DROP CONSTRAINT IF EXISTS kb_recognition_jobs_species_key_check,
  ADD CONSTRAINT kb_recognition_jobs_species_key_check
    CHECK (species_key IN ('fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood'));

-- ===== 恢复 090 原文 =====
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

-- ===== 属主与授权 =====
DO $grants$
DECLARE fn text;
BEGIN
  FOREACH fn IN ARRAY ARRAY[
    'farm.kb_recognition_create(uuid,text,uuid,text,text,text,jsonb,text)',
    'farm.kb_recognition_retry(text,uuid,uuid,text,text,text)'] LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO huahai_farm_runtime', fn);
  END LOOP;
END $grants$;

COMMIT;
