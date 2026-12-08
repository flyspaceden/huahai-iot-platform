-- 102：锦鲤月度养殖报告——月度报告表与文件用途
--   （计划 .superpowers/sdd/KOI_MONTHLY_REPORT_PLAN_20261208 Task 1 与“约定 A”；给锦鲤老板看，不给保险公司）。
--
--   新表（farm 模式，属主 huahai_owner；行级安全照 044：REVOKE PUBLIC，开启并强制行级安全，
--   策略 company_boundary = organization_id = farm.company()）：
--   farm.koi_monthly_reports         一家公司一个月一行：report_id uuid PK（gen_random_uuid()）；
--                                    UNIQUE(organization_id, month)；month 是当月 1 日（CHECK 日 = 1）；
--                                    state ∈ QUEUED 排队 / RUNNING 生成中 / READY 已出 PDF / EMPTY 本月无数据 / FAILED 失败，
--                                    默认 QUEUED；attempts 已失败次数 0–5；next_attempt_at 到点才能领（默认 clock_timestamp()）；
--                                    状态形状（一个 CHECK koi_monthly_reports_shape_check）：
--                                      RUNNING ⇔ lease_token 非空，RUNNING ⇔ lease_until 非空（离开 RUNNING 必须两个都清空）；
--                                      READY ⇒ asset_id、pdf_sha256、payload、closing_keeping、generated_at 非空；
--                                      EMPTY ⇒ closing_keeping、generated_at 非空且 asset_id 为空；
--                                    (organization_id, asset_id) → farm.media_assets(organization_id, asset_id)；
--                                    error 是给后台看的中文说明（不带异常原文）。
--                                    运行账号只授 SELECT、INSERT (organization_id, month) 和
--                                    UPDATE (state, attempts, next_attempt_at, lease_token, lease_until, closing_keeping,
--                                    asset_id, pdf_sha256, payload, error, generated_at)；没有 DELETE。
--
--   改约束：farm.media_assets.upload_purpose 的 CHECK 在 094 的八个值之上加 'KOI_MONTHLY_REPORT'
--   （本迁移写的是并集，必须排在 094 之后）。
--
-- 依赖 044（锦鲤档案）、094（上传用途八个值）；前置检查只看这两个。不依赖 095–101。
-- 不改现有表结构（只重写 upload_purpose 的 CHECK）和函数；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/102_koi_monthly_reports_down.sql（表里有报告、或还有月报文件时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：044 与 094 必须已执行
DO $$
BEGIN
  IF to_regclass('farm.koi_fish') IS NULL THEN
    RAISE EXCEPTION '102 被拒绝：044 尚未执行（farm.koi_fish 不存在），先执行 044' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.ai_reports') IS NULL THEN
    RAISE EXCEPTION '102 被拒绝：094 尚未执行（farm.ai_reports 不存在），先执行 094' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 文件用途：094 的八个值 + KOI_MONTHLY_REPORT ──────────────────────────────────
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
  CHECK (upload_purpose IS NULL OR upload_purpose IN (
    'POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION',
    'AI_REPORT_INSURER', 'AI_REPORT_COMPANY', 'KOI_MONTHLY_REPORT'));

-- ── 月度报告 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_monthly_reports (
    report_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    month date NOT NULL,
    state text NOT NULL DEFAULT 'QUEUED',
    attempts int NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_token uuid,
    lease_until timestamptz,
    closing_keeping int,
    asset_id uuid,
    pdf_sha256 text,
    payload jsonb,
    error text,
    generated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT koi_monthly_reports_pkey PRIMARY KEY (report_id),
    CONSTRAINT koi_monthly_reports_month_key UNIQUE (organization_id, month),
    CONSTRAINT koi_monthly_reports_asset_fkey FOREIGN KEY (organization_id, asset_id)
      REFERENCES farm.media_assets(organization_id, asset_id),
    CONSTRAINT koi_monthly_reports_month_check CHECK (extract(day FROM month) = 1),
    CONSTRAINT koi_monthly_reports_state_check
      CHECK (state IN ('QUEUED', 'RUNNING', 'READY', 'EMPTY', 'FAILED')),
    CONSTRAINT koi_monthly_reports_attempts_check CHECK (attempts BETWEEN 0 AND 5),
    CONSTRAINT koi_monthly_reports_shape_check CHECK (
      (state = 'RUNNING') = (lease_token IS NOT NULL)
      AND (state = 'RUNNING') = (lease_until IS NOT NULL)
      AND (state <> 'READY' OR (asset_id IS NOT NULL AND pdf_sha256 IS NOT NULL AND payload IS NOT NULL
                                AND closing_keeping IS NOT NULL AND generated_at IS NOT NULL))
      AND (state <> 'EMPTY' OR (closing_keeping IS NOT NULL AND generated_at IS NOT NULL AND asset_id IS NULL))
    )
);

ALTER TABLE farm.koi_monthly_reports OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.koi_monthly_reports FROM PUBLIC;
ALTER TABLE farm.koi_monthly_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.koi_monthly_reports FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.koi_monthly_reports;
CREATE POLICY company_boundary ON farm.koi_monthly_reports
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
-- 运行账号：排队只插两列，生成过程只改状态相关列；没有 DELETE
GRANT SELECT ON TABLE farm.koi_monthly_reports TO huahai_farm_runtime;
GRANT INSERT (organization_id, month) ON TABLE farm.koi_monthly_reports TO huahai_farm_runtime;
GRANT UPDATE (state, attempts, next_attempt_at, lease_token, lease_until, closing_keeping,
              asset_id, pdf_sha256, payload, error, generated_at)
  ON TABLE farm.koi_monthly_reports TO huahai_farm_runtime;

COMMIT;
