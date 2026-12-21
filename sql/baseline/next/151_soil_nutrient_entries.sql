-- 151：直接填写土壤化验值（计划 docs/plans/MANUAL_SOIL_NUTRIENTS_PLAN_20261221.md 任务 1，设计稿 5.1）。
--
--   新表（farm 模式，属主 huahai_owner；REVOKE PUBLIC，开启并强制行级安全，
--   策略 company_boundary = organization_id = farm.company()，写法照 097 / 101）：
--   farm.soil_nutrient_entries        一行是一块地的一次化验（没有化验单原件、直接填的数）：entry_id uuid PK；
--                                     外键 (organization_id, unit_id) → farm.production_units；sampled_on 采样日期，
--                                     不早于 2000-01-01（“不晚于北京今天”由程序判断）；n_value / p_value / k_value
--                                     碱解氮、有效磷、速效钾（mg/kg），大于 0、不超过 10000，三项至少一项；
--                                     institution 检测机构，可空，1–80 字；status ACTIVE 在用 / INACTIVE 停用；version 从 1 起。
--                                     触发器 soil_nutrient_entries_require_field：单元不是 FIELD 时拒绝写入
--                                     （HUAI_REASON:SOIL_ENTRY_UNIT_NOT_FIELD）。
--                                     授 huahai_farm_runtime：SELECT、INSERT 和可改列的 UPDATE（不含公司、地块、填写人和填写时间）。
--   farm.soil_nutrient_entry_events   修改记录，只追加（触发器 immutable_history = farm.reject_history_mutation）：
--                                     PK (entry_id, version)；before_value 只有第 1 版为空；after_value、actor、occurred_at。
--                                     授 huahai_farm_runtime：SELECT、INSERT。
--   两张表都不给运行账号 DELETE。
--
-- 依赖 097（地块单元类型）与 150（顺序前置，查 farm.device_box_records 里的 wifi_ssid_hex）。不改现有表和函数；
-- 不在历史投影函数指纹契约内，执行前后 farm._history_contract_ok() / _hash() 不变。可重复执行。
-- 回退：sql/baseline/next/rollback/151_soil_nutrient_entries_down.sql（表里有数据时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m151_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 前置检查
DO $$
BEGIN
  IF to_regclass('farm.field_profiles') IS NULL THEN
    RAISE EXCEPTION '151 被拒绝：097 尚未执行（farm.field_profiles 不存在）' USING ERRCODE = '55000';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p
                 WHERE p.oid = to_regprocedure('farm.device_box_records(uuid)')
                   AND p.prosrc LIKE '%wifi_ssid_hex%') THEN
    RAISE EXCEPTION '151 被拒绝：150 尚未执行，先执行 150' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 直接填写的化验值 ───────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.soil_nutrient_entries (
    entry_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    sampled_on date NOT NULL,
    n_value numeric(8,2),
    p_value numeric(8,2),
    k_value numeric(8,2),
    institution text,
    status text NOT NULL DEFAULT 'ACTIVE',
    version bigint NOT NULL DEFAULT 1,
    created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT soil_nutrient_entries_pkey PRIMARY KEY (entry_id),
    CONSTRAINT soil_nutrient_entries_company_key UNIQUE (organization_id, entry_id),
    CONSTRAINT soil_nutrient_entries_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT soil_nutrient_entries_sampled_on_check CHECK (sampled_on >= DATE '2000-01-01'),
    CONSTRAINT soil_nutrient_entries_any_value_check CHECK (num_nonnulls(n_value, p_value, k_value) >= 1),
    CONSTRAINT soil_nutrient_entries_n_check CHECK (n_value IS NULL OR (n_value > 0 AND n_value <= 10000)),
    CONSTRAINT soil_nutrient_entries_p_check CHECK (p_value IS NULL OR (p_value > 0 AND p_value <= 10000)),
    CONSTRAINT soil_nutrient_entries_k_check CHECK (k_value IS NULL OR (k_value > 0 AND k_value <= 10000)),
    CONSTRAINT soil_nutrient_entries_institution_check
      CHECK (institution IS NULL OR (char_length(institution) <= 80 AND btrim(institution) <> '')),
    CONSTRAINT soil_nutrient_entries_status_check CHECK (status IN ('ACTIVE', 'INACTIVE')),
    CONSTRAINT soil_nutrient_entries_version_check CHECK (version >= 1)
);
CREATE INDEX IF NOT EXISTS soil_nutrient_entries_unit_date_idx
    ON farm.soil_nutrient_entries (organization_id, unit_id, sampled_on DESC, created_at DESC);

