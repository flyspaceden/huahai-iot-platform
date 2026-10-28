-- 空塘照片可仅归到塘口；不回填照片、轮次或日期历史。
BEGIN;
SET LOCAL lock_timeout='5s';
ALTER TABLE farm.photo_assignment_revisions
 DROP CONSTRAINT photo_assignment_revisions_state_check;
ALTER TABLE farm.photo_assignment_revisions
 ADD CONSTRAINT photo_assignment_revisions_state_check CHECK (
  state IN ('UNASSIGNED','UNIT_ONLY','UNIT_CYCLE','RETRACTED')
  AND (state<>'UNIT_ONLY' OR (station_id IS NOT NULL AND unit_id IS NOT NULL AND cycle_id IS NULL))
 );
COMMIT;
