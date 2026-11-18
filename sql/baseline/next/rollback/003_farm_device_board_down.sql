-- 回退 003：删除工单表会丢失报修记录，仅在确认无需保留时执行。
BEGIN;
DROP TABLE IF EXISTS farm.device_work_orders;
DROP FUNCTION IF EXISTS farm.device_last_data(uuid[]);
COMMIT;
