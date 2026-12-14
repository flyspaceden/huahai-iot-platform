-- 回退 102_koi_monthly_reports：删除月度报告表 farm.koi_monthly_reports（连同其上的策略、约束、授权），
-- farm.media_assets.upload_purpose 的 CHECK 改回 094 的八个值。
-- 拒绝执行的情形：
--   · 执行角色不能绕过行级安全（既不是超级用户、也没有 BYPASSRLS）：两张表都强制行级安全，看不全会把有数据读成 0 条；
--   · 表里还有报告记录：回退会把它们一并删掉；确认不要时先导出备份、清空表，再重新执行本脚本；
--   · 还有 upload_purpose 为 KOI_MONTHLY_REPORT 的文件：改回 CHECK 会失败，先处理这些文件。
-- 回退顺序：先回代码（例行任务不再排队 / 生成月报，列表接口和下载不再读月报），再执行本脚本。
-- 不涉及历史投影函数指纹契约。可重复执行（102 未执行时只把 CHECK 重写为 094 的同样八个值）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（检查写法同 101 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '102 回退被拒绝：当前角色 % 不能绕过行级安全，守卫看不全数据；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：还有报告记录或月报文件时拒绝（102 未执行时表不存在，用 to_regclass 判断后再读）
DO $$
DECLARE
  reports bigint := 0;
BEGIN
  IF to_regclass('farm.koi_monthly_reports') IS NOT NULL THEN
    SELECT count(*) INTO reports FROM farm.koi_monthly_reports;
  END IF;
  IF reports > 0 THEN
    RAISE EXCEPTION '102 回退被拒绝：还有锦鲤月度报告 % 条；回退会把它们一并删掉。确认不要时先导出备份、清空表，然后重新回退',
      reports USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM farm.media_assets a WHERE a.upload_purpose = 'KOI_MONTHLY_REPORT') THEN
    RAISE EXCEPTION '102 回退被拒绝：还有锦鲤月度报告用途（KOI_MONTHLY_REPORT）的文件，先处理这些文件'
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP TABLE IF EXISTS farm.koi_monthly_reports;

-- 恢复成 094 的值表（与 094_ai_report_core.sql 一致）
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
  CHECK (upload_purpose IS NULL OR upload_purpose IN (
    'POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION',
    'AI_REPORT_INSURER', 'AI_REPORT_COMPANY'));

COMMIT;
