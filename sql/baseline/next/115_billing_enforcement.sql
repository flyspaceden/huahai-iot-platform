-- 115：AI 收费第二期（开通与额度）——放行规则、预查、扣额度、额度查询、观察清单
--   （计划 docs/plans/AI_BILLING_PHASE2_PLAN_20261209 Task 3；设计 docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md
--   第 6、9 节；算法与接口形状见计划“共用约定 A / B / D”）。
--
--   只改函数，不改表（113 已建好 authorizations.would_deny / denied_objects 与 usage_records 的点数列）。
--   内部函数（不授权给任何角色）：
--     _decide  按设计 6.1 判断一次调用（只算不写）：功能不是公司出钱（PLATFORM 或没登记）或没带公司 → 放行；
--              带对象 → 每个对象此刻都要有有效权益，否则 EXPIRED（没过的对象都开通过）/ NOT_ENTITLED，并列出没过的；
--              没带对象 → 公司此刻有任一有效权益；最后 已用 < 本周总额度，否则 QUOTA_EXHAUSTED。
--     _judge   按总开关三档得出应答与要记的列：METER_ONLY 不调 _decide，应答 = 第一期 + "denied_objects":[]；
--              OBSERVE 放行，would_deny 记 _decide 的原因（应答多一项 would_deny，表里 denied_objects 记会被拦的对象）；
--              ENFORCE 按 _decide。
--   接口（SECURITY DEFINER，只授 huahai_billing_service）：
--     authorize     替换 110：写入改成 ON CONFLICT DO UPDATE（同一调用编号重试时重新判断，连同对象和模型）。
--     record_usage  替换 110：原有逻辑之后按共用约定 B 算点数，INSERT 时一次写好 category_code / category_multiplier /
--                   points / charged / week_start（usage_records 只追加）；真插入且 charged 时锁 tenants → week_ledger，
--                   加 used_points，再判断“第一次用完自动送”（只在 ENFORCE 档、只送本周、只送一次）。三档都扣。应答不变。
--     check         两种令牌都行；同样的判断，不写任何表。
--     tenant_quota  两种令牌都行；公司会员状态、本周百分比、提醒、重置时刻、已开通对象、本周是否送过；只读，不建每周账。
--     admin_watchlist  只认管理令牌：最近 N 天“会被拦”的分组计数；没有有效权益的公司“如果全部开通，上周会用掉百分之几”。
--   锁顺序：tenants → week_ledger。
--
-- 前置检查：114 已执行（billing._ledger 存在），否则拒绝。可重复执行。
-- 回退：sql/baseline/next/rollback/115_billing_enforcement_down.sql（authorize / record_usage 恢复成 110 原文，删其余新函数）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  IF to_regprocedure('billing._ledger(text, text, date)') IS NULL THEN
    RAISE EXCEPTION '115 被拒绝：billing._ledger 不存在（114_billing_membership 未执行）' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 内部函数（不授权给任何角色）────────────────────────────────────────────────────────
-- 判断一次调用（设计 6.1），只算不写；reason 为空 = 放行
CREATE OR REPLACE FUNCTION billing._decide(p_system text, p_feature text, p_tenant text, p_objects text[],
    p_at timestamptz, OUT reason text, OUT denied_objects text[])
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE v_payer text;
BEGIN
  denied_objects := '{}';
  IF p_tenant IS NULL THEN RETURN; END IF;
  SELECT f.payer INTO v_payer FROM billing.features f WHERE f.system_code = p_system AND f.feature_code = p_feature;
  -- 只有公司出钱的功能看开通和额度（没登记的功能和 record_usage 一样不扣，也不拦）
  IF v_payer IS DISTINCT FROM 'TENANT' THEN RETURN; END IF;

  IF cardinality(coalesce(p_objects, '{}')) > 0 THEN
    denied_objects := ARRAY(
      SELECT DISTINCT x.id FROM unnest(p_objects) x(id)
      WHERE NOT EXISTS (SELECT 1 FROM billing.entitlements e
                        WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.object_id = x.id
                          AND e.revoked_at IS NULL AND e.starts_at <= p_at AND e.ends_at > p_at)
      ORDER BY 1);
    IF cardinality(denied_objects) > 0 THEN
      -- 没过的对象都开通过 → 已到期；有一个从没开通过 → 没开通
      reason := CASE WHEN EXISTS (
                       SELECT 1 FROM unnest(denied_objects) x(id)
                       WHERE NOT EXISTS (SELECT 1 FROM billing.entitlements e
                                         WHERE e.system_code = p_system AND e.tenant_id = p_tenant
                                           AND e.object_id = x.id AND e.starts_at <= p_at))
                     THEN 'NOT_ENTITLED' ELSE 'EXPIRED' END;
      RETURN;
    END IF;
  ELSIF NOT EXISTS (SELECT 1 FROM billing.entitlements e
                    WHERE e.system_code = p_system AND e.tenant_id = p_tenant
                      AND e.revoked_at IS NULL AND e.starts_at <= p_at AND e.ends_at > p_at) THEN
    reason := CASE WHEN EXISTS (SELECT 1 FROM billing.entitlements e
                                WHERE e.system_code = p_system AND e.tenant_id = p_tenant AND e.starts_at <= p_at)
                   THEN 'EXPIRED' ELSE 'NOT_ENTITLED' END;
    RETURN;
  END IF;

  -- 百分比 = least(100, floor(已用 × 100 ÷ 总额度))，到 100 当且仅当 已用 ≥ 总额度（114 _percent，只读不建账）
  IF billing._percent(p_system, p_tenant, p_at) >= 100 THEN
    reason := 'QUOTA_EXHAUSTED';
  END IF;
