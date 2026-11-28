-- 回退 061_pond_water_analysis：删掉四个分析读写函数和每塘最新分析表（分析结果随之删除，可由分析进程重新算出）。
-- 先停分析单元，再执行本文件。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS farm.pond_water_analysis_read(uuid);
DROP FUNCTION IF EXISTS farm.pond_water_analysis_clear(uuid);
DROP FUNCTION IF EXISTS farm.pond_water_analysis_store(uuid, text, integer, jsonb);
DROP FUNCTION IF EXISTS farm.pond_water_analysis_units();
DROP TABLE IF EXISTS farm.pond_water_analysis;
COMMIT;
