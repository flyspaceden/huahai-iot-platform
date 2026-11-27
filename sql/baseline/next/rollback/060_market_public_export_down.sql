-- 回退 060_market_public_export：删掉公开登记函数和三张登记表（登记内容随之删除，回退前如需保留请先导出）。
-- 先停导出单元，再执行本文件。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DROP FUNCTION IF EXISTS farm.market_public_registry();
DROP TABLE IF EXISTS farm.market_public_readings;
DROP TABLE IF EXISTS farm.market_public_ponds;
DROP TABLE IF EXISTS farm.market_public_bases;
COMMIT;
