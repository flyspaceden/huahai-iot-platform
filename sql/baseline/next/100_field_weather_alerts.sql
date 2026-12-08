-- 100：地块预警与种植记录第 4 期——基地天气预警种类、保险提醒接受天气预警、评价进程挑上地块与气象站
--   （计划 docs/plans/INSURER_FIELD_ALERTS_RECORDS_PHASE4_PLAN_20261208.md Task 1 与“数据约定 A”的 100）。
--
--   farm.alerts（005 建表；约束名已在本机测试库用 pg_constraint 查实：kind 的行内约束叫 alerts_kind_check）
--     · alerts_kind_check 重建为 kind IN ('WATER','DEVICE','WEATHER')（同名重建）；
--     · 加列 hazard text，约束 alerts_hazard_check：hazard IS NULL OR hazard IN ('RAIN','WIND','HEAT','COLD')；
--     · 加约束 alerts_weather_check：kind <> 'WEATHER' OR (unit_id IS NULL AND station_id IS NOT NULL
--       AND hazard IS NOT NULL AND metric_code IS NOT NULL)；alerts_hazard_kind_check：kind = 'WEATHER' OR hazard IS NULL；
--     · 唯一索引 alerts_one_active_weather(organization_id, station_id, hazard) WHERE condition='ACTIVE' AND kind='WEATHER'
--       （每个基地每种灾害同时只有一条进行中）。metric_code 约定：暴雨 41117、大风 41104、高温和低温 41101。
--     塘口的 alerts_check（WATER 须挂单元和指标）、alerts_check1（DEVICE 须有网关）与两个“进行中唯一”索引不动。
--
--   已核对（2026-12-08，本机测试库执行到 099）：
--     · farm.insurer_alert_enqueue 在 076 之后没有被重定义过（077–099 都没有改它；基线快照里没有它），
--       库里现行 prosrc 与 076_insurer_alert_push.sql 原文逐字相同。
--     · farm.insurer_alert_reserve 同上（076 之后没有被重定义过，现行 prosrc 与 076 原文逐字相同）。
--     · farm.runtime_task_scopes 在 095 之后没有被重定义过（096–099 都没有改它），库里现行 prosrc 与
--       095_ai_report_worker.sql 原文逐字相同。
--   三个函数逐字继承上述原文，只改写明的几处：
--   farm.insurer_alert_enqueue(p_alert, p_purpose)
--        塘口水质预警（kind='WATER' 且挂单元）的路径一字不改。原来“找不到这样的预警就返回 0”处，改为再看是不是本公司
--        的基地天气预警（kind='WEATHER'），不是仍返回 0（设备预警照旧不发）。天气预警：
--        OPEN / ESCALATE 的资格人 = 保险人员里“这个基地至少有一个在用塘口或地块（棚舍等没有“预警”这一类）
--        对他 insurer_alert_block_reason(...) IS NULL”
--        的人（即在这个基地任一单元开了“预警”、授权在有效期内、人和保险公司在用、开着提醒）；
--        insurer_alert_deliveries.unit_id 写这个人在这个基地里能收提醒的单元中 unit_id 最小的一个
--        （076 的 reserve 用它复核资格；也只作跳转用）。RECOVER 照原样：取这条预警已发出 OPEN 的人
--        （单元沿用那条 OPEN 记录的）。幂等键仍是 (alert_id, user_id, channel, purpose)。
--   farm.insurer_alert_reserve(p_delivery, ...)  已核对：在 076 之后没有被重定义过（077–099 都没有改它），库里现行
--        prosrc 与 076 原文逐字相同。只加一处：最后的 RETURN 之前，预警是 WEATHER 时另行返回——单元不靠
--        alerts.unit_id（天气预警为空），改用发送记录的 unit_id 取单元名；基地名取预警 station_id 的 iot.stations.name；
--        原有键不变（unit_id 给发送记录的单元），追加 kind、hazard，保证 alert 不为 NULL。塘口水质路径一字不改
--        （资格复核本来就用发送记录的 unit_id）。发送文字由代码（insurer_notify.build_message，Task 6）负责。
--   farm.runtime_task_scopes(...)   只改 evaluate 一支：在“有在用的塘 / 有开启提醒项 / 有进行中预警”之外，
--        多“有在用的地块”或“有配了测点的气象站（farm.alert_weather_sources.observed_point_ids 非空）”。
--   三个函数的属主、SECURITY DEFINER、search_path、授权照旧（CREATE OR REPLACE 保留授权；enqueue、reserve 照 076 重申）。
--
-- 依赖 076（enqueue 原文、insurer_alert_deliveries）、095（runtime_task_scopes 原文）、099（执行顺序）；
-- farm.alert_weather_sources 是更早的基地天气设置建的表，此处只读；前置检查见下。不在历史投影函数指纹契约内。可重复执行。
-- 回退：sql/baseline/next/rollback/100_field_weather_alerts_down.sql（有天气预警或它的保险发送记录时拒绝回退）。
-- 回退顺序：先回代码，再执行回退脚本；须先于 099 / 095 / 076 的回退执行（099 是本脚本的前置，
--   095 / 076 的回退会把 runtime_task_scopes / enqueue 还原为更早的原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：099 必须已执行（099 把 farm.ai_report_scope_units 放开到地块），076、095 的函数在
DO $$
BEGIN
  IF to_regprocedure('farm.ai_report_scope_units(uuid,uuid)') IS NULL
     OR NOT (SELECT p.prosrc LIKE '%''FIELD''%' FROM pg_catalog.pg_proc p
             WHERE p.oid = 'farm.ai_report_scope_units(uuid,uuid)'::regprocedure) THEN
    RAISE EXCEPTION '100 被拒绝：099 尚未执行，先执行 099' USING ERRCODE = '55000';
  END IF;
  IF to_regprocedure('farm.insurer_alert_enqueue(uuid,text)') IS NULL
     OR to_regclass('farm.insurer_alert_deliveries') IS NULL
     OR to_regclass('farm.alert_weather_sources') IS NULL THEN
    RAISE EXCEPTION '100 被拒绝：076 尚未执行（或缺 farm.alert_weather_sources）' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── farm.alerts：天气预警种类 ─────────────────────────────────────────────────────
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_kind_check;
ALTER TABLE farm.alerts ADD CONSTRAINT alerts_kind_check CHECK (kind IN ('WATER', 'DEVICE', 'WEATHER'));
ALTER TABLE farm.alerts ADD COLUMN IF NOT EXISTS hazard text;
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_hazard_check;
ALTER TABLE farm.alerts ADD CONSTRAINT alerts_hazard_check
  CHECK (hazard IS NULL OR hazard IN ('RAIN', 'WIND', 'HEAT', 'COLD'));
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_weather_check;
ALTER TABLE farm.alerts ADD CONSTRAINT alerts_weather_check
  CHECK (kind <> 'WEATHER' OR (unit_id IS NULL AND station_id IS NOT NULL AND hazard IS NOT NULL
                               AND metric_code IS NOT NULL));
