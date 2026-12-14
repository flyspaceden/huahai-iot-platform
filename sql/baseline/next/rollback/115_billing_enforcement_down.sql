-- 回退 115_billing_enforcement：billing.authorize、billing.record_usage 恢复成 110 的原文（逐字照抄
-- sql/baseline/next/110_billing_core.sql），删本迁移新增的 _decide / _judge / check / tenant_quota / admin_watchlist。
-- 不改表、不删数据：authorizations 里的 DENY / OBSERVE / ENFORCE 行、usage_records 已写的点数列、week_ledger 的已用、
-- 第一次用完自动送的 grants / week_extras 都留着（由 113 的回退管；113 回退见到 DENY 或非 METER_ONLY 的行会拒绝）。
-- 恢复后 authorize 只回 {"allowed":true,"mode":"METER_ONLY","reason":null}、重复放行只留第一行；record_usage 不再扣额度。
-- 拒绝执行的情形：执行角色既不是超级用户、也没有 BYPASSRLS（与 110 / 113 / 114 回退同一守卫）。
-- 回退顺序：先把收费服务和各进程回到不调用 check / tenant_quota / admin_watchlist 的版本，再执行本脚本。
-- 可重复执行（115 未执行时也只是把两个函数写成 110 原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（写法同 110 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '115 回退被拒绝：当前角色 % 不能绕过行级安全；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS billing.admin_watchlist(text, jsonb);
DROP FUNCTION IF EXISTS billing.tenant_quota(text, text);
DROP FUNCTION IF EXISTS billing.check(text, jsonb);
DROP FUNCTION IF EXISTS billing._judge(text, text, text, text[]);
DROP FUNCTION IF EXISTS billing._decide(text, text, text, text[], timestamptz);

