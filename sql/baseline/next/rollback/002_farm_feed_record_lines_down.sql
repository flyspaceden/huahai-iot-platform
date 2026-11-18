-- 回退 002：会丢失尚未核销的现场投喂明细，仅在确认无业务数据或已全部核销时执行。
BEGIN;
DROP TABLE IF EXISTS farm.feed_record_lines;
COMMIT;
