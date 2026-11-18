-- 152：首放更正轮次状态及首转多目标起点历史；不依赖151的新基地默认配置。
BEGIN;
SET LOCAL lock_timeout='10s';

-- 原107的两条原因/状态CHECK由目录精确定位，不猜未命名CHECK的自动名称。
DO $$
DECLARE
    checks text[];
    constraint_name text;
BEGIN
    SELECT array_agg(conname ORDER BY conname) INTO checks
    FROM pg_constraint
    WHERE conrelid='farm.cycle_lifecycle_events'::regclass AND contype='c'
      AND pg_get_constraintdef(oid) LIKE '%INITIAL_TRANSFER_SOURCE_REMOVED%';
    IF cardinality(checks) IS DISTINCT FROM 2 THEN
        RAISE EXCEPTION 'Expected two original lifecycle reason checks';
    END IF;
    FOREACH constraint_name IN ARRAY checks LOOP
        EXECUTE format('ALTER TABLE farm.cycle_lifecycle_events DROP CONSTRAINT %I', constraint_name);
    END LOOP;
END $$;

ALTER TABLE farm.cycle_lifecycle_events
ADD CONSTRAINT cycle_lifecycle_opening_reason_check CHECK(reason_code IN (
    'INITIAL_TRANSFER_SOURCE_REMOVED','INITIAL_TRANSFER_SOURCE_RESTORED',
    'INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT','INITIAL_STOCK_SOURCE_REMOVED',
    'INITIAL_STOCK_SOURCE_RESTORED','INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT'
)),
ADD CONSTRAINT cycle_lifecycle_opening_transition_check CHECK(
    (action='AUTO_VOID' AND from_state<>'VOIDED' AND to_state='VOIDED'
     AND reason_code IN ('INITIAL_TRANSFER_SOURCE_REMOVED','INITIAL_STOCK_SOURCE_REMOVED'))
    OR (action='AUTO_RESTORE' AND from_state='VOIDED' AND to_state='OPEN'
        AND reason_code IN ('INITIAL_TRANSFER_SOURCE_RESTORED','INITIAL_STOCK_SOURCE_RESTORED'))
    OR (action='RESTORE_CONFLICT' AND from_state='VOIDED' AND to_state='CONFLICT'
        AND reason_code IN (
            'INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT','INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT'
        ))
);

DO $$
DECLARE
    constraints text[];
BEGIN
    SELECT array_agg(c.conname) INTO constraints
    FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=c.conrelid
    WHERE c.conrelid='farm.cycle_start_revisions'::regclass AND c.contype='u'
      AND a.attname='trigger_revision_id' AND c.conkey=ARRAY[a.attnum]::smallint[];
    IF cardinality(constraints) IS DISTINCT FROM 1 THEN
        RAISE EXCEPTION 'Expected original single-revision cycle start uniqueness';
    END IF;
    EXECUTE format('ALTER TABLE farm.cycle_start_revisions DROP CONSTRAINT %I', constraints[1]);
END $$;

ALTER TABLE farm.cycle_start_revisions
ADD CONSTRAINT cycle_start_revision_per_cycle_key UNIQUE(cycle_id,trigger_revision_id);
COMMIT;
