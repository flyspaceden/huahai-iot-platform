-- 101：地块预警和种植记录第 4 期——种植记录表
--   （计划 docs/plans/INSURER_FIELD_ALERTS_RECORDS_PHASE4_PLAN_20261208 Task 2 与“数据约定 A”的 101 部分；
--   “建造者替用户定的”第 9 条：施肥、打药的“用了什么”最多 30 字、“用量”最多 20 字，说明最多 300 字，照片最多 9 张）。
--
--   新表（farm 模式，属主 huahai_owner；行级安全、属主、授权照 097 的 farm.field_profiles：
--   REVOKE PUBLIC，开启并强制行级安全，策略 company_boundary = organization_id = farm.company()）：
--   farm.planting_records            一条农事一行：record_id uuid PK（gen_random_uuid()）；
--                                    外键 (organization_id, station_id, unit_id) → farm.production_units；
--                                    record_type ∈ FERTILIZE 施肥 / IRRIGATE 灌溉 / SPRAY 打药 / PRUNE 修剪 /
--                                    HARVEST 采收 / PATROL 巡园；occurred_at 农事发生时间；
--                                    note ≤ 300 字；material_name ≤ 30 字、material_amount ≤ 20 字，
--                                    且只有施肥、打药可以填；photo_ids 最多 9 张（照片归属由程序校验）；
--                                    client_command_id 防重，UNIQUE(organization_id, client_command_id)；
--                                    created_by / voided_by → farm.business_users；voided_at 与 voided_by 同时有或同时无。
--                                    记录不能改，只能作废：运行账号只授 SELECT、INSERT 和 voided_at / voided_by 两列的 UPDATE。
--                                    触发器 planting_records_require_field（函数 farm.planting_records_require_field()）：
--                                    单元不是 FIELD 时拒绝写入（HUAI_REASON:PLANTING_UNIT_NOT_FIELD），写法同 097。
--                                    索引 (organization_id, unit_id, occurred_at DESC, record_id DESC) 供按地块倒序翻页。
--
-- 依赖 097（地块单元类型）与 099（本期以 099 为起点）；前置检查只看 099（099 自身已检查 095、097）。不依赖 100。
-- 不改现有表和函数；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/101_planting_records_down.sql（表里有数据时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：099 必须已执行（099 把 farm.ai_report_scope_units 放开到地块）
DO $$
BEGIN
  IF to_regclass('farm.field_profiles') IS NULL
     OR to_regprocedure('farm.ai_report_scope_units(uuid,uuid)') IS NULL
     OR NOT EXISTS (
       SELECT 1 FROM pg_catalog.pg_proc p
       WHERE p.oid = to_regprocedure('farm.ai_report_scope_units(uuid,uuid)') AND p.prosrc LIKE '%''FIELD''%'
     ) THEN
    RAISE EXCEPTION '101 被拒绝：099 尚未执行，先执行 099' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 种植记录 ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.planting_records (
    record_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    station_id uuid NOT NULL,
    unit_id uuid NOT NULL,
    record_type text NOT NULL,
    occurred_at timestamptz NOT NULL,
    note text,
    material_name text,
    material_amount text,
    photo_ids uuid[] NOT NULL DEFAULT '{}',
    client_command_id uuid NOT NULL,
    created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    voided_at timestamptz,
    voided_by uuid REFERENCES farm.business_users(user_id),
    CONSTRAINT planting_records_pkey PRIMARY KEY (record_id),
    CONSTRAINT planting_records_command_key UNIQUE (organization_id, client_command_id),
    CONSTRAINT planting_records_unit_fkey FOREIGN KEY (organization_id, station_id, unit_id)
      REFERENCES farm.production_units(organization_id, station_id, unit_id),
    CONSTRAINT planting_records_type_check
      CHECK (record_type IN ('FERTILIZE', 'IRRIGATE', 'SPRAY', 'PRUNE', 'HARVEST', 'PATROL')),
    CONSTRAINT planting_records_note_check CHECK (note IS NULL OR char_length(note) <= 300),
    CONSTRAINT planting_records_material_name_check
      CHECK (material_name IS NULL OR char_length(material_name) <= 30),
    CONSTRAINT planting_records_material_amount_check
      CHECK (material_amount IS NULL OR char_length(material_amount) <= 20),
    CONSTRAINT planting_records_photos_check CHECK (cardinality(photo_ids) <= 9),
    CONSTRAINT planting_records_material_type_check
      CHECK (record_type IN ('FERTILIZE', 'SPRAY') OR (material_name IS NULL AND material_amount IS NULL)),
    CONSTRAINT planting_records_void_check CHECK ((voided_at IS NULL) = (voided_by IS NULL))
);
CREATE INDEX IF NOT EXISTS planting_records_unit_time_idx
    ON farm.planting_records (organization_id, unit_id, occurred_at DESC, record_id DESC);

-- 单元不是地块时拒绝写入（调用人身份执行，读不到单元同样拒绝；写法同 097 farm.field_profiles_require_field）
CREATE OR REPLACE FUNCTION farm.planting_records_require_field() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM farm.production_units u
    WHERE u.organization_id = NEW.organization_id AND u.unit_id = NEW.unit_id AND u.unit_type = 'FIELD'
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:PLANTING_UNIT_NOT_FIELD' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION farm.planting_records_require_field() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.planting_records_require_field() FROM PUBLIC;
DROP TRIGGER IF EXISTS planting_records_require_field ON farm.planting_records;
CREATE TRIGGER planting_records_require_field
    BEFORE INSERT OR UPDATE OF organization_id, station_id, unit_id ON farm.planting_records
    FOR EACH ROW EXECUTE FUNCTION farm.planting_records_require_field();

ALTER TABLE farm.planting_records OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.planting_records FROM PUBLIC;
ALTER TABLE farm.planting_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.planting_records FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.planting_records;
CREATE POLICY company_boundary ON farm.planting_records
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
-- 记录不能改，只能作废：UPDATE 只给作废两列
GRANT SELECT, INSERT ON TABLE farm.planting_records TO huahai_farm_runtime;
GRANT UPDATE (voided_at, voided_by) ON TABLE farm.planting_records TO huahai_farm_runtime;

COMMIT;
