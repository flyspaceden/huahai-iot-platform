-- 111：AI 收费第一期（计量）——把知识库拍照 AI 识别的历史用量导入收费区
--   （计划 docs/plans/AI_BILLING_PHASE1_PLAN_20261208 Task 8；字段限制见计划“共用约定 A / C”）。
--
--   这是 billing 与 farm 之间唯一一处跨区读取：只在本迁移里、由属主（超级用户或带 BYPASSRLS 的 huahai_owner）
--   执行一次；上线切换时可以再执行一次，补齐两次之间新增的历史行。收费服务和它的函数本身仍不读 farm 的任何对象。
--
--   来源：farm.model_usage_records 中 feature_code = 'KB_RECOGNITION' 的行（090 建表、092 写入），
--     LEFT JOIN farm.kb_recognition_jobs（同公司、job_id = source_id，两边都是 uuid）取任务的塘 unit_id。
--   写入 billing.usage_records（110），每行：
--     system_code='IOT'、feature_code 原样、source_id = job_id 文本、attempt_no 原样、seq=1、
--     tenant_id = organization_id 文本、object_ids = 任务的 unit_id（为空或找不到任务时为空数组）、
--     model_code = model、outcome 原样（原表没有 REJECTED，不做推断）、三个 token 列原样、
--     input_price / output_price / cost_yuan 原样（导入行有真实成本，汇总里算“已计价”）、price_id = NULL、
--     payer / feature_multiplier 取 billing.features 里 IOT/KB_RECOGNITION 的当前值、
--     occurred_at = 原行 created_at、caller_code='migration-111'、imported=true。
--   同一调用 (system, feature, source_id, attempt, seq) 已有行（之前导入过，或收费服务已经实时记过）时
--     ON CONFLICT DO NOTHING：不覆盖、不重复。
--   不合 110 字段格式的来源行（模型代码不匹配 ^[A-Za-z0-9_.:-]{1,128}$、attempt_no 超过 999、token 为负、
--     成本为负或超出 numeric(14,6)）不导入：整批照常提交，同时 RAISE WARNING 列出条数和前 20 个
--     “source_id#attempt_no”，请人工核对。原行仍留在 farm.model_usage_records，不会丢。
--     （线上 2026-12-08 共 12 行、全部 qwen3.8-flash，预期一行都不跳过。）
--   执行结束 RAISE NOTICE 报告：新导入 N 行、已存在 M 行、跳过 K 行。
--
-- 前置检查：090（farm.model_usage_records、farm.kb_recognition_jobs）和 110（billing.usage_records、
--   billing.features）都已执行；执行角色能绕过行级安全（farm 两张表强制行级安全，看不全会把历史读成 0 行），
--   另外 SET LOCAL row_security = off：万一被行级安全过滤，查询直接报错而不是悄悄少读。
-- 不建表、不改任何表和函数；不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/111_billing_import_kb_history_down.sql（用量只追加，什么都不删）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（检查写法同 101 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '111 被拒绝：当前角色 % 不能绕过行级安全，读不全拍照识别历史；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 前置检查：090 与 110 都已执行
DO $$
BEGIN
  IF to_regclass('farm.model_usage_records') IS NULL OR to_regclass('farm.kb_recognition_jobs') IS NULL THEN
    RAISE EXCEPTION '111 需要先执行 090（farm.model_usage_records / farm.kb_recognition_jobs 不存在）'
      USING ERRCODE = '55000';
  END IF;
  IF to_regclass('billing.usage_records') IS NULL OR to_regclass('billing.features') IS NULL THEN
    RAISE EXCEPTION '111 需要先执行 110（billing.usage_records / billing.features 不存在）'
      USING ERRCODE = '55000';
  END IF;
END $$;

SET LOCAL row_security = off;

DO $$
DECLARE
  v_inserted bigint;
  v_valid bigint;
  v_skipped bigint;
  v_skipped_keys text;
BEGIN
  INSERT INTO billing.usage_records(system_code, feature_code, source_id, attempt_no, seq, tenant_id, object_ids,
      model_code, outcome, input_tokens, image_tokens, output_tokens, payer, feature_multiplier, price_id,
      input_price, output_price, cost_yuan, occurred_at, caller_code, imported)
  SELECT 'IOT', r.feature_code, r.source_id::text, r.attempt_no, 1, r.organization_id::text,
         CASE WHEN j.unit_id IS NULL THEN '{}'::text[] ELSE ARRAY[j.unit_id::text] END,
         r.model, r.outcome, r.input_tokens, r.image_tokens, r.output_tokens, f.payer, f.multiplier, NULL,
         r.input_price, r.output_price, r.cost_yuan, r.created_at, 'migration-111', true
  FROM farm.model_usage_records r
  LEFT JOIN farm.kb_recognition_jobs j ON j.job_id = r.source_id AND j.organization_id = r.organization_id
  LEFT JOIN billing.features f ON f.system_code = 'IOT' AND f.feature_code = 'KB_RECOGNITION'
  WHERE r.feature_code = 'KB_RECOGNITION'
    AND r.model ~ '^[A-Za-z0-9_.:-]{1,128}$'
    AND r.attempt_no BETWEEN 1 AND 999
    AND coalesce(r.input_tokens, 0) >= 0 AND coalesce(r.image_tokens, 0) >= 0 AND coalesce(r.output_tokens, 0) >= 0
    AND (r.cost_yuan IS NULL OR (r.cost_yuan >= 0 AND r.cost_yuan < 100000000))
  ORDER BY r.created_at, r.usage_id
  ON CONFLICT (system_code, feature_code, source_id, attempt_no, seq) DO NOTHING;
  GET DIAGNOSTICS v_inserted = ROW_COUNT;

  SELECT count(*) FILTER (WHERE ok), count(*) FILTER (WHERE NOT ok),
         string_agg(k, ', ' ORDER BY k) FILTER (WHERE NOT ok AND n <= 20)
  INTO v_valid, v_skipped, v_skipped_keys
  FROM (
    SELECT x.ok, x.k, row_number() OVER (PARTITION BY x.ok ORDER BY x.k) AS n
    FROM (
      SELECT r.source_id::text || '#' || r.attempt_no AS k,
             (r.model ~ '^[A-Za-z0-9_.:-]{1,128}$'
              AND r.attempt_no BETWEEN 1 AND 999
              AND coalesce(r.input_tokens, 0) >= 0 AND coalesce(r.image_tokens, 0) >= 0
              AND coalesce(r.output_tokens, 0) >= 0
              AND (r.cost_yuan IS NULL OR (r.cost_yuan >= 0 AND r.cost_yuan < 100000000))) AS ok
      FROM farm.model_usage_records r
      WHERE r.feature_code = 'KB_RECOGNITION') x) y;

  IF v_skipped > 0 THEN
    RAISE WARNING '111：跳过 % 行不合 billing 字段格式的拍照识别历史用量（未导入，原行仍在 farm.model_usage_records，请人工核对）：%',
      v_skipped, v_skipped_keys;
  END IF;
  RAISE NOTICE '111：拍照识别历史用量新导入 % 行，已存在 % 行（保持原样），跳过 % 行',
    v_inserted, v_valid - v_inserted, v_skipped;
END $$;

COMMIT;