END $$;

-- 按总开关得出应答和要记的列（authorize / check 共用）
CREATE OR REPLACE FUNCTION billing._judge(p_system text, p_feature text, p_tenant text, p_objects text[],
    OUT mode text, OUT allowed boolean, OUT reason text, OUT would_deny text, OUT denied_objects text[],
    OUT response jsonb)
    LANGUAGE plpgsql STABLE SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE d record;
BEGIN
  mode := billing._setting('ENFORCEMENT_MODE') #>> '{}';
  IF mode IS NULL OR mode NOT IN ('OBSERVE', 'ENFORCE') THEN mode := 'METER_ONLY'; END IF;
  allowed := true;
  denied_objects := '{}';
  IF mode = 'METER_ONLY' THEN
    -- 和第一期逐字相同，只多一项 denied_objects
    response := jsonb_build_object('allowed', true, 'mode', 'METER_ONLY', 'reason', NULL,
                                   'denied_objects', '[]'::jsonb);
    RETURN;
  END IF;
  SELECT * INTO d FROM billing._decide(p_system, p_feature, p_tenant, p_objects, clock_timestamp());
  IF mode = 'OBSERVE' THEN
    -- 照常放行；表里记“如果真拦截会怎样”和会被拦的对象
    would_deny := d.reason;
    denied_objects := d.denied_objects;
    response := jsonb_build_object('allowed', true, 'mode', mode, 'reason', NULL, 'denied_objects', '[]'::jsonb,
                                   'would_deny', would_deny);
  ELSE
    allowed := d.reason IS NULL;
    reason := d.reason;
    denied_objects := d.denied_objects;
    response := jsonb_build_object('allowed', allowed, 'mode', mode, 'reason', reason,
                                   'denied_objects', to_jsonb(denied_objects));
  END IF;
END $$;

