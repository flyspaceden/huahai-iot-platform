-- 043：锦鲤通道最终修复——手工水质读数的 UPDATE 授权收窄到作废两列。
--   041 给运行账号的是整表 UPDATE（huahai_farm_runtime 可以改数值、测量时间、录入人等任何列）；
--   业务上只有“作废”（voided_at / voided_by）会改行，其他列只追加、不改。这里收回整表 UPDATE，
--   改为只给 UPDATE (voided_at, voided_by)；SELECT / INSERT 不变，仍不给 DELETE。
-- 前提：041 已执行（表存在）。不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。
-- 不改数据，可重复执行。回退：sql/baseline/next/rollback/043_koi_manual_void_columns_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

REVOKE UPDATE ON farm.koi_manual_readings FROM huahai_farm_runtime;
GRANT UPDATE (voided_at, voided_by) ON farm.koi_manual_readings TO huahai_farm_runtime;

COMMIT;
