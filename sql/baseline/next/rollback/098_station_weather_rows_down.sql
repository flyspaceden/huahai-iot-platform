-- 回退 098_station_weather_rows：只删 farm.station_weather_rows(uuid,bigint,bigint,integer[])
-- （以及 098 上线前本机库可能留下的 3 参数旧签名）。不改表、不删数据。
-- 回退顺序：先回代码（公司侧 / 保险侧的“气象实测”读取），再执行本脚本。若 098 之外还有函数引用本函数
-- （更晚的迁移），本脚本拒绝执行。
-- 不涉及历史投影函数指纹契约。可重复执行（098 未执行时是空操作）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：098 之外的函数若还引用本函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname = 'station_weather_rows')
    AND p.prosrc LIKE '%station_weather_rows%';
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '098 回退被拒绝：这些函数仍依赖 farm.station_weather_rows（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.station_weather_rows(uuid, bigint, bigint, integer[]);
DROP FUNCTION IF EXISTS farm.station_weather_rows(uuid, bigint, bigint);

COMMIT;
