-- 回退 090_kb_recognition：删掉识别相关函数（含 092 的认领/状态迁移/导出三个函数）和四张表，
-- 上传用途 CHECK 恢复为原 5 值。
-- 安全闸：四张表任一有行，或 farm.media_assets 有 KB_RECOGNITION 照片 → 拒绝回退
--   （识别记录与照片是训练数据，先导出备份、确认后人工清空再执行）。
-- 先停识别单元（kb-recognition），再执行本文件。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $guard$
DECLARE t text; has_rows boolean;
BEGIN
  FOREACH t IN ARRAY ARRAY['kb_recognition_jobs', 'kb_recognition_images', 'kb_recognition_reviews', 'model_usage_records'] LOOP
    IF to_regclass('farm.' || t) IS NOT NULL THEN
      EXECUTE format('SELECT EXISTS (SELECT 1 FROM farm.%I)', t) INTO has_rows;
      IF has_rows THEN
        RAISE EXCEPTION '拒绝回退 090：farm.% 有数据（识别记录与照片是训练数据，先导出备份、确认后人工清空再执行）', t;
      END IF;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM farm.media_assets WHERE upload_purpose = 'KB_RECOGNITION') THEN
    RAISE EXCEPTION '拒绝回退 090：farm.media_assets 有 KB_RECOGNITION 照片（识别记录与照片是训练数据，先导出备份、确认后人工清空再执行）';
  END IF;
END $guard$;

-- 092 的函数
DROP FUNCTION IF EXISTS farm.kb_recognition_claim(text[]);
DROP FUNCTION IF EXISTS farm.kb_recognition_transition(uuid, uuid, text, jsonb);
DROP FUNCTION IF EXISTS farm.kb_recognition_export_rows(uuid, timestamp with time zone, timestamp with time zone);
-- 本迁移的函数
DROP FUNCTION IF EXISTS farm.kb_recognition_asset_visible(text, uuid);
DROP FUNCTION IF EXISTS farm.kb_recognition_add_review(text, uuid, uuid, text, jsonb, text);
DROP FUNCTION IF EXISTS farm.kb_recognition_list(text, boolean, jsonb, jsonb, integer);
DROP FUNCTION IF EXISTS farm.kb_recognition_get(text, uuid);
DROP FUNCTION IF EXISTS farm.kb_recognition_retry(text, uuid, uuid, text, text, text);
DROP FUNCTION IF EXISTS farm.kb_recognition_create(uuid, text, uuid, text, text, text, jsonb, text);
DROP FUNCTION IF EXISTS farm.kb_recognition_member();
DROP FUNCTION IF EXISTS farm._kb_recognition_check_images(jsonb);
DO $helper$
BEGIN
  IF to_regclass('farm.kb_recognition_jobs') IS NOT NULL THEN
    DROP FUNCTION IF EXISTS farm._kb_recognition_job_json(farm.kb_recognition_jobs);
  END IF;
END $helper$;
DROP FUNCTION IF EXISTS farm._kb_recognition_row_ok(text, uuid, uuid);
DROP FUNCTION IF EXISTS farm._kb_recognition_view_ok(text);

DROP TABLE IF EXISTS farm.kb_recognition_reviews;
DROP TABLE IF EXISTS farm.kb_recognition_images;
DROP TABLE IF EXISTS farm.model_usage_records;
DROP TABLE IF EXISTS farm.kb_recognition_jobs;

ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check CHECK (
  upload_purpose IS NULL OR upload_purpose IN
    ('POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE'));

COMMIT;
