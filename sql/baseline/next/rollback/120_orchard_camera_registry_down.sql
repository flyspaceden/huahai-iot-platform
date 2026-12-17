-- 回退 120_orchard_camera_registry：删除相机、视角、样本树、拍照计划四张表（连同其上的策略、索引、触发器）、
-- 四个触发器函数和 farm.camera_station_gateways(uuid)，farm.media_assets.upload_purpose 的 CHECK 改回 102 的九个值。
-- 拒绝执行的情形：
--   · 执行角色不能绕过行级安全（既不是超级用户、也没有 BYPASSRLS）：这些表强制行级安全，看不全会把有数据读成 0 条；
--   · 四张表里还有数据：回退会把它们一并删掉，不设跳过开关；确认不要时先导出备份，再用一条语句清空，然后重新执行本脚本：
--       TRUNCATE farm.cameras, farm.camera_views, farm.sample_trees, farm.camera_schedules;
--     （camera_views 只追加，DELETE 会被触发器拦住；四张表互相引用，要写在同一条 TRUNCATE 里；121 要先回退掉）
--   · 还有 upload_purpose 为 CAMERA_PHOTO / CAMERA_THUMB / SAMPLE_TREE_PHOTO 的文件：先处理这些文件。
-- 回退顺序：先回代码，再依次回退 122、121，最后执行本脚本（121 的表引用本迁移的表，没回退时删表会失败并整体回滚）。
-- 不涉及历史投影函数指纹契约。可重复执行（120 未执行时只把 CHECK 重写为 102 的同样九个值）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（检查写法同 102 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '120 回退被拒绝：当前角色 % 不能绕过行级安全，守卫看不全数据；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：四张表或三种新用途的文件还有数据时拒绝（120 未执行时表不存在，用 to_regclass 判断后再读）
DO $$
DECLARE
  t text;
  n bigint;
BEGIN
  FOREACH t IN ARRAY ARRAY['cameras', 'sample_trees', 'camera_views', 'camera_schedules'] LOOP
    IF to_regclass('farm.' || t) IS NOT NULL THEN
      EXECUTE format('SELECT count(*) FROM farm.%I', t) INTO n;
      IF n > 0 THEN
        RAISE EXCEPTION '120 回退被拒绝：farm.% 还有 % 条数据；回退会把它们一并删掉。确认不要时先导出备份，再执行 TRUNCATE farm.cameras, farm.camera_views, farm.sample_trees, farm.camera_schedules; 然后重新回退', t, n
          USING ERRCODE = '55000';
      END IF;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM farm.media_assets a
             WHERE a.upload_purpose IN ('CAMERA_PHOTO', 'CAMERA_THUMB', 'SAMPLE_TREE_PHOTO')) THEN
    RAISE EXCEPTION '120 回退被拒绝：还有摄像头用途（CAMERA_PHOTO / CAMERA_THUMB / SAMPLE_TREE_PHOTO）的文件，先处理这些文件'
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.camera_station_gateways(uuid);
DROP TABLE IF EXISTS farm.camera_schedules;
DROP TABLE IF EXISTS farm.camera_views;
DROP TABLE IF EXISTS farm.sample_trees;
DROP TABLE IF EXISTS farm.cameras;
DROP FUNCTION IF EXISTS farm.camera_schedules_guard();
DROP FUNCTION IF EXISTS farm.camera_views_guard();
DROP FUNCTION IF EXISTS farm.sample_trees_guard();
DROP FUNCTION IF EXISTS farm.cameras_guard();

-- 恢复成 102 的值表（与 102_koi_monthly_reports.sql 一致）
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
  CHECK (upload_purpose IS NULL OR upload_purpose IN (
    'POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION',
    'AI_REPORT_INSURER', 'AI_REPORT_COMPANY', 'KOI_MONTHLY_REPORT'));

COMMIT;
