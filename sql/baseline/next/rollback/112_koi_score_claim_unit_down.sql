-- 回退 112_koi_score_claim_unit：把 farm.koi_score_claim(text, boolean) 恢复成 048_koi_photo_scores.sql 的原文
--   （048 是该函数在 112 之前的最新、也是唯一定义）。返回值不再带 fish_id、unit_id；
--   签名、安全属性、属主、授权与 048 相同（照 048 再声明一次）。
-- 回退顺序：先回代码（评分进程不读这两个键也能照常评分，只是计量不带塘），再执行本脚本。
-- 不删表、不动数据；不涉及历史投影函数指纹契约。可重复执行。
-- 048 已回退（领取函数不存在）时拒绝：不在没有评分表的库里重建领取函数。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  IF to_regclass('farm.koi_photo_scores') IS NULL
     OR to_regprocedure('farm.koi_score_claim(text,boolean)') IS NULL THEN
    RAISE EXCEPTION '拒绝回退 112：048 尚未执行或已回退，无需回退 112' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 评分进程取任务（048 原文） ───────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.koi_score_claim(p_model_version text, p_fresh boolean DEFAULT false)
    RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE picked farm.koi_photo_scores%ROWTYPE; photo_asset uuid;
BEGIN
  PERFORM farm.runtime_task_session();
  -- 只有一个评分进程：刚启动时还在跑的都是上次遗留的
  IF p_fresh IS TRUE THEN
    UPDATE farm.koi_photo_scores
       SET state = 'FAILED', failure_code = 'INTERRUPTED', finished_at = clock_timestamp()
     WHERE state = 'RUNNING';
  END IF;
  UPDATE farm.koi_photo_scores
     SET state = 'FAILED', failure_code = 'TIMEOUT', finished_at = clock_timestamp()
   WHERE state = 'RUNNING' AND lease_until <= clock_timestamp();
  UPDATE farm.koi_photo_scores
     SET state = 'FAILED', failure_code = 'MODEL_CHANGED', finished_at = clock_timestamp()
   WHERE state = 'QUEUED' AND model_version <> p_model_version;
  UPDATE farm.koi_photo_scores s
     SET state = 'FAILED', failure_code = 'PHOTO_GONE', finished_at = clock_timestamp()
   WHERE s.state = 'QUEUED'
     AND NOT EXISTS (
       SELECT 1 FROM farm.koi_fish_photos p
         JOIN farm.koi_fish f ON f.organization_id = p.organization_id AND f.fish_id = p.fish_id
        WHERE p.organization_id = s.organization_id AND p.photo_id = s.photo_id
          AND p.voided_at IS NULL AND f.deleted_at IS NULL);

  SELECT * INTO picked FROM farm.koi_photo_scores
   WHERE state = 'QUEUED'
   ORDER BY requested_at, score_id
   FOR UPDATE SKIP LOCKED LIMIT 1;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  UPDATE farm.koi_photo_scores
     SET state = 'RUNNING', lease_token = gen_random_uuid(),
         lease_until = clock_timestamp() + interval '10 minutes', started_at = clock_timestamp()
   WHERE score_id = picked.score_id
  RETURNING * INTO picked;
  SELECT p.asset_id INTO photo_asset FROM farm.koi_fish_photos p
   WHERE p.organization_id = picked.organization_id AND p.photo_id = picked.photo_id;
  RETURN jsonb_build_object(
    'score_id', picked.score_id, 'organization_id', picked.organization_id, 'lease_token', picked.lease_token,
    'asset_id', photo_asset, 'variety', picked.variety, 'length_cm', picked.length_cm);
END $$;

ALTER FUNCTION farm.koi_score_claim(text, boolean) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.koi_score_claim(text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.koi_score_claim(text, boolean) TO huahai_farm_runtime;

COMMIT;
