-- 061：每口塘最新一份 AI 水质分析结果（用户批准 2026-11-28，见 docs/AI_WATER_ANALYSIS_DESIGN_20261128.md）。
--   表 farm.pond_water_analysis：每口塘一行，只存最新结果；塘删除时随之删除。运行角色对表没有任何表权限。
--   写入只经系统任务专用函数（runtime_task_session + runtime_task_validate，守卫同 060 的 market_public_registry）：
--     farm.pond_water_analysis_units()：本公司状态 ACTIVE 的塘（unit_type='POND'），按 unit_id 排序；
--     farm.pond_water_analysis_store(...)：upsert，computed_at = clock_timestamp()；塘不属本公司 → RESOURCE_NOT_FOUND；
--     farm.pond_water_analysis_clear(...)：删除该塘的行（塘不再适用时调用）。
--   读取 farm.pond_water_analysis_read(...)：不要求系统任务身份，按 farm.can_read_unit 判断（普通成员、大屏账号可读），
--     读不到或没有行返回 NULL。
--   属主 huahai_owner 在生产为安装超级用户，SECURITY DEFINER 下不受行级权限约束，
--     所以函数内所有读写都显式按 farm.company() 过滤，不依赖表上的 company_boundary 策略。
--   AI 分析值只存在本表，不写遥测、不占用指标码、不进入预警或通知。
-- 只加表和函数，不改任何已有函数 / 表 / 授权；不涉及历史投影函数指纹契约
--   （新函数不在 sql/postgresql/farm/150*、159*、160* 的契约清单内，也不重定义清单里的任何函数）。
-- 可重复执行。回退：sql/baseline/next/rollback/061_pond_water_analysis_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS farm.pond_water_analysis (
  organization_id uuid NOT NULL,
  unit_id uuid NOT NULL,
  computed_at timestamptz NOT NULL,
  status text NOT NULL CHECK (status IN ('OK', 'NO_DATA')),
  method_version integer NOT NULL,
  payload jsonb NOT NULL,
  PRIMARY KEY (organization_id, unit_id),
  FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id) ON DELETE CASCADE
);

ALTER TABLE farm.pond_water_analysis OWNER TO huahai_owner;
ALTER TABLE farm.pond_water_analysis ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.pond_water_analysis FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.pond_water_analysis;
CREATE POLICY company_boundary ON farm.pond_water_analysis
  USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.pond_water_analysis FROM PUBLIC;
REVOKE ALL ON farm.pond_water_analysis FROM huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.pond_water_analysis_units() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid;
BEGIN
  PERFORM farm.runtime_task_session();
  org := farm.company();
  who := farm.actor();
  IF org IS NULL OR who IS NULL OR NOT farm.runtime_task_validate(org, who) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN' USING ERRCODE = '42501';
  END IF;
  RETURN coalesce((
    SELECT jsonb_agg(jsonb_build_object('unit_id', u.unit_id) ORDER BY u.unit_id)
    FROM farm.production_units u
    WHERE u.organization_id = org AND u.status = 'ACTIVE' AND u.unit_type = 'POND'), '[]'::jsonb);
END $$;

CREATE OR REPLACE FUNCTION farm.pond_water_analysis_store(
    selected_unit uuid, new_status text, new_method integer, new_payload jsonb) RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid;
BEGIN
  PERFORM farm.runtime_task_session();
  org := farm.company();
  who := farm.actor();
  IF org IS NULL OR who IS NULL OR NOT farm.runtime_task_validate(org, who) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN' USING ERRCODE = '42501';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM farm.production_units u
                 WHERE u.organization_id = org AND u.unit_id = selected_unit) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO farm.pond_water_analysis AS a (organization_id, unit_id, computed_at, status, method_version, payload)
  VALUES (org, selected_unit, clock_timestamp(), new_status, new_method, new_payload)
  ON CONFLICT (organization_id, unit_id) DO UPDATE
    SET computed_at = EXCLUDED.computed_at, status = EXCLUDED.status,
        method_version = EXCLUDED.method_version, payload = EXCLUDED.payload;
END $$;

CREATE OR REPLACE FUNCTION farm.pond_water_analysis_clear(selected_unit uuid) RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid;
BEGIN
  PERFORM farm.runtime_task_session();
  org := farm.company();
  who := farm.actor();
  IF org IS NULL OR who IS NULL OR NOT farm.runtime_task_validate(org, who) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN' USING ERRCODE = '42501';
  END IF;
  DELETE FROM farm.pond_water_analysis a WHERE a.organization_id = org AND a.unit_id = selected_unit;
END $$;

CREATE OR REPLACE FUNCTION farm.pond_water_analysis_read(selected_unit uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; result jsonb;
BEGIN
  org := farm.company();
  IF org IS NULL OR selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
    RETURN NULL;
  END IF;
  SELECT jsonb_build_object(
           'computed_at', to_char(a.computed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
           'status', a.status, 'method_version', a.method_version, 'payload', a.payload)
    INTO result
  FROM farm.pond_water_analysis a
  WHERE a.organization_id = org AND a.unit_id = selected_unit;
  RETURN result;
END $$;

ALTER FUNCTION farm.pond_water_analysis_units() OWNER TO huahai_owner;
ALTER FUNCTION farm.pond_water_analysis_store(uuid, text, integer, jsonb) OWNER TO huahai_owner;
ALTER FUNCTION farm.pond_water_analysis_clear(uuid) OWNER TO huahai_owner;
ALTER FUNCTION farm.pond_water_analysis_read(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.pond_water_analysis_units() FROM PUBLIC;
REVOKE ALL ON FUNCTION farm.pond_water_analysis_store(uuid, text, integer, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION farm.pond_water_analysis_clear(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION farm.pond_water_analysis_read(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_water_analysis_units() TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_water_analysis_store(uuid, text, integer, jsonb) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_water_analysis_clear(uuid) TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_water_analysis_read(uuid) TO huahai_farm_runtime;

COMMIT;
