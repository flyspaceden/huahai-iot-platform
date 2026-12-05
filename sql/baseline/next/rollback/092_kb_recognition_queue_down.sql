-- 回退 092_kb_recognition_queue：只删认领 / 状态迁移 / 导出三个函数。
-- 数据都在 090 的四张表里，本回退不动任何数据。先停识别单元（kb-recognition），再执行本文件。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS farm.kb_recognition_claim(text[]);
DROP FUNCTION IF EXISTS farm.kb_recognition_transition(uuid, uuid, text, jsonb);
DROP FUNCTION IF EXISTS farm.kb_recognition_export_rows(uuid, timestamp with time zone, timestamp with time zone);

COMMIT;
