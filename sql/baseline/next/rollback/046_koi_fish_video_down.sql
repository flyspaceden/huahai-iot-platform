-- 回退 046_koi_fish_video：删 farm.koi_fish_photos 上的视频相关索引、约束、列与 files_purged_at 的按列授权。
-- 安全闸：库里只要有任何视频行（media_kind='VIDEO'，任一公司，含已作废的）就拒绝执行并报错——
--   删列会把视频行变成“没有封面、没有时长的照片”，登记信息永久丢失；需要回退时先导出、确认后由人工处理视频行再执行。
-- 不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。可重复执行（046 未执行时什么都不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 安全闸：表开了 FORCE RLS，表属主也只看得到当前公司的行，所以逐公司数（同 044 回退）
DO $$
DECLARE
  org uuid;
  n bigint := 0;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'farm.koi_fish_photos'::regclass
                 AND attname = 'media_kind' AND NOT attisdropped) THEN
    RETURN;
  END IF;
  FOR org IN SELECT o.organization_id FROM iot.organizations o ORDER BY o.organization_id LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', org::text, true);
    -- 列在运行时才确定存在，用动态 SQL（046 未执行时上面已返回）
    EXECUTE 'SELECT count(*) FROM farm.koi_fish_photos WHERE organization_id = $1 AND media_kind = ''VIDEO'''
      INTO STRICT n USING org;
    EXIT WHEN n > 0;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
  IF n > 0 THEN
    RAISE EXCEPTION '拒绝回退 046：库里已有视频行（media_kind=VIDEO，含已作废的）。删列会永久丢失视频的时长与封面登记；请先导出备份、确认后人工处理视频行再执行本脚本。';
  END IF;
END
$$;

DROP INDEX IF EXISTS farm.koi_fish_photos_video_active;
DROP INDEX IF EXISTS farm.koi_fish_photos_cover_key;
ALTER TABLE farm.koi_fish_photos
    DROP CONSTRAINT IF EXISTS koi_fish_photos_kind_check,
    DROP CONSTRAINT IF EXISTS koi_fish_photos_cover_asset_fkey,
    DROP CONSTRAINT IF EXISTS koi_fish_photos_duration_check,
    DROP CONSTRAINT IF EXISTS koi_fish_photos_media_kind_check;
-- 列删掉时按列授权随之消失；046 未执行时列不存在，REVOKE 会报错，所以不单独写 REVOKE
ALTER TABLE farm.koi_fish_photos
    DROP COLUMN IF EXISTS files_purged_at,
    DROP COLUMN IF EXISTS cover_asset_id,
    DROP COLUMN IF EXISTS duration_s,
    DROP COLUMN IF EXISTS media_kind;
COMMENT ON TABLE farm.koi_fish_photos IS '锦鲤照片（原图与小图；拍照时所在鱼池快照；只作废不删除）';

COMMIT;