-- 单元不是地块时拒绝写入（调用人身份执行，读不到单元同样拒绝；写法同 097 farm.field_profiles_require_field）
CREATE OR REPLACE FUNCTION farm.soil_nutrient_entries_require_field() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM farm.production_units u
    WHERE u.organization_id = NEW.organization_id AND u.unit_id = NEW.unit_id AND u.unit_type = 'FIELD'
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:SOIL_ENTRY_UNIT_NOT_FIELD' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.soil_nutrient_entries_require_field() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.soil_nutrient_entries_require_field() FROM PUBLIC;
DROP TRIGGER IF EXISTS soil_nutrient_entries_require_field ON farm.soil_nutrient_entries;
CREATE TRIGGER soil_nutrient_entries_require_field
    BEFORE INSERT OR UPDATE OF organization_id, unit_id ON farm.soil_nutrient_entries
    FOR EACH ROW EXECUTE FUNCTION farm.soil_nutrient_entries_require_field();

ALTER TABLE farm.soil_nutrient_entries OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.soil_nutrient_entries FROM PUBLIC, huahai_farm_runtime;
ALTER TABLE farm.soil_nutrient_entries ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.soil_nutrient_entries FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.soil_nutrient_entries;
CREATE POLICY company_boundary ON farm.soil_nutrient_entries
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
GRANT SELECT, INSERT ON TABLE farm.soil_nutrient_entries TO huahai_farm_runtime;
GRANT UPDATE (sampled_on, n_value, p_value, k_value, institution, status, version, updated_by, updated_at)
  ON TABLE farm.soil_nutrient_entries TO huahai_farm_runtime;

-- ── 修改记录 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.soil_nutrient_entry_events (
    entry_id uuid NOT NULL,
    version bigint NOT NULL,
    organization_id uuid NOT NULL,
    before_value jsonb,
    after_value jsonb NOT NULL,
    actor uuid NOT NULL REFERENCES farm.business_users(user_id),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT soil_nutrient_entry_events_pkey PRIMARY KEY (entry_id, version),
    CONSTRAINT soil_nutrient_entry_events_entry_fkey FOREIGN KEY (organization_id, entry_id)
      REFERENCES farm.soil_nutrient_entries(organization_id, entry_id),
    CONSTRAINT soil_nutrient_entry_events_version_check CHECK (version >= 1),
    CONSTRAINT soil_nutrient_entry_events_before_check
      CHECK ((version = 1) = (before_value IS NULL)
             AND (before_value IS NULL OR jsonb_typeof(before_value) = 'object')),
    CONSTRAINT soil_nutrient_entry_events_after_check CHECK (jsonb_typeof(after_value) = 'object')
);
DROP TRIGGER IF EXISTS immutable_history ON farm.soil_nutrient_entry_events;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.soil_nutrient_entry_events
    FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

ALTER TABLE farm.soil_nutrient_entry_events OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.soil_nutrient_entry_events FROM PUBLIC, huahai_farm_runtime;
ALTER TABLE farm.soil_nutrient_entry_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.soil_nutrient_entry_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.soil_nutrient_entry_events;
CREATE POLICY company_boundary ON farm.soil_nutrient_entry_events
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
GRANT SELECT, INSERT ON TABLE farm.soil_nutrient_entry_events TO huahai_farm_runtime;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m151_contract) THEN
    RAISE EXCEPTION '151 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
