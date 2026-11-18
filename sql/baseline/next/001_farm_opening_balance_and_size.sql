-- 养殖重做第一期：期初建账标记与规格（尾/斤）。只加可空/默认列，不改既有数据与权限。
-- 回退：sql/baseline/next/rollback/001_farm_opening_balance_and_size_down.sql
BEGIN;
ALTER TABLE farm.production_events
  ADD COLUMN IF NOT EXISTS opening_balance boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS fish_per_jin numeric(15,3) CHECK (fish_per_jin IS NULL OR fish_per_jin > 0);
COMMENT ON COLUMN farm.production_events.opening_balance IS '期初建账：已在养塘首次上系统，数量为估算现存';
COMMENT ON COLUMN farm.production_events.fish_per_jin IS '规格：每斤尾数，用于尾数与重量互相估算';
COMMIT;