-- ── 接口函数 ─────────────────────────────────────────────────────────────────────────
-- 放行：按总开关判断并记一行；同一调用编号重试时重新判断、更新这一行
CREATE OR REPLACE FUNCTION billing.authorize(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; k record; j record;
BEGIN
  c := billing._caller(p_token, false);
  SELECT * INTO k FROM billing._call(p_request, c.system_code);
  SELECT * INTO j FROM billing._judge(k.system_code, k.feature_code, k.tenant_id, k.object_ids);
  INSERT INTO billing.authorizations(system_code, feature_code, source_id, attempt_no, seq, tenant_id,
                                     object_ids, model_code, decision, mode, reason, would_deny, denied_objects,
                                     caller_code)
  VALUES (k.system_code, k.feature_code, k.source_id, k.attempt_no, k.seq, k.tenant_id,
          k.object_ids, k.model_code, CASE WHEN j.allowed THEN 'ALLOW' ELSE 'DENY' END, j.mode, j.reason,
          j.would_deny, j.denied_objects, c.caller_code)
  ON CONFLICT ON CONSTRAINT authorizations_pkey DO UPDATE
    SET decision = EXCLUDED.decision, mode = EXCLUDED.mode, reason = EXCLUDED.reason,
        would_deny = EXCLUDED.would_deny, denied_objects = EXCLUDED.denied_objects,
        object_ids = EXCLUDED.object_ids, model_code = EXCLUDED.model_code;
  RETURN j.response;
END $$;

-- 预查：{system, feature, tenant_id?, object_ids?}，判断同 authorize，不写任何表；两种令牌都行
CREATE OR REPLACE FUNCTION billing.check(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE c billing.callers; v_system text; v_feature text; v_tenant text; v_ids text[]; j record;
BEGIN
  c := billing._caller_any(p_token);
  v_system := billing._text(p_request, 'system', '^[A-Z][A-Z0-9_]{1,39}$', true);
  IF v_system <> c.system_code THEN RAISE EXCEPTION 'HUAI_REASON:BILLING_SCOPE_FORBIDDEN'; END IF;
  v_feature := billing._text(p_request, 'feature', '^[A-Z][A-Z0-9_]{1,39}$', true);
  v_tenant := billing._text(p_request, 'tenant_id', '^[A-Za-z0-9_-]{1,64}$', false);
  v_ids := billing._ids(p_request, 'object_ids', false);
  SELECT * INTO j FROM billing._judge(v_system, v_feature, v_tenant, v_ids);
  RETURN j.response;
END $$;

-- 记用量：同一调用只记一行；已存在时返回已存那一行的成本。
-- 110 的逻辑之后按共用约定 B 算点数：只有带公司、功能公司出钱、结果成功、成本非空的才扣；
-- 类别倍率取调用带的对象在调用发生时有效权益上的最大值，对象都没有权益或没带对象时取公司当时全部有效权益的最大值，
-- 公司当时没有有效权益 → 不扣。点数算进调用发生时间所在的那一周。
CREATE OR REPLACE FUNCTION billing.record_usage(p_token text, p_request jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; k record; pr record; f record;
  v_outcome text; v_in bigint; v_image bigint; v_out bigint; v_calls bigint; v_images bigint; v_seconds numeric;
  v_at timestamptz; v_now timestamptz := clock_timestamp();
  v_input_price numeric; v_output_price numeric; v_unit_price numeric; v_qty numeric;
  v_cost numeric(14,6); v_priced boolean; v_rows integer;
  v_week date; v_category text; v_category_multiplier numeric; v_points numeric; v_charged boolean := false;
  v_tenant billing.tenants; l billing.week_ledger; v_cfg jsonb; v_total numeric; v_bonus numeric; v_grant uuid;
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

  -- 点数（usage_records 只追加，这些列必须在 INSERT 时一次写好）
  v_week := billing._week_start(v_at);
  IF k.tenant_id IS NOT NULL AND f.payer = 'TENANT' AND v_outcome = 'SUCCEEDED' AND v_cost IS NOT NULL THEN
    SELECT e.category_code, e.multiplier INTO v_category, v_category_multiplier
    FROM billing.entitlements e
    WHERE e.system_code = k.system_code AND e.tenant_id = k.tenant_id AND e.object_id = ANY(k.object_ids)
      AND e.revoked_at IS NULL AND e.starts_at <= v_at AND e.ends_at > v_at
    ORDER BY e.multiplier DESC, e.category_code LIMIT 1;
    IF v_category_multiplier IS NULL THEN
      SELECT e.category_code, e.multiplier INTO v_category, v_category_multiplier
      FROM billing.entitlements e
      WHERE e.system_code = k.system_code AND e.tenant_id = k.tenant_id
        AND e.revoked_at IS NULL AND e.starts_at <= v_at AND e.ends_at > v_at
      ORDER BY e.multiplier DESC, e.category_code LIMIT 1;
    END IF;
    IF v_category_multiplier IS NOT NULL THEN
      BEGIN
        v_points := round(v_cost * 100 * v_category_multiplier * f.multiplier, 6)::numeric(16,6);
        v_charged := true;
      EXCEPTION WHEN numeric_value_out_of_range THEN
        v_points := NULL;  -- 异常量：照记用量，不扣额度，待人工核对
      END;
    END IF;
  END IF;

  INSERT INTO billing.usage_records(system_code, feature_code, source_id, attempt_no, seq, tenant_id, object_ids,
      model_code, outcome, input_tokens, image_tokens, output_tokens, calls, images, seconds, payer,
      feature_multiplier, price_id, input_price, output_price, unit_price, cost_yuan, occurred_at, caller_code,
      category_code, category_multiplier, points, charged, week_start)
  VALUES (k.system_code, k.feature_code, k.source_id, k.attempt_no, k.seq, k.tenant_id, k.object_ids,
      k.model_code, v_outcome, v_in, v_image, v_out, v_calls, v_images, v_seconds, f.payer,
      f.multiplier, pr.price_id, v_input_price, v_output_price, v_unit_price, v_cost, v_at, c.caller_code,
      v_category, v_category_multiplier, v_points, v_charged, v_week)
  ON CONFLICT ON CONSTRAINT usage_records_call_key DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  IF v_rows = 0 THEN
    SELECT u.cost_yuan, u.price_id IS NOT NULL INTO v_cost, v_priced FROM billing.usage_records u
    WHERE u.system_code = k.system_code AND u.feature_code = k.feature_code AND u.source_id = k.source_id
      AND u.attempt_no = k.attempt_no AND u.seq = k.seq;
  ELSIF v_charged THEN
    -- 扣额度：锁顺序 tenants → week_ledger；“第一次用完自动送”在这两把锁下判断，只送一次
    v_tenant := billing._lock_tenant(k.system_code, k.tenant_id);
    l := billing._ledger(k.system_code, k.tenant_id, v_week);
    UPDATE billing.week_ledger SET used_points = used_points + v_points, updated_at = v_now
    WHERE system_code = k.system_code AND tenant_id = k.tenant_id AND week_start = v_week
    RETURNING * INTO l;
    -- 只在真拦截档送（只记账 / 观察档不拦，不能把一次性的赠送用掉）；
    -- 只送本周（补报到过去周的用量不触发，免得把一次性的赠送用在已经过去的周）
    IF v_tenant.first_exhaust_bonus_at IS NULL AND v_week = billing._week_start(v_now) AND l.base_points > 0
       AND billing._setting('ENFORCEMENT_MODE') #>> '{}' = 'ENFORCE' THEN
      v_cfg := billing._setting('FIRST_EXHAUST_BONUS');
      IF v_cfg IS NOT NULL AND coalesce((v_cfg ->> 'enabled')::boolean, false) THEN
        v_total := l.base_points + coalesce((SELECT sum(w.points) FROM billing.week_extras w
                                             WHERE w.system_code = k.system_code AND w.tenant_id = k.tenant_id
                                               AND w.week_start = v_week), 0);
        v_bonus := round(l.base_points * (v_cfg ->> 'ratio')::numeric, 4);
        IF l.used_points - l.reset_baseline >= v_total AND v_bonus > 0 THEN
          INSERT INTO billing.grants(system_code, tenant_id, kind, campaign, reason, actor, payload)
          VALUES (k.system_code, k.tenant_id, 'FIRST_EXHAUST', '第一次用完自动送', '本周额度第一次用完，自动追加',
                  'system', jsonb_build_object('ratio', (v_cfg ->> 'ratio'), 'points', v_bonus::text,
                                               'week_start', v_week))
          RETURNING grant_id INTO v_grant;
          INSERT INTO billing.week_extras(system_code, tenant_id, week_start, points, source, grant_id)
          VALUES (k.system_code, k.tenant_id, v_week, v_bonus, 'FIRST_EXHAUST', v_grant);
          UPDATE billing.tenants SET first_exhaust_bonus_at = v_now
          WHERE system_code = k.system_code AND tenant_id = k.tenant_id;
        END IF;
      END IF;
    END IF;
  END IF;
  RETURN jsonb_build_object('recorded', v_rows = 1, 'cost_yuan', v_cost::text, 'priced', v_priced);
END $$;

-- 公司额度（共用约定 D）：只读，不建每周账；百分比没有有效权益时为 null
CREATE OR REPLACE FUNCTION billing.tenant_quota(p_token text, p_tenant text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_now timestamptz := clock_timestamp(); v_week date; m record; v_percent integer;
  v_mode text; v_bonus_at timestamptz;
BEGIN
  c := billing._caller_any(p_token);
  PERFORM billing._tenant_id(p_tenant);
  v_week := billing._week_start(v_now);
  v_mode := billing._setting('ENFORCEMENT_MODE') #>> '{}';
  IF v_mode IS NULL OR v_mode NOT IN ('OBSERVE', 'ENFORCE') THEN v_mode := 'METER_ONLY'; END IF;
  SELECT * INTO m FROM billing._membership(c.system_code, p_tenant, v_now);
  v_percent := billing._percent(c.system_code, p_tenant, v_now);
  SELECT t.first_exhaust_bonus_at INTO v_bonus_at FROM billing.tenants t
  WHERE t.system_code = c.system_code AND t.tenant_id = p_tenant;
  RETURN jsonb_build_object(
    'mode', v_mode, 'status', m.status, 'expires_at', m.expires_at, 'days_left', m.days_left,
    'percent', v_percent,
    'warn', coalesce(v_percent >= (billing._setting('WARN_RATIO') #>> '{}')::numeric * 100, false),
    'resets_at', billing._week_end(v_week),
    'entitled_object_ids', coalesce((SELECT jsonb_agg(a.object_id ORDER BY a.object_id)
                                     FROM billing._active_entitlements(c.system_code, p_tenant, v_now) a),
                                    '[]'::jsonb),
    'bonus_notice', coalesce(v_bonus_at >= (v_week::timestamp AT TIME ZONE 'Asia/Shanghai')
                             AND v_bonus_at < billing._week_end(v_week), false));
END $$;

-- 观察清单：{days?}（1–92，默认 7）
--   would_deny：最近 N 天 would_deny 非空的放行记录，按 公司 × 功能 × 原因 计数（最多 1000 组）；
--   projection：此刻没有有效权益、但有已核定对象的公司，“如果全部开通，上周会用掉百分之几”
--     = least(2147483647, floor(上周 Σ(cost_yuan × 100 × 功能倍率 × 类别倍率) × 100 ÷ Σ(已核定对象 单元数 × 类别每周额度)))，不按 100 封顶；
--     只算公司出钱、成功、有成本的调用；类别倍率取该公司已核定对象类别的最大值。
CREATE OR REPLACE FUNCTION billing.admin_watchlist(p_token text, p_filter jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  c billing.callers; v_days bigint; v_now timestamptz := clock_timestamp(); v_this date; v_from timestamptz;
  v_to timestamptz;
BEGIN
  c := billing._caller(p_token, true);
  v_days := coalesce(billing._int(coalesce(p_filter, '{}'::jsonb), 'days', 1, 92, false), 7);
  v_this := billing._week_start(v_now);
  v_from := (v_this - 7)::timestamp AT TIME ZONE 'Asia/Shanghai';
  v_to := v_this::timestamp AT TIME ZONE 'Asia/Shanghai';
  RETURN jsonb_build_object(
    'would_deny', coalesce((
      SELECT jsonb_agg(jsonb_build_object('tenant_id', g.tenant_id, 'feature_code', g.feature_code,
                                          'reason', g.would_deny, 'count', g.n)
                       ORDER BY g.n DESC, g.tenant_id, g.feature_code, g.would_deny)
      FROM (SELECT a.tenant_id, a.feature_code, a.would_deny, count(*) AS n
            FROM billing.authorizations a
            WHERE a.system_code = c.system_code AND a.would_deny IS NOT NULL
              AND a.created_at >= v_now - make_interval(days => v_days::integer)
            GROUP BY 1, 2, 3
            ORDER BY 4 DESC, 1, 2, 3
            LIMIT 1000) g), '[]'::jsonb),
    'projection', coalesce((
      SELECT jsonb_agg(jsonb_build_object('tenant_id', p.tenant_id, 'percent', p.percent)
                       ORDER BY p.percent DESC, p.tenant_id)
      FROM (SELECT o.tenant_id,
                   least(2147483647, floor(coalesce((SELECT sum(r.cost_yuan * 100 * coalesce(r.feature_multiplier, 1))
                                   FROM billing.usage_records r
                                   WHERE r.system_code = c.system_code AND r.tenant_id = o.tenant_id
                                     AND r.payer = 'TENANT' AND r.outcome = 'SUCCEEDED' AND r.cost_yuan IS NOT NULL
                                     AND r.occurred_at >= v_from AND r.occurred_at < v_to), 0)
                         * max(k.multiplier) * 100 / sum(o.units * k.weekly_points_per_unit)))::integer AS percent
            FROM billing.objects o
            JOIN billing.categories k ON k.system_code = o.system_code AND k.category_code = o.category_code
            WHERE o.system_code = c.system_code AND o.status = 'VERIFIED'
              AND NOT EXISTS (SELECT 1 FROM billing.entitlements e
                              WHERE e.system_code = o.system_code AND e.tenant_id = o.tenant_id
                                AND e.revoked_at IS NULL AND e.starts_at <= v_now AND e.ends_at > v_now)
            GROUP BY o.tenant_id
            HAVING sum(o.units * k.weekly_points_per_unit) > 0
            ORDER BY o.tenant_id
            LIMIT 1000) p), '[]'::jsonb));
END $$;

-- ── 属主与授权 ───────────────────────────────────────────────────────────────────────
DO $$
DECLARE fn regprocedure;
BEGIN
  FOR fn IN SELECT p.oid::regprocedure FROM pg_catalog.pg_proc p
            WHERE p.pronamespace = 'billing'::regnamespace LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', fn);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', fn);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION
    billing.authorize(text, jsonb),
    billing.record_usage(text, jsonb),
    billing.check(text, jsonb),
    billing.tenant_quota(text, text),
    billing.admin_watchlist(text, jsonb)
  TO huahai_billing_service;

COMMIT;
