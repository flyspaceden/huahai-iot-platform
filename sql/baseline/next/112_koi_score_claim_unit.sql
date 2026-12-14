-- 112：AI 收费第一期（计量）——锦鲤评分任务带出鱼所在的池
--   （计划 docs/plans/AI_BILLING_PHASE1_PLAN_20261208 Task 7；“共用约定 A”：KOI_SCORING 涉及的塘 = 鱼当前的池，可空）。
--
--   CREATE OR REPLACE farm.koi_score_claim(text, boolean)。基于该函数的最新定义：next/ 下只有
--   048_koi_photo_scores.sql 定义过它（之后没有任何迁移改过），函数体照抄 048，只改两处：
--     · 领到任务后多查一次鱼当前所在的池：farm.koi_fish.unit_id（按 organization_id + fish_id，可空）；
--     · 返回对象在 048 的 {score_id, organization_id, lease_token, asset_id, variety, length_cm} 之外
--       多两个键 fish_id、unit_id（鱼没有池时 unit_id 为 null）。
--   签名、返回类型、VOLATILE / SECURITY DEFINER / search_path、属主 huahai_owner、授权（REVOKE PUBLIC，
--   只授 huahai_farm_runtime EXECUTE）都与 048 相同；下面照 048 再声明一次属主与授权（可重复执行，结果不变）。
--   现有评分进程只按键名取值，多出的键不影响它。
--
-- 前置检查：048 必须已执行（评分表和领取函数都在），否则拒绝。
-- 不改表、不改其他函数；不在历史投影函数指纹契约内（sql/postgresql/farm/150*、159*、160*）。可重复执行。
-- 注意：之后若单独重跑 048，会把本函数恢复成 048 原文，须再执行一次 112。
-- 回退：sql/baseline/next/rollback/112_koi_score_claim_unit_down.sql（把函数恢复成 048 原文）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：048 必须已执行
DO $$
BEGIN
  IF to_regclass('farm.koi_photo_scores') IS NULL
     OR to_regprocedure('farm.koi_score_claim(text,boolean)') IS NULL THEN
    RAISE EXCEPTION '112 被拒绝：048 尚未执行，先执行 048' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 评分进程取任务（跨公司；同 048，返回值多 fish_id、unit_id） ─────────────────────
CREATE OR REPLACE FUNCTION farm.koi_score_claim(p_model_version text, p_fresh boolean DEFAULT false)
    RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE picked farm.koi_photo_scores%ROWTYPE; photo_asset uuid; fish_unit uuid;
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
  -- 112：鱼当前所在的池（换池后按新池；没有池为 NULL）
  SELECT f.unit_id INTO fish_unit FROM farm.koi_fish f
   WHERE f.organization_id = picked.organization_id AND f.fish_id = picked.fish_id;
  RETURN jsonb_build_object(
    'score_id', picked.score_id, 'organization_id', picked.organization_id, 'lease_token', picked.lease_token,
    'asset_id', photo_asset, 'variety', picked.variety, 'length_cm', picked.length_cm,
    'fish_id', picked.fish_id, 'unit_id', fish_unit);
END $$;

ALTER FUNCTION farm.koi_score_claim(text, boolean) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.koi_score_claim(text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.koi_score_claim(text, boolean) TO huahai_farm_runtime;

COMMIT;
