-- 单独以autocommit执行；并发建索引不阻塞正常回执写入，不包BEGIN。
-- 保留原查询按输出别名outbox_id::text排序的语义。
CREATE INDEX CONCURRENTLY channel_receipts_unsent_outbox_text_idx
ON iot.channel_receipts ((outbox_id::text)) WHERE sent_at IS NULL;
