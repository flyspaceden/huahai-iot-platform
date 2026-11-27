-- 060：华海 AI 农贸市场“真实养殖环境数据”公开登记（用户决定 2026-11-26）。
--   三张登记表：公开的基地（market_public_bases）、公开的塘（market_public_ponds）、每口塘公开哪几路读数（market_public_readings）。
--   登记由属主用 psql 写入；运行角色对三张表没有任何表权限，只能经只读函数 farm.market_public_registry() 读。
--   farm.market_public_registry()：只有“系统任务身份”（runtime_task_session + runtime_task_validate）能调通，
--     普通成员、后台接口身份、属主直连一律拒绝；只返回当前公司、已启用、塘所在基地与登记一致、塘状态 ACTIVE、
--     塘代号以“基地代号-”开头的登记。返回里的 unit_id / gateway_id / channel_id / metric_code 只供导出进程取数，
--     不进入公开文件（导出进程的白名单负责）。
--   属主 huahai_owner 在生产为安装超级用户（见 live_roles_20261114.sql），SECURITY DEFINER 下不受行级权限约束，
--     所以函数内所有读取都显式按 farm.company() 过滤，不依赖表上的 company_boundary 策略。
-- 只加表和函数，不改任何已有函数 / 表 / 授权；不涉及历史投影函数指纹契约
--   （新函数不在 sql/postgresql/farm/150*、159*、160* 的契约清单内，也不重定义清单里的任何函数）。
-- 可重复执行。回退：sql/baseline/next/rollback/060_market_public_export_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS farm.market_public_bases (
  organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
  station_id uuid NOT NULL,
  base_code text NOT NULL UNIQUE CHECK (base_code ~ '^[a-z0-9]{1,12}$'),
  base_name text CHECK (base_name IS NULL OR char_length(base_name) BETWEEN 1 AND 60),
  PRIMARY KEY (organization_id, station_id)
);

CREATE TABLE IF NOT EXISTS farm.market_public_ponds (
  organization_id uuid NOT NULL,
  station_id uuid NOT NULL,
  unit_id uuid NOT NULL,
  pond_code text NOT NULL UNIQUE CHECK (pond_code ~ '^[a-z0-9]{1,12}-[a-z0-9]{1,12}$'),
  pond_name text NOT NULL CHECK (char_length(pond_name) BETWEEN 1 AND 60),
  enabled boolean NOT NULL DEFAULT true,
  registered_by text NOT NULL CHECK (char_length(registered_by) BETWEEN 1 AND 60),
  registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (organization_id, unit_id),
  FOREIGN KEY (organization_id, station_id) REFERENCES farm.market_public_bases(organization_id, station_id),
  FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id)
);

CREATE TABLE IF NOT EXISTS farm.market_public_readings (
  organization_id uuid NOT NULL,
  unit_id uuid NOT NULL,
  reading_key text NOT NULL CHECK (reading_key ~ '^r[0-9]{1,3}$'),
  gateway_id uuid NOT NULL,
  channel_id text NOT NULL,
  metric_code integer NOT NULL,
  public_label text NOT NULL CHECK (char_length(public_label) BETWEEN 1 AND 40),
  metric_name text NOT NULL CHECK (char_length(metric_name) BETWEEN 1 AND 20),
  unit text NOT NULL CHECK (char_length(unit) <= 12),
  sort_order integer NOT NULL,
  PRIMARY KEY (organization_id, unit_id, reading_key),
  UNIQUE (organization_id, unit_id, gateway_id, channel_id, metric_code),
  FOREIGN KEY (organization_id, unit_id) REFERENCES farm.market_public_ponds(organization_id, unit_id) ON DELETE CASCADE
);

DO $tables$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['market_public_bases', 'market_public_ponds', 'market_public_readings'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
    EXECUTE format('CREATE POLICY company_boundary ON farm.%I '
                   'USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company())', t);
    EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC', t);
    EXECUTE format('REVOKE ALL ON farm.%I FROM huahai_farm_runtime', t);
  END LOOP;
END $tables$;

CREATE OR REPLACE FUNCTION farm.market_public_registry() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE org uuid; who uuid; result jsonb;
BEGIN
  PERFORM farm.runtime_task_session();
  org := farm.company();
  who := farm.actor();
  IF org IS NULL OR who IS NULL OR NOT farm.runtime_task_validate(org, who) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN' USING ERRCODE = '42501';
  END IF;
  WITH ponds AS (
    SELECT p.station_id, p.pond_code, jsonb_build_object(
      'code', p.pond_code, 'name', p.pond_name, 'unit_id', p.unit_id,
      'area_value', u.area_value, 'area_unit', coalesce(u.area_unit, ''),
      'readings', coalesce((
        SELECT jsonb_agg(jsonb_build_object(
          'key', r.reading_key, 'label', r.public_label, 'metric_name', r.metric_name, 'unit', r.unit,
          'gateway_id', r.gateway_id, 'channel_id', r.channel_id, 'metric_code', r.metric_code)
          ORDER BY r.sort_order, r.reading_key)
        FROM farm.market_public_readings r
        WHERE r.organization_id = org AND r.unit_id = p.unit_id), '[]'::jsonb)) AS item
    FROM farm.market_public_ponds p
    JOIN farm.market_public_bases b ON b.organization_id = p.organization_id AND b.station_id = p.station_id
    JOIN farm.production_units u ON u.organization_id = p.organization_id AND u.unit_id = p.unit_id
    WHERE p.organization_id = org AND p.enabled AND u.station_id = p.station_id AND u.status = 'ACTIVE'
      AND left(p.pond_code, char_length(b.base_code) + 1) = b.base_code || '-'
  ), bases AS (
    SELECT b.base_code, jsonb_build_object(
      'code', b.base_code, 'name', coalesce(b.base_name, s.name),
      'province', coalesce(s.province, ''), 'city', coalesce(s.city, ''), 'district', coalesce(s.district, ''),
      'address', coalesce(s.address_detail::text, ''), 'lat', s.latitude, 'lng', s.longitude,
      'ponds', (SELECT jsonb_agg(p.item ORDER BY p.pond_code) FROM ponds p WHERE p.station_id = b.station_id)) AS item
    FROM farm.market_public_bases b
    JOIN iot.stations s ON s.organization_id = b.organization_id AND s.station_id = b.station_id
    WHERE b.organization_id = org AND EXISTS (SELECT 1 FROM ponds p WHERE p.station_id = b.station_id)
  )
  SELECT jsonb_build_object('company_name', o.name,
           'bases', coalesce((SELECT jsonb_agg(x.item ORDER BY x.base_code) FROM bases x), '[]'::jsonb))
    INTO result
  FROM iot.organizations o WHERE o.organization_id = org;
  RETURN result;
END $$;

ALTER FUNCTION farm.market_public_registry() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.market_public_registry() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.market_public_registry() TO huahai_farm_runtime;

COMMIT;
