-- 下游已经发生的事实不因来源更正而消失；明确标为待核对历史上下文。
ALTER TABLE farm.cycle_batch_links DROP CONSTRAINT cycle_batch_links_basis_check;
ALTER TABLE farm.cycle_batch_links ADD CHECK(basis IN ('DIRECT','TRANSFER_CONTEXT','HISTORICAL_UNRESOLVED'));
