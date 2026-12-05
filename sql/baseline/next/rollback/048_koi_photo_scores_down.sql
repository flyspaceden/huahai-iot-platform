-- 回退 048_koi_photo_scores：删四个评分函数（koi_score_claim / finish / beat / service）
--   与两张表（farm.koi_photo_scores、farm.koi_score_worker）。
-- 安全闸：库里只要有任何评分记录（farm.koi_photo_scores，任一公司、任一状态）就拒绝执行并报错——
--   删表会永久丢失评分结果；需要回退时先导出备份、确认后人工清空评分记录再执行。
--   评分进程报到行（farm.koi_score_worker）随时可由评分进程重新写入，不设闸。
-- 不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。可重复执行（048 未执行时什么都不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 安全闸：表开了 FORCE RLS，非超级用户的属主也只看得到当前公司的行，所以逐公司数（同 044 / 046 回退）
DO $$
DECLARE
  org uuid;
  n bigint := 0;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  IF to_regclass('farm.koi_photo_scores') IS NULL THEN
    RETURN;
  END IF;
  FOR org IN SELECT o.organization_id FROM iot.organizations o ORDER BY o.organization_id LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', org::text, true);
    -- 表在运行时才确定存在，用动态 SQL（048 未执行时上面已返回）
    EXECUTE 'SELECT count(*) FROM farm.koi_photo_scores WHERE organization_id = $1' INTO STRICT n USING org;
    EXIT WHEN n > 0;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
  IF n > 0 THEN
    RAISE EXCEPTION '拒绝回退 048：库里已有锦鲤品相评分记录（farm.koi_photo_scores）。删表会永久丢失评分结果；请先导出备份、确认后人工清空评分记录再执行本脚本。';
  END IF;
END
$$;

DROP FUNCTION IF EXISTS farm.koi_score_service();
DROP FUNCTION IF EXISTS farm.koi_score_beat(text, jsonb);
DROP FUNCTION IF EXISTS farm.koi_score_finish(uuid, uuid, jsonb);
DROP FUNCTION IF EXISTS farm.koi_score_claim(text, boolean);
DROP TABLE IF EXISTS farm.koi_score_worker;
DROP TABLE IF EXISTS farm.koi_photo_scores;

COMMIT;
