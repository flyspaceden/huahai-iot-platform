-- 094：承保基地 AI 分析报告第 1 期——授权的保险期、报告三张表、按公司开通开关
--   （计划 docs/plans/INSURER_AI_REPORT_PHASE1_PLAN_20261205.md Task 7 与“数据约定 A”，
--   设计 docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md §4、§13.2）。
--
--   改表：
--   farm.insurer_grants 加 insured_from date / insured_until date（保险期，北京日期，两头都含）；
--     约束 insurer_grants_insured_check：两栏同空或同有，且 insured_until >= insured_from。
--     BEFORE INSERT 触发器 insurer_grants_default_insured（函数 farm.insurer_grants_default_insured()）：
--     两栏都为空时填成授权有效期的北京日期（开始 = valid_from 的北京日期，结束 = valid_until 的北京日期 − 1，
--     valid_until 是结束日次日 00:00+08、不含）。已有的授权保持为空，由平台在后台补填。
--   farm.media_assets.upload_purpose 的 CHECK 在 090 的六个值（含 KB_RECOGNITION）之上加 'AI_REPORT_INSURER'、
--     'AI_REPORT_COMPANY'（090 与本迁移改同一个 CHECK，本迁移写的是两者的并集，所以必须排在 090–093 之后）。
--
--   新表（farm 模式，属主 huahai_owner，不开行级安全，REVOKE PUBLIC 与 huahai_farm_runtime；运行账号一律经
--   095 / 096 的函数读写）：
--   farm.ai_reports                       一份报告 = 一条授权 × 一个基地 × 一个保险期 × 一期（月 / 季 / 年）；
--                                         UNIQUE(grant_id, station_id, insured_from, period_kind, period_index)；
--                                         insurer_no（AIR-…）/ company_no（AIC-…）各自唯一，编号由 095 生成
--   farm.ai_report_jobs                   生成任务（租约、重试、模型调用记录）；部分唯一索引 ai_report_one_open：
--                                         同一份报告最多一条 PENDING / RUNNING
--   farm.ai_report_versions               报告版本（快照 + 两个 PDF 文件编号），PK(report_id, version)、
--                                         UNIQUE(report_id, content_sha256)；只增不改（farm.reject_history_mutation）
--   farm.company_ai_report_access         按公司的开通开关（没有记录 = 没开通），version 从 1 起
--   farm.company_ai_report_access_events  开关修改记录（从 / 到、版本、原因 1–200 字、操作人），只追加
--
--   平台管理函数（属主 huahai_admin_rpc_owner，只授 huahai_admin_login；开头 admin_rpc.role_settings_actor()，
--   非平台超管 ROLE_FORBIDDEN；幂等和审计照 070 的 admin_rpc.insurer_*：command_value 的 command_id → 幂等键
--   sha256('<route_key>:'||command_id)，否则 idempotency_key_hash；同一操作编号重放返回第一次结果）：
--   admin_rpc.insurer_grant_set_insured(p_grant_id, p_from, p_until, command_value)
--        → {grant_id, insured_from, insured_until}；参数缺或结束早于开始 VALIDATION_FAILED；授权不存在
--        RESOURCE_NOT_FOUND；已收回 CONFLICT；不改授权的 version（不和授权编辑抢版本）；
--        审计 route_key insurer.grant.insured，object_type insurer_grant
--   admin_rpc.company_ai_report_access_list()
--        → {items:[{organization_id, enabled, version, updated_at}]}（没有记录的公司不在里面 = 没开通）
--   admin_rpc.company_ai_report_access_set(p_organization_id, p_enabled, p_expected_version, p_reason, command_value)
--        → {organization_id, enabled, version, updated_at}；首次设置 p_expected_version 传 0；版本不符
--        VERSION_CONFLICT；值没变 SETTING_UNCHANGED；公司不存在 RESOURCE_NOT_FOUND；原因去首尾空格后 1–200 字，
--        否则 VALIDATION_FAILED；写修改记录与审计 company.ai_report_access.update（object_type company_ai_report_access）
--   内部：admin_rpc.company_ai_report_access_json(p_organization_id)（返回形状，不授任何角色）
--
--   补充授权（只给 huahai_admin_rpc_owner，均为它原先没有的最小权限）：
--     farm.insurer_grants 的 UPDATE (insured_from, insured_until)；两张开关表的 SELECT 与所需列的 INSERT / UPDATE、
--     修改记录序列 USAGE。报告三张表的权限由 095 / 096 的函数各自授给属主。
-- 新函数一律 SECURITY DEFINER（触发器函数除外）+ search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；不授 BYPASSRLS。
-- 依赖 070（保险表、admin_rpc.insurer_command_key / insurer_write_audit）、016（role_settings_actor）、
-- 077、090（顺序前置：090 的上传用途 KB_RECOGNITION 要保留在 CHECK 里）、farm.reject_history_mutation()（007）。不改任何已有函数、不在历史投影函数指纹契约内。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/094_ai_report_core_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：077 和 090 必须已执行
DO $$
BEGIN
  IF to_regclass('iam.insurer_display_accounts') IS NULL
     OR to_regprocedure('farm.insurer_display_view()') IS NULL THEN
    RAISE EXCEPTION '094 被拒绝：077 尚未执行，先执行 077' USING ERRCODE = '55000';
  END IF;
  -- 090 与本迁移改同一个上传用途 CHECK；090 没执行就先执行本迁移，之后 090 会把 AI 报告的两个用途删掉
  IF to_regclass('farm.kb_recognition_jobs') IS NULL THEN
    RAISE EXCEPTION '094 被拒绝：090 尚未执行（farm.kb_recognition_jobs 不存在），先执行 090–093' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 授权的保险期 ─────────────────────────────────────────────────────────────────
