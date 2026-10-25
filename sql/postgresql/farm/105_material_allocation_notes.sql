-- 分料说明按修订保存；旧记录保持未知，不回填或改写历史。
BEGIN;
SET LOCAL lock_timeout='5s';
ALTER TABLE farm.material_allocations
 ADD COLUMN note text CONSTRAINT material_allocations_note_length
 CHECK (note IS NULL OR char_length(note)<=4000);
COMMENT ON COLUMN farm.material_allocations.note IS
 '分料现场说明；旧记录未知，不回填，不代用更正原因';
COMMIT;
