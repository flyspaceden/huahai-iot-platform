-- 回退 010：删掉探头型号名的只读函数（不动任何数据）。先把 API 切回不依赖 010 的 release。
BEGIN;
DROP FUNCTION IF EXISTS farm.sensor_template_model_names(text[]);
COMMIT;
