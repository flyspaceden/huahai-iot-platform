-- 探头型号可读名（2026-11-24）：
-- farm.sensor_template_model_names：按 template_id 取已发布探头型号模板里“最新版本”的 model_name，
-- 供工作台读数卡片与设备中心把 UUID 型的 template_id 显示成人能看懂的型号名。
-- 只读；探头型号模板目录是平台共享、已发布的（模板归平台组织，各公司盒子共用，表上读策略也是对所有人可读），
-- 型号名不是公司数据，所以不按公司过滤，只要求有公司上下文（farm.company() IS NOT NULL）；与 009 同属主（huahai_farm_iot_read_owner，065 已授予该表 SELECT + 只读策略）、同模式。
-- 只新建 / 替换一个只读函数，不改表、不动数据，可重复执行。
-- 回退：sql/baseline/next/rollback/010_farm_sensor_template_model_names_down.sql
BEGIN;

CREATE OR REPLACE FUNCTION farm.sensor_template_model_names(selected text[])
RETURNS TABLE(template_id text, model_name text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT DISTINCT ON (v.template_id) v.template_id, v.model_name
  FROM iot.sensor_template_versions v
  WHERE v.template_id = ANY(selected)
    AND farm.company() IS NOT NULL
  ORDER BY v.template_id, (v.organization_id = farm.company()) DESC, v.version DESC, v.organization_id
$$;
ALTER FUNCTION farm.sensor_template_model_names(text[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_template_model_names(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.sensor_template_model_names(text[]) TO huahai_farm_runtime;

COMMIT;
