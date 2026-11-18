-- 单独以autocommit执行；仅撤去新增查询索引，保留全部回执。
DROP INDEX CONCURRENTLY iot.channel_receipts_unsent_outbox_text_idx;
