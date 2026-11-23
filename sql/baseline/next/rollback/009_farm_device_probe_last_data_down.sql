-- 回退 009：删掉探头最后数据时间的只读函数（不动任何数据）。先把 API 切回不依赖 009 的 release。
BEGIN;
DROP FUNCTION IF EXISTS farm.device_probe_last_data(uuid[]);
COMMIT;