ALTER TABLE farm.alerts DROP CONSTRAINT IF EXISTS alerts_hazard_kind_check;
ALTER TABLE farm.alerts ADD CONSTRAINT alerts_hazard_kind_check CHECK (kind = 'WEATHER' OR hazard IS NULL);
COMMENT ON COLUMN farm.alerts.hazard IS '天气预警的灾害种类：RAIN 暴雨 / WIND 大风 / HEAT 高温 / COLD 低温（只有 WEATHER 有）';
-- 每个基地每种灾害同时只有一条进行中的天气预警
CREATE UNIQUE INDEX IF NOT EXISTS alerts_one_active_weather ON farm.alerts(organization_id, station_id, hazard)
    WHERE condition = 'ACTIVE' AND kind = 'WEATHER';

-- ── 保险提醒入队：076 原文，塘口路径一字不改，加基地天气预警一支 ──────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_alert_enqueue(p_alert uuid, p_purpose text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  a farm.alerts%ROWTYPE;
  n integer;
BEGIN
  IF p_purpose IS NULL OR p_purpose NOT IN ('OPEN', 'ESCALATE', 'RECOVER') OR farm.company() IS NULL THEN
    RETURN 0;
  END IF;
  SELECT * INTO a FROM farm.alerts x
  WHERE x.alert_id = p_alert AND x.organization_id = farm.company() AND x.kind = 'WATER' AND x.unit_id IS NOT NULL;
  IF NOT FOUND THEN
    -- 100：不是挂塘口的水质预警时，看是不是基地天气预警（挂基地、不挂单元）；其余（设备预警等）照旧返回 0
    SELECT * INTO a FROM farm.alerts x
    WHERE x.alert_id = p_alert AND x.organization_id = farm.company() AND x.kind = 'WEATHER'
      AND x.station_id IS NOT NULL;
    IF NOT FOUND THEN RETURN 0; END IF;
    -- 资格人：这个基地里至少有一个在用单元对他 insurer_alert_block_reason(...) IS NULL 的保险人员；
    -- 发送记录的 unit_id 写他在这个基地里能收提醒的单元中 unit_id 最小的一个（只作资格复核和跳转用）。
    -- RECOVER 照原样：取这条预警已发出 OPEN 的人，单元沿用那条 OPEN 记录的。
    WITH eligible AS (
      SELECT m.insurer_id, m.user_id, u.unit_id
      FROM farm.insurer_members m
      JOIN farm.production_units u ON u.organization_id = a.organization_id AND u.station_id = a.station_id
       AND u.status = 'ACTIVE' AND u.unit_type IN ('POND', 'FIELD')  -- 棚舍等没有“预警”这一类，不作资格单元
      WHERE p_purpose IN ('OPEN', 'ESCALATE') AND m.status = 'ACTIVE'
        -- 只为少算：没有这家公司有效授权的保险公司，block_reason 一定是 NO_ACCESS（070 的授权展开同此口径）
        AND EXISTS (SELECT 1 FROM farm.insurer_grants g WHERE g.insurer_id = m.insurer_id
                    AND g.organization_id = a.organization_id AND g.status = 'ACTIVE')
        AND farm.insurer_alert_block_reason(m.insurer_id, m.user_id, u.unit_id) IS NULL
    ), people AS (
      SELECT e.insurer_id, e.user_id, (array_agg(e.unit_id ORDER BY e.unit_id))[1] AS unit_id
      FROM eligible e
      GROUP BY e.insurer_id, e.user_id
      UNION ALL
      SELECT d.insurer_id, d.user_id, (array_agg(d.unit_id ORDER BY d.unit_id))[1] AS unit_id
      FROM farm.insurer_alert_deliveries d
      WHERE p_purpose = 'RECOVER' AND d.alert_id = a.alert_id AND d.organization_id = a.organization_id
        AND d.purpose = 'OPEN' AND d.status = 'SENT'
      GROUP BY d.insurer_id, d.user_id
    ), ins AS (
      INSERT INTO farm.insurer_alert_deliveries (alert_id, organization_id, unit_id, insurer_id, user_id, channel, purpose)
      SELECT a.alert_id, a.organization_id, p.unit_id, p.insurer_id, p.user_id, ch.channel, p_purpose
      FROM people p CROSS JOIN (VALUES ('MINIAPP'), ('WECHAT_OA')) AS ch(channel)
      ON CONFLICT (alert_id, user_id, channel, purpose) DO NOTHING
      RETURNING 1)
    SELECT count(*)::integer INTO n FROM ins;
    RETURN n;
  END IF;

  WITH people AS (
    SELECT DISTINCT m.insurer_id, m.user_id
    FROM farm.insurer_members m
    WHERE p_purpose IN ('OPEN', 'ESCALATE') AND m.status = 'ACTIVE'
      AND farm.insurer_alert_block_reason(m.insurer_id, m.user_id, a.unit_id) IS NULL
    UNION
    SELECT DISTINCT d.insurer_id, d.user_id
    FROM farm.insurer_alert_deliveries d
    WHERE p_purpose = 'RECOVER' AND d.alert_id = a.alert_id AND d.organization_id = a.organization_id
      AND d.purpose = 'OPEN' AND d.status = 'SENT'
  ), ins AS (
    INSERT INTO farm.insurer_alert_deliveries (alert_id, organization_id, unit_id, insurer_id, user_id, channel, purpose)
    SELECT a.alert_id, a.organization_id, a.unit_id, p.insurer_id, p.user_id, ch.channel, p_purpose
    FROM people p CROSS JOIN (VALUES ('MINIAPP'), ('WECHAT_OA')) AS ch(channel)
    ON CONFLICT (alert_id, user_id, channel, purpose) DO NOTHING
    RETURNING 1)
  SELECT count(*)::integer INTO n FROM ins;
  RETURN n;
END
$$;
ALTER FUNCTION farm.insurer_alert_enqueue(uuid, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_enqueue(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_enqueue(uuid, text) TO huahai_farm_runtime;

-- ── 保险提醒预约：076 原文，塘口路径一字不改，加基地天气预警的返回 ─────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_alert_reserve(
    p_delivery uuid, p_miniapp_appid text, p_oa_appid text, p_template_id text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  d farm.insurer_alert_deliveries%ROWTYPE;
  a farm.alerts%ROWTYPE;
  reason text;
  v_to text;
  credit farm.insurer_alert_subscriptions%ROWTYPE;
BEGIN
  IF farm.company() IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO d FROM farm.insurer_alert_deliveries x
  WHERE x.delivery_id = p_delivery AND x.organization_id = farm.company()
    AND (x.status = 'PENDING' OR (x.status = 'FAILED' AND x.attempts < 3 AND x.next_attempt_at <= now()))
  FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT * INTO a FROM farm.alerts x WHERE x.organization_id = d.organization_id AND x.alert_id = d.alert_id;

  reason := farm.insurer_alert_block_reason(d.insurer_id, d.user_id, d.unit_id);
  IF reason IS NULL AND d.purpose IN ('OPEN', 'ESCALATE') AND a.condition <> 'ACTIVE' THEN
    reason := 'ALERT_ENDED';
  END IF;
  -- 通道没配置（通知进程传 NULL）：记 NOT_CONFIGURED，不扣额度，以后不再取到
  IF reason IS NULL AND ((d.channel = 'WECHAT_OA' AND p_oa_appid IS NULL)
      OR (d.channel = 'MINIAPP' AND (p_miniapp_appid IS NULL OR p_template_id IS NULL))) THEN
    reason := 'NOT_CONFIGURED';
  END IF;
  IF reason IS NULL AND d.channel = 'WECHAT_OA' THEN
    SELECT b.external_id INTO v_to FROM farm.insurer_channel_bindings b
    WHERE b.user_id = d.user_id AND b.channel = 'WECHAT_OA' AND b.appid = p_oa_appid AND b.subscribed;
    IF v_to IS NULL THEN reason := 'NOT_BOUND'; END IF;
  ELSIF reason IS NULL AND d.channel = 'MINIAPP' THEN
    SELECT w.openid INTO v_to FROM farm.wechat_identities w
    WHERE w.user_id = d.user_id AND w.appid = p_miniapp_appid
    ORDER BY w.last_login_at DESC NULLS LAST, w.created_at DESC LIMIT 1;
    IF v_to IS NULL THEN
      reason := 'NOT_BOUND';
    ELSE
      SELECT * INTO credit FROM farm.insurer_alert_subscriptions s
      WHERE s.user_id = d.user_id AND s.appid = p_miniapp_appid AND s.template_id = p_template_id
        AND s.result = 'accept' AND s.available > 0
      ORDER BY s.created_at, s.grant_id LIMIT 1
      FOR UPDATE;
      IF NOT FOUND THEN
        reason := 'NO_CREDIT';
      ELSE
        UPDATE farm.insurer_alert_subscriptions s SET available = s.available - 1
        WHERE s.user_id = credit.user_id AND s.grant_id = credit.grant_id AND s.template_id = credit.template_id;
      END IF;
    END IF;
  END IF;

  IF reason IS NOT NULL THEN
    UPDATE farm.insurer_alert_deliveries x
    SET status = 'SKIPPED', reason_code = reason, next_attempt_at = NULL, updated_at = now()
    WHERE x.delivery_id = d.delivery_id;
    RETURN jsonb_build_object('skipped', reason);
  END IF;

  UPDATE farm.insurer_alert_deliveries x
  SET status = 'SENDING', attempts = x.attempts + 1, reason_code = NULL, next_attempt_at = NULL, updated_at = now(),
      credit_grant_id = CASE WHEN d.channel = 'MINIAPP' THEN credit.grant_id END,
      credit_template_id = CASE WHEN d.channel = 'MINIAPP' THEN credit.template_id END
  WHERE x.delivery_id = d.delivery_id;
  -- 100：基地天气预警不挂单元，不靠 alerts.unit_id 连单元：单元取发送记录里的 unit_id（资格复核和跳转用的那个），
  -- 基地取预警的 station_id；原有键照旧（unit_id 给发送记录的单元），只追加 kind、hazard
  IF a.kind = 'WEATHER' THEN
    RETURN jsonb_build_object(
      'channel', d.channel, 'purpose', d.purpose, 'to', v_to,
      'alert', (SELECT jsonb_build_object(
                  'alert_id', a.alert_id, 'unit_id', d.unit_id,
                  'organization_name', o.name, 'station_name', s.name, 'unit_name', u.name,
                  'metric_code', a.metric_code, 'severity', a.severity, 'last_value', a.last_value,
                  'opened_at', a.opened_at, 'critical_since', a.critical_since, 'recovered_at', a.recovered_at,
                  'kind', a.kind, 'hazard', a.hazard)
                FROM iot.stations s
                JOIN iot.organizations o ON o.organization_id = s.organization_id
                LEFT JOIN farm.production_units u ON u.unit_id = d.unit_id AND u.organization_id = a.organization_id
                WHERE s.station_id = a.station_id AND s.organization_id = a.organization_id));
  END IF;
  RETURN jsonb_build_object(
    'channel', d.channel, 'purpose', d.purpose, 'to', v_to,
    'alert', (SELECT jsonb_build_object(
                'alert_id', a.alert_id, 'unit_id', a.unit_id,
                'organization_name', o.name, 'station_name', s.name, 'unit_name', u.name,
                'metric_code', a.metric_code, 'severity', a.severity, 'last_value', a.last_value,
                'opened_at', a.opened_at, 'critical_since', a.critical_since, 'recovered_at', a.recovered_at)
              FROM farm.production_units u
              JOIN iot.stations s ON s.station_id = u.station_id
              JOIN iot.organizations o ON o.organization_id = u.organization_id
              WHERE u.unit_id = a.unit_id AND u.organization_id = a.organization_id));
END
$$;
ALTER FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_reserve(uuid, text, text, text) TO huahai_farm_runtime;

-- ── 任务公司范围：095 原文，只在 evaluate 一支加地块与气象站 ──────────────────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine',
  'ai-reports')
  OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 32
  OR (p_after_company IS NULL AND p_after_station IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 RETURN QUERY
 SELECT o.organization_id,w.station_id FROM iot.organizations o
 LEFT JOIN farm.alert_weather_sources w ON p_task='weather' AND w.organization_id=o.organization_id
  AND w.provider='TENCENT_LOCATION'
 WHERE o.status='ACTIVE'
 AND (EXISTS(SELECT 1 FROM farm.site_settings s WHERE s.organization_id=o.organization_id
             AND s.farm_enabled_at IS NOT NULL)
      OR EXISTS(SELECT 1 FROM farm.quality_report_jobs j WHERE j.organization_id=o.organization_id)
      OR EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id))
 AND (p_after_company IS NULL OR (o.organization_id,coalesce(w.station_id,'00000000-0000-0000-0000-000000000000'::uuid))
       >(p_after_company,coalesce(p_after_station,'00000000-0000-0000-0000-000000000000'::uuid)))
 AND CASE p_task
  WHEN 'weather' THEN w.station_id IS NOT NULL AND EXISTS(
   SELECT 1 FROM iot.stations s WHERE s.station_id=w.station_id AND s.organization_id=o.organization_id
     AND s.status='ACTIVE')
  WHEN 'quality-reports' THEN EXISTS(SELECT 1 FROM farm.quality_report_jobs j
    JOIN farm.quality_reports r USING(organization_id,report_id) WHERE j.organization_id=o.organization_id
    AND j.target_generation=r.expected_generation AND
     (j.status='PENDING' OR j.status IN('RUNNING','FAILED') AND j.lease_until<=clock_timestamp())
    AND NOT(r.report_type='BATCH' AND r.latest_version IS NULL AND EXISTS(
      SELECT 1 FROM iot.production_batches b WHERE b.batch_id=r.batch_id AND b.status='ACTIVE')))
  WHEN 'lab-documents' THEN EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id
    AND (j.status='PENDING' OR j.status='RUNNING' AND j.lease_until<=clock_timestamp())
    AND (j.preflight_retry_at IS NULL OR j.preflight_retry_at<=clock_timestamp()))
  WHEN 'notifications' THEN
    EXISTS(SELECT 1 FROM farm.alert_logs l WHERE l.organization_id=o.organization_id AND l.planned_at IS NULL)
    OR EXISTS(SELECT 1 FROM farm.alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='SENDING' OR (d.status='PENDING'
           AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=clock_timestamp()))))
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id
      AND a.condition='ACTIVE' AND a.severity='CRITICAL' AND a.handling='NONE'
      AND ((a.remind_count<3 AND coalesce(a.last_remind_at,a.opened_at)<=clock_timestamp()-interval '30 minutes')
        OR (a.notified_manager_at IS NULL
            AND coalesce(a.critical_since,a.opened_at)<=clock_timestamp()-interval '30 minutes')))
    -- 076：有到期的保险接收人发送记录（待发，或失败未满 3 次且到了重试时间），或超过 30 分钟的 SENDING 待收尾
    OR EXISTS(SELECT 1 FROM farm.insurer_alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='PENDING' OR (d.status='FAILED' AND d.attempts<3 AND d.next_attempt_at<=clock_timestamp())
        OR (d.status='SENDING' AND d.updated_at<=clock_timestamp()-interval '30 minutes')))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
    -- 100：有在用的地块（土壤预警），或有配了测点的气象站（基地天气预警）
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
      AND u.status='ACTIVE' AND u.unit_type='FIELD')
    OR EXISTS(SELECT 1 FROM farm.alert_weather_sources ws WHERE ws.organization_id=o.organization_id
      AND cardinality(ws.observed_point_ids)>0)
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  -- 095：AI 分析报告任务：这家公司有未收回、已填保险期的授权，或有可领的报告任务（授权失效后由任务进程收尾）
  WHEN 'ai-reports' THEN EXISTS(SELECT 1 FROM farm.insurer_grants g WHERE g.organization_id=o.organization_id
    AND g.status='ACTIVE' AND g.insured_from IS NOT NULL)
    OR EXISTS(SELECT 1 FROM farm.ai_report_jobs j WHERE j.organization_id=o.organization_id
      AND (j.status IN('PENDING','RUNNING')
        OR (j.status='FAILED' AND j.attempts<3 AND j.lease_until<=clock_timestamp())))
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

COMMIT;
