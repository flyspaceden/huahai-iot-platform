-- 用户确认：首次放养完全误填且无后续生产事实，作废该轮并恢复空塘；历史不删除。
ALTER TABLE farm.unit_cycles DROP CONSTRAINT unit_cycles_state_check;
ALTER TABLE farm.unit_cycles ADD CHECK(state IN ('OPEN','CLOSED','CONFLICT','VOIDED'));
ALTER TABLE farm.unit_cycles ADD COLUMN void_record_id uuid REFERENCES farm.business_records;
ALTER TABLE farm.batch_lifecycle_events DROP CONSTRAINT batch_lifecycle_events_action_check;
ALTER TABLE farm.batch_lifecycle_events ADD CHECK(action IN ('AUTO_COMPLETE','AUTO_REOPEN','CLOSURE_CONFLICT','AUTO_CANCEL'));
