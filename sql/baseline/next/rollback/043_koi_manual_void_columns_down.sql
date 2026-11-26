-- 回退 043_koi_manual_void_columns：恢复 041 的整表 UPDATE 授权、收回两列的列级 UPDATE。
-- 041 已回退（表不存在）时什么都不做。不改数据，可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$ BEGIN
  IF to_regclass('farm.koi_manual_readings') IS NOT NULL THEN
    REVOKE UPDATE (voided_at, voided_by) ON farm.koi_manual_readings FROM huahai_farm_runtime;
    GRANT UPDATE ON farm.koi_manual_readings TO huahai_farm_runtime;
  END IF;
END $$;

COMMIT;
