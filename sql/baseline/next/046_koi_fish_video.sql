-- 046：锦鲤“鱼的视频” Task 1——鱼照片表 farm.koi_fish_photos 支持短视频
--   （计划见 .superpowers/sdd/KOI_FISH_VIDEO_PLAN_20261127/）。
--   新列：
--     media_kind：PHOTO（照片，已有行默认）/ VIDEO（短视频）；
--     duration_s：视频时长（秒，0.1–31.0；小程序拦 30 秒，留 1 秒误差）；
--     cover_asset_id：视频封面（同公司素材，外键写法同 044 的 asset_id），一个封面只属于一段视频；
--     files_purged_at：视频文件（视频、封面、封面小图）已真删的时间（koi-routine 在作废 / 删鱼一小时后删）。
--   表约束 koi_fish_photos_kind_check：照片不带时长、封面、清文件时间；视频必须带时长和封面、不带体长。
--   部分唯一索引 koi_fish_photos_cover_key（封面不重复）、部分索引 koi_fish_photos_video_active（每条鱼有效视频计数）。
--   运行账号 huahai_farm_runtime 加按列 UPDATE (files_purged_at)（同 044 的按列授权，仍不给整表 UPDATE、不给 DELETE）。
--   照片文件仍一律保留（files_purged_at 只允许出现在视频行上）。
-- 前提：044 已执行（表存在）。不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。
-- 已有数据不变（旧行都是照片），可重复执行。回退：sql/baseline/next/rollback/046_koi_fish_video_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

ALTER TABLE farm.koi_fish_photos
    ADD COLUMN IF NOT EXISTS media_kind text NOT NULL DEFAULT 'PHOTO',
    ADD COLUMN IF NOT EXISTS duration_s numeric(4,1),
    ADD COLUMN IF NOT EXISTS cover_asset_id uuid,
    ADD COLUMN IF NOT EXISTS files_purged_at timestamptz;

-- 约束按名字判断，已存在就跳过（重复执行不重建、不重复校验）
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'farm.koi_fish_photos'::regclass
                 AND conname = 'koi_fish_photos_media_kind_check') THEN
    ALTER TABLE farm.koi_fish_photos ADD CONSTRAINT koi_fish_photos_media_kind_check
      CHECK (media_kind = ANY (ARRAY['PHOTO', 'VIDEO']));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'farm.koi_fish_photos'::regclass
                 AND conname = 'koi_fish_photos_duration_check') THEN
    ALTER TABLE farm.koi_fish_photos ADD CONSTRAINT koi_fish_photos_duration_check
      CHECK (duration_s BETWEEN 0.1 AND 31.0);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'farm.koi_fish_photos'::regclass
                 AND conname = 'koi_fish_photos_cover_asset_fkey') THEN
    ALTER TABLE farm.koi_fish_photos ADD CONSTRAINT koi_fish_photos_cover_asset_fkey
      FOREIGN KEY (organization_id, cover_asset_id) REFERENCES farm.media_assets(organization_id, asset_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'farm.koi_fish_photos'::regclass
                 AND conname = 'koi_fish_photos_kind_check') THEN
    ALTER TABLE farm.koi_fish_photos ADD CONSTRAINT koi_fish_photos_kind_check CHECK (
      (media_kind = 'PHOTO' AND duration_s IS NULL AND cover_asset_id IS NULL AND files_purged_at IS NULL)
      OR (media_kind = 'VIDEO' AND duration_s IS NOT NULL AND cover_asset_id IS NOT NULL AND length_cm IS NULL));
  END IF;
END
$$;

COMMENT ON TABLE farm.koi_fish_photos IS
    '锦鲤照片与短视频（原图与小图 / 视频与封面；拍摄时所在鱼池快照；只作废不删除；照片文件不删，作废视频的文件由 koi-routine 清理）';

-- 封面只属于一段视频
CREATE UNIQUE INDEX IF NOT EXISTS koi_fish_photos_cover_key
    ON farm.koi_fish_photos (organization_id, cover_asset_id) WHERE cover_asset_id IS NOT NULL;
-- 每条鱼有效（未作废）视频计数（10 段上限）
CREATE INDEX IF NOT EXISTS koi_fish_photos_video_active
    ON farm.koi_fish_photos (organization_id, fish_id) WHERE media_kind = 'VIDEO' AND voided_at IS NULL;

-- 运行账号：只多一列按列 UPDATE（清文件时写 files_purged_at）；不给整表 UPDATE、不给 DELETE
GRANT UPDATE (files_purged_at) ON farm.koi_fish_photos TO huahai_farm_runtime;

COMMIT;
