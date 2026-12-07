-- 回退 094_ai_report_core：删 admin_rpc.company_ai_report_access_set / company_ai_report_access_list /
-- company_ai_report_access_json / insurer_grant_set_insured；删表 farm.ai_report_versions、farm.ai_report_jobs、
-- farm.ai_reports、farm.company_ai_report_access_events、farm.company_ai_report_access；删 farm.insurer_grants 的
-- 触发器 insurer_grants_default_insured、函数 farm.insurer_grants_default_insured()、约束 insurer_grants_insured_check
-- 与两栏 insured_from / insured_until；farm.media_assets.upload_purpose 的 CHECK 改回 090 的六个值
-- （含 KB_RECOGNITION；090–093 已在生产，回退本迁移不能动病虫害识别的照片）。
-- 注意：删表、删栏会丢掉已有的报告记录、公司开通状态与修改记录、各授权填好的保险期（审计日志 iot.audit_logs 保留）；
-- 再执行 094 后已有授权的保险期为空、所有公司回到没开通。
-- 拒绝执行的情形：
--   · 095 / 096（或更晚的迁移）还在：有 094 之外的函数引用报告表、开关表或保险期两栏 → 先回退它们；
--   · 还有 upload_purpose 为 AI_REPORT_INSURER / AI_REPORT_COMPANY 的文件 → 先处理这些文件（改回 CHECK 会失败）。
--     执行者若绕不过 farm.media_assets 的行级安全，这里的计数可能为 0，但随后重建 CHECK 时校验全表仍会失败、整体回滚。
-- 回退顺序：先回代码（后台保险期 / 开通开关接口、报告任务与下载），再执行本脚本。
-- 不涉及历史投影函数指纹契约。可重复执行（094 未执行时只把 CHECK 重写为 090 的同样六个值）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：095 及更晚的函数若还引用这些表或栏，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  IF to_regprocedure('farm.ai_report_claim()') IS NOT NULL THEN
    RAISE EXCEPTION '094 回退被拒绝：095 仍在（farm.ai_report_claim() 存在），先回退 095' USING ERRCODE = '55000';
  END IF;
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'admin_rpc' AND p.proname IN (
      'insurer_grant_set_insured', 'company_ai_report_access_list', 'company_ai_report_access_set',
      'company_ai_report_access_json'))
    AND NOT (n.nspname = 'farm' AND p.proname = 'insurer_grants_default_insured')
    AND (p.prosrc LIKE '%ai_report%' OR p.prosrc LIKE '%insured_from%' OR p.prosrc LIKE '%insured_until%'
         OR p.prosrc LIKE '%AI_REPORT_INSURER%' OR p.prosrc LIKE '%AI_REPORT_COMPANY%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '094 回退被拒绝：这些函数仍依赖 094 的表、栏或文件用途（%），先回退引入它们的迁移（095 / 096）',
      dependent USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM farm.media_assets a
             WHERE a.upload_purpose IN ('AI_REPORT_INSURER', 'AI_REPORT_COMPANY')) THEN
    RAISE EXCEPTION '094 回退被拒绝：还有 AI 报告用途（AI_REPORT_INSURER / AI_REPORT_COMPANY）的文件，先处理这些文件'
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS admin_rpc.company_ai_report_access_set(uuid, boolean, bigint, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.company_ai_report_access_list();
DROP FUNCTION IF EXISTS admin_rpc.company_ai_report_access_json(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_grant_set_insured(uuid, date, date, jsonb);

-- 删表会一并删掉其上的触发器、索引、约束、序列与授权
DROP TABLE IF EXISTS farm.ai_report_versions;
DROP TABLE IF EXISTS farm.ai_report_jobs;
DROP TABLE IF EXISTS farm.ai_reports;
DROP TABLE IF EXISTS farm.company_ai_report_access_events;
DROP TABLE IF EXISTS farm.company_ai_report_access;

DROP TRIGGER IF EXISTS insurer_grants_default_insured ON farm.insurer_grants;
DROP FUNCTION IF EXISTS farm.insurer_grants_default_insured();
ALTER TABLE farm.insurer_grants DROP CONSTRAINT IF EXISTS insurer_grants_insured_check;
-- 删栏一并收回 094 授给 huahai_admin_rpc_owner 的这两栏 UPDATE 权限
ALTER TABLE farm.insurer_grants DROP COLUMN IF EXISTS insured_until;
ALTER TABLE farm.insurer_grants DROP COLUMN IF EXISTS insured_from;

-- 恢复成 090 的值表（与 090_kb_recognition.sql 一致）：KB_RECOGNITION 保留
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
  CHECK (upload_purpose IS NULL OR upload_purpose IN (
    'POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION'));

COMMIT;