ALTER TABLE farm.insurer_grants ADD COLUMN IF NOT EXISTS insured_from date;
ALTER TABLE farm.insurer_grants ADD COLUMN IF NOT EXISTS insured_until date;
ALTER TABLE farm.insurer_grants DROP CONSTRAINT IF EXISTS insurer_grants_insured_check;
ALTER TABLE farm.insurer_grants ADD CONSTRAINT insurer_grants_insured_check CHECK (
  (insured_from IS NULL AND insured_until IS NULL)
  OR (insured_from IS NOT NULL AND insured_until IS NOT NULL AND insured_until >= insured_from));

CREATE OR REPLACE FUNCTION farm.insurer_grants_default_insured() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NEW.insured_from IS NULL AND NEW.insured_until IS NULL THEN
    NEW.insured_from := (NEW.valid_from AT TIME ZONE 'Asia/Shanghai')::date;
    NEW.insured_until := (NEW.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1;
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.insurer_grants_default_insured() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_grants_default_insured() FROM PUBLIC;
DROP TRIGGER IF EXISTS insurer_grants_default_insured ON farm.insurer_grants;
CREATE TRIGGER insurer_grants_default_insured
    BEFORE INSERT ON farm.insurer_grants
    FOR EACH ROW EXECUTE FUNCTION farm.insurer_grants_default_insured();

-- ── 文件用途：AI 报告的保险公司版、公司版 ─────────────────────────────────────────────
-- 090 的六个值（含 KB_RECOGNITION）原样保留，再加 AI 报告的两个值
ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
  CHECK (upload_purpose IS NULL OR upload_purpose IN (
    'POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT', 'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION',
    'AI_REPORT_INSURER', 'AI_REPORT_COMPANY'));

-- ── 报告三张表 ───────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.ai_reports (
    report_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    grant_id uuid NOT NULL REFERENCES farm.insurer_grants(grant_id),
    insurer_id uuid NOT NULL REFERENCES farm.insurers(insurer_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    station_id uuid NOT NULL REFERENCES iot.stations(station_id),
    insured_from date NOT NULL,
    period_kind text NOT NULL CONSTRAINT ai_reports_period_kind_check CHECK (period_kind IN ('MONTH', 'QUARTER', 'YEAR')),
    period_index int NOT NULL CONSTRAINT ai_reports_period_index_check CHECK (period_index BETWEEN 1 AND 99),
    period_start date NOT NULL,
    period_end date NOT NULL,
    insurer_no text NOT NULL CONSTRAINT ai_reports_insurer_no_key UNIQUE
      CONSTRAINT ai_reports_insurer_no_check CHECK (insurer_no ~ '^AIR-[MQY][0-9]{2}-[0-9]{8}-[0-9A-F]{6}$'),
    company_no text NOT NULL CONSTRAINT ai_reports_company_no_key UNIQUE
      CONSTRAINT ai_reports_company_no_check CHECK (company_no ~ '^AIC-[MQY][0-9]{2}-[0-9]{8}-[0-9A-F]{6}$'),
    latest_version int CONSTRAINT ai_reports_latest_version_check CHECK (latest_version > 0),
    state text NOT NULL DEFAULT 'PENDING'
      CONSTRAINT ai_reports_state_check CHECK (state IN ('PENDING', 'READY', 'EMPTY', 'FAILED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ai_reports_period_check CHECK (period_end >= period_start AND period_start >= insured_from),
    CONSTRAINT ai_reports_period_key UNIQUE (grant_id, station_id, insured_from, period_kind, period_index)
);
CREATE INDEX IF NOT EXISTS ai_reports_organization_idx ON farm.ai_reports (organization_id, station_id, period_start);
CREATE INDEX IF NOT EXISTS ai_reports_insurer_idx ON farm.ai_reports (insurer_id, period_start);

CREATE TABLE IF NOT EXISTS farm.ai_report_jobs (
    job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id uuid NOT NULL REFERENCES farm.ai_reports(report_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    status text NOT NULL DEFAULT 'PENDING'
      CONSTRAINT ai_report_jobs_status_check CHECK (status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED')),
    reason text NOT NULL
      CONSTRAINT ai_report_jobs_reason_check CHECK (reason IN ('SCHEDULED', 'ADMIN_REGENERATE')),
    requested_by_admin uuid,
    data_cutoff_at timestamptz,
    lease_token uuid,
    lease_until timestamptz,
    attempts int NOT NULL DEFAULT 0 CONSTRAINT ai_report_jobs_attempts_check CHECK (attempts >= 0),
    llm_attempted_at timestamptz,
    llm_input_sha256 text CONSTRAINT ai_report_jobs_llm_input_sha256_check CHECK (llm_input_sha256 ~ '^[0-9a-f]{64}$'),
    llm_result jsonb,
    result_version int,
    error text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ai_report_one_open ON farm.ai_report_jobs (report_id)
  WHERE status IN ('PENDING', 'RUNNING');
CREATE INDEX IF NOT EXISTS ai_report_jobs_organization_idx ON farm.ai_report_jobs (organization_id, status, created_at);

CREATE TABLE IF NOT EXISTS farm.ai_report_versions (
    report_id uuid NOT NULL REFERENCES farm.ai_reports(report_id),
    version int NOT NULL CONSTRAINT ai_report_versions_version_check CHECK (version > 0),
    content_sha256 text NOT NULL
      CONSTRAINT ai_report_versions_content_sha256_check CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    payload jsonb NOT NULL,
    unit_ids uuid[] NOT NULL,
    insurer_asset_id uuid NOT NULL,
    company_asset_id uuid,
    insurer_pdf_sha256 text NOT NULL
      CONSTRAINT ai_report_versions_insurer_pdf_sha256_check CHECK (insurer_pdf_sha256 ~ '^[0-9a-f]{64}$'),
    company_pdf_sha256 text
      CONSTRAINT ai_report_versions_company_pdf_sha256_check CHECK (company_pdf_sha256 ~ '^[0-9a-f]{64}$'),
    llm_calls int NOT NULL DEFAULT 0 CONSTRAINT ai_report_versions_llm_calls_check CHECK (llm_calls >= 0),
    llm_input_tokens int NOT NULL DEFAULT 0
      CONSTRAINT ai_report_versions_llm_input_tokens_check CHECK (llm_input_tokens >= 0),
    llm_output_tokens int NOT NULL DEFAULT 0
      CONSTRAINT ai_report_versions_llm_output_tokens_check CHECK (llm_output_tokens >= 0),
    data_cutoff_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (report_id, version),
    CONSTRAINT ai_report_versions_content_key UNIQUE (report_id, content_sha256),
    CONSTRAINT ai_report_versions_company_pair_check CHECK ((company_asset_id IS NULL) = (company_pdf_sha256 IS NULL))
);
-- 版本只增不改
DROP TRIGGER IF EXISTS immutable_history ON farm.ai_report_versions;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.ai_report_versions
  FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

-- ── 按公司开通 ───────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.company_ai_report_access (
    organization_id uuid PRIMARY KEY REFERENCES iot.organizations(organization_id),
    enabled boolean NOT NULL DEFAULT false,
    version bigint NOT NULL DEFAULT 1 CONSTRAINT company_ai_report_access_version_check CHECK (version > 0),
    updated_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS farm.company_ai_report_access_events (
    event_id bigserial PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    enabled_from boolean NOT NULL,
    enabled_to boolean NOT NULL,
    version bigint NOT NULL,
    reason text NOT NULL
      CONSTRAINT company_ai_report_access_events_reason_check CHECK (char_length(reason) BETWEEN 1 AND 200),
    actor uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS company_ai_report_access_events_org_idx
  ON farm.company_ai_report_access_events (organization_id, event_id DESC);
-- 修改记录只追加
DROP TRIGGER IF EXISTS immutable_history ON farm.company_ai_report_access_events;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.company_ai_report_access_events
  FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

-- ── 属主与授权 ───────────────────────────────────────────────────────────────────
ALTER TABLE farm.ai_reports OWNER TO huahai_owner;
ALTER TABLE farm.ai_report_jobs OWNER TO huahai_owner;
ALTER TABLE farm.ai_report_versions OWNER TO huahai_owner;
ALTER TABLE farm.company_ai_report_access OWNER TO huahai_owner;
ALTER TABLE farm.company_ai_report_access_events OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.ai_reports, farm.ai_report_jobs, farm.ai_report_versions, farm.company_ai_report_access,
  farm.company_ai_report_access_events FROM PUBLIC;
REVOKE ALL ON SEQUENCE farm.company_ai_report_access_events_event_id_seq FROM PUBLIC;
-- 运行账号不能直接读写这五张表
REVOKE ALL ON TABLE farm.ai_reports, farm.ai_report_jobs, farm.ai_report_versions, farm.company_ai_report_access,
  farm.company_ai_report_access_events FROM huahai_farm_runtime;
REVOKE ALL ON SEQUENCE farm.company_ai_report_access_events_event_id_seq FROM huahai_farm_runtime;

-- 补充授权（只给后台函数属主）
GRANT UPDATE (insured_from, insured_until) ON TABLE farm.insurer_grants TO huahai_admin_rpc_owner;
GRANT SELECT ON TABLE farm.company_ai_report_access, farm.company_ai_report_access_events TO huahai_admin_rpc_owner;
GRANT INSERT (organization_id, enabled, version, updated_by, updated_at),
      UPDATE (enabled, version, updated_by, updated_at) ON TABLE farm.company_ai_report_access TO huahai_admin_rpc_owner;
GRANT INSERT (organization_id, enabled_from, enabled_to, version, reason, actor)
  ON TABLE farm.company_ai_report_access_events TO huahai_admin_rpc_owner;
GRANT USAGE ON SEQUENCE farm.company_ai_report_access_events_event_id_seq TO huahai_admin_rpc_owner;

-- ── 平台管理：保险期 ───────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_set_insured(
    p_grant_id uuid, p_from date, p_until date, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.insurer_grants%ROWTYPE;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_grant_id IS NULL OR p_from IS NULL OR p_until IS NULL OR p_until < p_from THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.grant.insured', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.grant.insured', key_hash,
    encode(public.digest(jsonb_build_object('grant_id', p_grant_id, 'insured_from', p_from,
      'insured_until', p_until)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.insurer_grants g WHERE g.grant_id = p_grant_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.status = 'REVOKED' THEN RAISE EXCEPTION 'HUAI_REASON:CONFLICT'; END IF;
  before_value := jsonb_build_object('grant_id', item.grant_id,
    'insured_from', to_char(item.insured_from, 'YYYY-MM-DD'), 'insured_until', to_char(item.insured_until, 'YYYY-MM-DD'));
  -- 不改 version：保险期与授权内容分开维护，不让后台正在编辑授权的人因此版本冲突
  UPDATE farm.insurer_grants g SET insured_from = p_from, insured_until = p_until
  WHERE g.grant_id = p_grant_id;
  result := jsonb_build_object('grant_id', p_grant_id,
    'insured_from', to_char(p_from, 'YYYY-MM-DD'), 'insured_until', to_char(p_until, 'YYYY-MM-DD'));
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.grant.insured', key_hash, command_value, 'insurer_grant',
    p_grant_id, item.organization_id, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.grant.insured', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_grant_set_insured(uuid, date, date, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_grant_set_insured(uuid, date, date, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_grant_set_insured(uuid, date, date, jsonb) TO huahai_admin_login;

-- ── 平台管理：按公司开通 ───────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.company_ai_report_access_json(p_organization_id uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object('organization_id', a.organization_id, 'enabled', a.enabled, 'version', a.version,
                            'updated_at', a.updated_at)
  FROM farm.company_ai_report_access a WHERE a.organization_id = p_organization_id
$$;
ALTER FUNCTION admin_rpc.company_ai_report_access_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.company_ai_report_access_json(uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.company_ai_report_access_list() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.company_ai_report_access_json(a.organization_id) ORDER BY a.organization_id)
    FROM farm.company_ai_report_access a), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.company_ai_report_access_list() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.company_ai_report_access_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.company_ai_report_access_list() TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.company_ai_report_access_set(
    p_organization_id uuid, p_enabled boolean, p_expected_version bigint, p_reason text, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_reason text := btrim(coalesce(p_reason, ''));
  key_hash character(64);
  cached jsonb;
  item farm.company_ai_report_access%ROWTYPE;
  before_value jsonb;
  new_version bigint;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_organization_id IS NULL OR p_enabled IS NULL OR p_expected_version IS NULL OR p_expected_version < 0
     OR char_length(v_reason) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('company.ai_report_access.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'company.ai_report_access.update', key_hash,
    encode(public.digest(jsonb_build_object('organization_id', p_organization_id, 'enabled', p_enabled,
      'expected_version', p_expected_version, 'reason', v_reason)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  IF NOT EXISTS (SELECT 1 FROM iot.organizations o WHERE o.organization_id = p_organization_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT * INTO item FROM farm.company_ai_report_access a WHERE a.organization_id = p_organization_id FOR UPDATE;
  IF NOT FOUND THEN
    -- 没有记录 = 没开通、版本 0
    IF p_expected_version <> 0 THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF NOT p_enabled THEN RAISE EXCEPTION 'HUAI_REASON:SETTING_UNCHANGED'; END IF;
    INSERT INTO farm.company_ai_report_access(organization_id, enabled, version, updated_by, updated_at)
    VALUES (p_organization_id, p_enabled, 1, actor, now())
    ON CONFLICT (organization_id) DO NOTHING
    RETURNING version INTO new_version;
    -- 并发下别人先建了这一行
    IF new_version IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    INSERT INTO farm.company_ai_report_access_events(organization_id, enabled_from, enabled_to, version, reason, actor)
    VALUES (p_organization_id, false, p_enabled, new_version, v_reason, actor);
  ELSE
    IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF item.enabled = p_enabled THEN RAISE EXCEPTION 'HUAI_REASON:SETTING_UNCHANGED'; END IF;
    before_value := admin_rpc.company_ai_report_access_json(p_organization_id);
    UPDATE farm.company_ai_report_access a
    SET enabled = p_enabled, version = a.version + 1, updated_by = actor, updated_at = now()
    WHERE a.organization_id = p_organization_id
    RETURNING a.version INTO new_version;
    INSERT INTO farm.company_ai_report_access_events(organization_id, enabled_from, enabled_to, version, reason, actor)
    VALUES (p_organization_id, item.enabled, p_enabled, new_version, v_reason, actor);
  END IF;
  result := admin_rpc.company_ai_report_access_json(p_organization_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'company.ai_report_access.update', key_hash, command_value,
    'company_ai_report_access', p_organization_id, p_organization_id, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'company.ai_report_access.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.company_ai_report_access_set(uuid, boolean, bigint, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.company_ai_report_access_set(uuid, boolean, bigint, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.company_ai_report_access_set(uuid, boolean, bigint, text, jsonb)
  TO huahai_admin_login;

COMMIT;