-- ── 以下两个函数逐字照抄 110_billing_core.sql ────────────────────────────────────────
-- 放行（本期恒 ALLOW / METER_ONLY）；同一调用重复放行只留第一行
CREATE OR REPLACE FUNCTION billing.authorize(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; k record;
BEGIN
  c := billing._caller(p_token, false);
  SELECT * INTO k FROM billing._call(p_request, c.system_code);
  INSERT INTO billing.authorizations(system_code, feature_code, source_id, attempt_no, seq, tenant_id,
                                     object_ids, model_code, caller_code)
  VALUES (k.system_code, k.feature_code, k.source_id, k.attempt_no, k.seq, k.tenant_id,
          k.object_ids, k.model_code, c.caller_code)
  ON CONFLICT ON CONSTRAINT authorizations_pkey DO NOTHING;
  RETURN jsonb_build_object('allowed', true, 'mode', 'METER_ONLY', 'reason', NULL);
END $$;

-- 记用量：同一调用只记一行；已存在时返回已存那一行的成本
CREATE OR REPLACE FUNCTION billing.record_usage(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; k record; pr record; f record;
  v_outcome text; v_in bigint; v_image bigint; v_out bigint; v_calls bigint; v_images bigint; v_seconds numeric;
  v_at timestamptz; v_now timestamptz := clock_timestamp();
  v_input_price numeric; v_output_price numeric; v_unit_price numeric; v_qty numeric;
  v_cost numeric(14,6); v_priced boolean; v_rows integer;
BEGIN
  c := billing._caller(p_token, false);
  SELECT * INTO k FROM billing._call(p_request, c.system_code);
  v_outcome := billing._text(p_request, 'outcome', '^(SUCCEEDED|REJECTED|FAILED|UNKNOWN)$', true);
  v_in := billing._int(p_request, 'input_tokens', 0, 10000000000, false);
  v_image := billing._int(p_request, 'image_tokens', 0, 10000000000, false);
  v_out := billing._int(p_request, 'output_tokens', 0, 10000000000, false);
  v_calls := billing._int(p_request, 'calls', 0, 10000000000, false);
  v_images := billing._int(p_request, 'images', 0, 10000000000, false);
  v_seconds := round(billing._num(p_request, 'seconds', 0, 86400, false), 3);
  v_at := billing._time(p_request, 'occurred_at');
  IF v_at IS NULL OR v_at > v_now THEN v_at := v_now; END IF;

  SELECT * INTO pr FROM billing._price(k.model_code, v_at);
  v_priced := pr.price_id IS NOT NULL;
  BEGIN
    IF v_priced AND pr.meter_kind = 'TOKEN' AND pr.tiers IS NOT NULL THEN
      SELECT (t.e ->> 'input')::numeric, (t.e ->> 'output')::numeric INTO v_input_price, v_output_price
      FROM jsonb_array_elements(pr.tiers) WITH ORDINALITY AS t(e, i)
      WHERE jsonb_typeof(t.e -> 'up_to_input_tokens') = 'null'
         OR (t.e ->> 'up_to_input_tokens')::bigint >= coalesce(v_in, 0)
      ORDER BY t.i LIMIT 1;
      IF v_in IS NOT NULL OR v_out IS NOT NULL THEN
        v_cost := round((coalesce(v_in, 0) * v_input_price + coalesce(v_out, 0) * v_output_price) / 1000000, 6);
      END IF;
    ELSIF v_priced AND pr.meter_kind <> 'TOKEN' AND pr.unit_price IS NOT NULL THEN
      v_unit_price := pr.unit_price;
      v_qty := CASE pr.meter_kind WHEN 'CALL' THEN v_calls WHEN 'IMAGE' THEN v_images ELSE v_seconds END;
      v_cost := round(v_unit_price * v_qty, 6);
    END IF;
  EXCEPTION WHEN numeric_value_out_of_range THEN
    v_cost := NULL;  -- 超出 numeric(14,6) 的异常量：照记用量，成本留空待人工核对
  END;

  SELECT ft.payer, ft.multiplier INTO f FROM billing.features ft
  WHERE ft.system_code = k.system_code AND ft.feature_code = k.feature_code;

  INSERT INTO billing.usage_records(system_code, feature_code, source_id, attempt_no, seq, tenant_id, object_ids,
      model_code, outcome, input_tokens, image_tokens, output_tokens, calls, images, seconds, payer,
      feature_multiplier, price_id, input_price, output_price, unit_price, cost_yuan, occurred_at, caller_code)
  VALUES (k.system_code, k.feature_code, k.source_id, k.attempt_no, k.seq, k.tenant_id, k.object_ids,
      k.model_code, v_outcome, v_in, v_image, v_out, v_calls, v_images, v_seconds, f.payer,
      f.multiplier, pr.price_id, v_input_price, v_output_price, v_unit_price, v_cost, v_at, c.caller_code)
  ON CONFLICT ON CONSTRAINT usage_records_call_key DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  IF v_rows = 0 THEN
    SELECT u.cost_yuan, u.price_id IS NOT NULL INTO v_cost, v_priced FROM billing.usage_records u
    WHERE u.system_code = k.system_code AND u.feature_code = k.feature_code AND u.source_id = k.source_id
      AND u.attempt_no = k.attempt_no AND u.seq = k.seq;
  END IF;
  RETURN jsonb_build_object('recorded', v_rows = 1, 'cost_yuan', v_cost::text, 'priced', v_priced);
END $$;

-- CREATE OR REPLACE 保留原有属主与授权；这里再确认一遍
DO $$
BEGIN
  IF to_regprocedure('billing.authorize(text, jsonb)') IS NOT NULL THEN
    ALTER FUNCTION billing.authorize(text, jsonb) OWNER TO huahai_owner;
    ALTER FUNCTION billing.record_usage(text, jsonb) OWNER TO huahai_owner;
    REVOKE ALL ON FUNCTION billing.authorize(text, jsonb) FROM PUBLIC;
    REVOKE ALL ON FUNCTION billing.record_usage(text, jsonb) FROM PUBLIC;
  END IF;
END $$;
GRANT EXECUTE ON FUNCTION billing.authorize(text, jsonb), billing.record_usage(text, jsonb) TO huahai_billing_service;

COMMIT;
