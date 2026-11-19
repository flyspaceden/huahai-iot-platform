-- 预警重做：新预警数据模型（提醒项 / 接收人 / 预警 / 处理记录 / 发送记录 / 渠道绑定 / 评价状态）。
-- 旧预警表（pond_alert_settings / pond_alert_events / pond_alert_outbox 等）冻结：本迁移只读取、不修改、不删除。
-- 可重复执行；回退：sql/baseline/next/rollback/005_farm_alerts_v2_down.sql
BEGIN;

-- 公司默认阈值：新塘开启提醒时预填。
CREATE TABLE IF NOT EXISTS farm.alert_defaults (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    metric_code integer NOT NULL,
    warn_low numeric, warn_high numeric, crit_low numeric, crit_high numeric,
    sustain_minutes integer NOT NULL CHECK (sustain_minutes BETWEEN 1 AND 1440),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    updated_by uuid,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (organization_id, metric_code),
    CHECK (warn_low IS NOT NULL OR warn_high IS NOT NULL),
    CHECK (warn_low IS NULL OR warn_high IS NULL OR warn_low < warn_high),
    CHECK (crit_low IS NULL OR warn_low IS NULL OR crit_low < warn_low),
    CHECK (crit_high IS NULL OR warn_high IS NULL OR crit_high > warn_high)
);
COMMENT ON TABLE farm.alert_defaults IS '公司级默认提醒阈值（预警线 warn / 严重线 crit，持续分钟数）';

-- 塘提醒项：某塘某指标的提醒。
CREATE TABLE IF NOT EXISTS farm.alert_items (
    item_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    metric_code integer NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    warn_low numeric, warn_high numeric, crit_low numeric, crit_high numeric,
    sustain_minutes integer NOT NULL CHECK (sustain_minutes BETWEEN 1 AND 1440),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    updated_by uuid,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (organization_id, unit_id, metric_code),
    CHECK (warn_low IS NOT NULL OR warn_high IS NOT NULL),
    CHECK (warn_low IS NULL OR warn_high IS NULL OR warn_low < warn_high),
    CHECK (crit_low IS NULL OR warn_low IS NULL OR crit_low < warn_low),
    CHECK (crit_high IS NULL OR warn_high IS NULL OR crit_high > warn_high)
);
COMMENT ON TABLE farm.alert_items IS '塘提醒项：某塘某指标的提醒线与持续时间';

-- 接收人（按塘）：负责人自动加入，也可手动添加。
CREATE TABLE IF NOT EXISTS farm.alert_recipients (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    source text NOT NULL CHECK (source IN ('RESPONSIBLE', 'MANUAL')),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (organization_id, unit_id, user_id)
);
COMMENT ON TABLE farm.alert_recipients IS '预警接收人（按塘）';

-- 预警：一件事，从发生到关闭。
CREATE TABLE IF NOT EXISTS farm.alerts (
    alert_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid,
    station_id uuid,
    kind text NOT NULL CHECK (kind IN ('WATER', 'DEVICE')),
    metric_code integer,
    severity text NOT NULL CHECK (severity IN ('WARNING', 'CRITICAL')),
    condition text NOT NULL DEFAULT 'ACTIVE' CHECK (condition IN ('ACTIVE', 'RECOVERED', 'CLOSED')),
    handling text NOT NULL DEFAULT 'NONE' CHECK (handling IN ('NONE', 'CLAIMED', 'HANDLED')),
    claimed_by uuid, claimed_at timestamptz,
    handled_by uuid, handled_at timestamptz,
    peak_value numeric, last_value numeric,
    threshold_text text,
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    recovered_at timestamptz,
    closed_reason text,
    gateway_id uuid,
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    notified_manager_at timestamptz,
    critical_since timestamptz,
    remind_count integer NOT NULL DEFAULT 0 CHECK (remind_count >= 0),
    last_remind_at timestamptz,
    note text,
    UNIQUE (organization_id, alert_id),
    CHECK (kind <> 'WATER' OR (unit_id IS NOT NULL AND metric_code IS NOT NULL)),
    CHECK (kind <> 'DEVICE' OR gateway_id IS NOT NULL)
);
-- 早期已建表的库补列（可重复执行）：变成严重级的时刻（开始即严重 = opened_at；升级 = 升级时刻），升级到管理者从这里计时。
ALTER TABLE farm.alerts ADD COLUMN IF NOT EXISTS critical_since timestamptz;
COMMENT ON TABLE farm.alerts IS '预警：状况 condition（进行中/已恢复/已关闭）与处理 handling（无/已认领/已处理）分开记';
-- 同塘同指标、同一网关同时只能有一条进行中的预警。
CREATE UNIQUE INDEX IF NOT EXISTS alerts_one_active_water ON farm.alerts(organization_id, unit_id, metric_code)
    WHERE condition = 'ACTIVE' AND kind = 'WATER';
CREATE UNIQUE INDEX IF NOT EXISTS alerts_one_active_device ON farm.alerts(organization_id, gateway_id)
    WHERE condition = 'ACTIVE' AND kind = 'DEVICE';
CREATE INDEX IF NOT EXISTS alerts_active_idx ON farm.alerts(organization_id, opened_at DESC) WHERE condition = 'ACTIVE';
CREATE INDEX IF NOT EXISTS alerts_unit_idx ON farm.alerts(organization_id, unit_id, opened_at DESC);

-- 处理记录 + 时间线（只增不改；planned_at 是通知规划器的消费标记）。
CREATE TABLE IF NOT EXISTS farm.alert_logs (
    log_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    alert_id uuid NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind text NOT NULL CHECK (kind IN ('OPENED', 'ESCALATED', 'NOTIFIED', 'NOTIFY_FAILED', 'CLAIMED', 'HANDLED',
                                       'NOTE', 'RECOVERED', 'CLOSED', 'RULE_CHANGED')),
    actor_id uuid,
    measures text[],
    note text,
    photo_ids uuid[],
    payload jsonb,
    planned_at timestamptz,
    FOREIGN KEY (organization_id, alert_id) REFERENCES farm.alerts(organization_id, alert_id)
);
COMMENT ON TABLE farm.alert_logs IS '预警处理记录与时间线，只增不改';
CREATE INDEX IF NOT EXISTS alert_logs_alert_idx ON farm.alert_logs(alert_id, at);
CREATE INDEX IF NOT EXISTS alert_logs_unplanned_idx ON farm.alert_logs(organization_id, at) WHERE planned_at IS NULL;

-- 每人每通道每次发送。
CREATE TABLE IF NOT EXISTS farm.alert_deliveries (
    delivery_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    alert_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    channel text NOT NULL CHECK (channel IN ('MINIAPP', 'WECHAT_OA', 'SMS')),
    purpose text NOT NULL CHECK (purpose IN ('OPEN', 'ESCALATE', 'REMIND', 'MANAGER', 'RECOVER', 'TEST')),
    seq integer NOT NULL DEFAULT 1 CHECK (seq >= 1),
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENDING', 'SENT', 'FAILED', 'SKIPPED')),
    reason text,
    reason_code text,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    provider_message_id text,
    next_attempt_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (alert_id, user_id, channel, purpose, seq),
    FOREIGN KEY (organization_id, alert_id) REFERENCES farm.alerts(organization_id, alert_id)
);
-- 早期已建表的库补列：reason 给人看（中文），reason_code 给程序判断（如 ALERT_ENDED = 发送前已取消）。
ALTER TABLE farm.alert_deliveries ADD COLUMN IF NOT EXISTS reason_code text;
COMMENT ON TABLE farm.alert_deliveries IS '预警发送记录：每人每通道每次';
CREATE INDEX IF NOT EXISTS alert_deliveries_due_idx ON farm.alert_deliveries(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS alert_deliveries_alert_idx ON farm.alert_deliveries(alert_id);

-- 服务号 openid 与人的绑定（本期只建表，绑定流程后续）。
CREATE TABLE IF NOT EXISTS farm.alert_channel_bindings (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    channel text NOT NULL CHECK (channel IN ('WECHAT_OA', 'SMS')),
    external_id text NOT NULL CHECK (length(external_id) BETWEEN 1 AND 200),
    bound_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (organization_id, user_id, channel),
    UNIQUE (organization_id, channel, external_id)
);
COMMENT ON TABLE farm.alert_channel_bindings IS '预警渠道绑定（服务号 openid / 短信号码 ↔ 人）';

-- “发送测试提醒”：发送前先落这一行（占频率名额 + 幂等），发送后补结果；本人只能看自己的。
CREATE TABLE IF NOT EXISTS farm.alert_test_sends (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    client_command_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'SENDING' CHECK (status IN ('SENDING', 'DONE')),
    results jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    PRIMARY KEY (organization_id, user_id, client_command_id)
);
CREATE INDEX IF NOT EXISTS alert_test_sends_recent_idx ON farm.alert_test_sends(organization_id, user_id, created_at DESC);
COMMENT ON TABLE farm.alert_test_sends IS '发送测试提醒记录（频率限制与幂等）；不含 openid/手机号';

-- 评价器每塘每指标的计时状态。
CREATE TABLE IF NOT EXISTS farm.alert_evaluation_state (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    metric_code integer NOT NULL,
    breach_level text NOT NULL DEFAULT 'NONE' CHECK (breach_level IN ('NONE', 'WARNING', 'CRITICAL')),
    breach_since timestamptz,
    normal_since timestamptz,
    crit_since timestamptz,
    noncrit_since timestamptz,
    last_observed_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (organization_id, unit_id, metric_code)
);
-- 早期已建表的库补列（可重复执行）。
ALTER TABLE farm.alert_evaluation_state ADD COLUMN IF NOT EXISTS crit_since timestamptz;
ALTER TABLE farm.alert_evaluation_state ADD COLUMN IF NOT EXISTS noncrit_since timestamptz;
COMMENT ON TABLE farm.alert_evaluation_state IS
    '预警评价器的计时状态：越过预警线起点 / 回到线内起点 / 越过严重线起点 / 离开严重线起点';

ALTER TABLE farm.alert_defaults OWNER TO huahai_owner;
ALTER TABLE farm.alert_defaults ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_defaults FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_defaults;
CREATE POLICY company_boundary ON farm.alert_defaults
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_defaults FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.alert_defaults TO huahai_farm_runtime;
ALTER TABLE farm.alert_items OWNER TO huahai_owner;
ALTER TABLE farm.alert_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_items FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_items;
CREATE POLICY company_boundary ON farm.alert_items
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_items FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON farm.alert_items TO huahai_farm_runtime;
ALTER TABLE farm.alert_recipients OWNER TO huahai_owner;
ALTER TABLE farm.alert_recipients ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_recipients FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_recipients;
CREATE POLICY company_boundary ON farm.alert_recipients
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_recipients FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON farm.alert_recipients TO huahai_farm_runtime;
ALTER TABLE farm.alerts OWNER TO huahai_owner;
ALTER TABLE farm.alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alerts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alerts;
CREATE POLICY company_boundary ON farm.alerts
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alerts FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.alerts TO huahai_farm_runtime;
ALTER TABLE farm.alert_logs OWNER TO huahai_owner;
ALTER TABLE farm.alert_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_logs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_logs;
CREATE POLICY company_boundary ON farm.alert_logs
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_logs FROM PUBLIC;
GRANT SELECT, INSERT ON farm.alert_logs TO huahai_farm_runtime;
ALTER TABLE farm.alert_deliveries OWNER TO huahai_owner;
ALTER TABLE farm.alert_deliveries ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_deliveries FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_deliveries;
CREATE POLICY company_boundary ON farm.alert_deliveries
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_deliveries FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.alert_deliveries TO huahai_farm_runtime;
ALTER TABLE farm.alert_channel_bindings OWNER TO huahai_owner;
ALTER TABLE farm.alert_channel_bindings ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_channel_bindings FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_channel_bindings;
CREATE POLICY company_boundary ON farm.alert_channel_bindings
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_channel_bindings FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON farm.alert_channel_bindings TO huahai_farm_runtime;
ALTER TABLE farm.alert_test_sends OWNER TO huahai_owner;
ALTER TABLE farm.alert_test_sends ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_test_sends FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_test_sends;
CREATE POLICY company_boundary ON farm.alert_test_sends
    USING (organization_id = farm.company() AND user_id = farm.actor())
    WITH CHECK (organization_id = farm.company() AND user_id = farm.actor());
REVOKE ALL ON farm.alert_test_sends FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.alert_test_sends TO huahai_farm_runtime;
ALTER TABLE farm.alert_evaluation_state OWNER TO huahai_owner;
ALTER TABLE farm.alert_evaluation_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_evaluation_state FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_evaluation_state;
CREATE POLICY company_boundary ON farm.alert_evaluation_state
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_evaluation_state FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON farm.alert_evaluation_state TO huahai_farm_runtime;
-- 处理记录只增不改；唯一允许改的是“已被通知规划器消费”的标记。
GRANT UPDATE (planned_at) ON farm.alert_logs TO huahai_farm_runtime;

-- 默认阈值（5 条）；已有则跳过。调用者身份执行（runtime 本来就能写本表）；给别的公司写直接报错。
CREATE OR REPLACE FUNCTION farm.alert_seed_defaults(org uuid)
RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path TO 'pg_catalog' AS $$
DECLARE n integer;
BEGIN
  IF org IS NULL OR org IS DISTINCT FROM farm.company() THEN
    RAISE EXCEPTION 'alert_seed_defaults: org must be the current company' USING ERRCODE = '42501';
  END IF;
  WITH ins AS (
    INSERT INTO farm.alert_defaults(organization_id, metric_code, warn_low, warn_high, crit_low, crit_high, sustain_minutes)
    SELECT org, v.metric_code, v.warn_low, v.warn_high, v.crit_low, v.crit_high, v.sustain_minutes
    FROM (VALUES
      (41206, 4::numeric,    NULL::numeric, 3::numeric,   NULL::numeric, 5),
      (41201, 15::numeric,   32::numeric,   12::numeric,  34::numeric,   15),
      (41202, 6.5::numeric,  9.0::numeric,  6.0::numeric, 9.5::numeric,  15),
      (41207, NULL::numeric, 0.5::numeric,  NULL::numeric, 1.0::numeric, 30),
      (41208, NULL::numeric, 0.2::numeric,  NULL::numeric, 0.5::numeric, 30)
    ) AS v(metric_code, warn_low, warn_high, crit_low, crit_high, sustain_minutes)
    ON CONFLICT (organization_id, metric_code) DO NOTHING
    RETURNING 1)
  SELECT count(*)::integer INTO n FROM ins;
  RETURN n;
END $$;
ALTER FUNCTION farm.alert_seed_defaults(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.alert_seed_defaults(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_seed_defaults(uuid) TO huahai_farm_runtime;

-- 公司“管理者”：本公司在职成员中持有 iot.alerts.configure 的人，加上公司最高负责人（与 alert_notification_candidates 同口径），不含公司的系统任务账号。
CREATE OR REPLACE FUNCTION farm.alert_company_managers()
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT m.user_id FROM farm.company_memberships m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE farm.company() IS NOT NULL AND m.organization_id = farm.company()
    AND m.status = 'ACTIVE' AND b.status = 'ACTIVE'
    AND EXISTS (SELECT 1 FROM iot.organizations o WHERE o.organization_id = m.organization_id AND o.status = 'ACTIVE')
    AND NOT EXISTS (SELECT 1 FROM farm.runtime_task_actors t WHERE t.organization_id = m.organization_id
                    AND (t.membership_id = m.membership_id OR t.actor_id = m.user_id))
    AND EXISTS (SELECT 1 FROM farm.member_permission_overrides p
                WHERE p.organization_id = m.organization_id AND p.membership_id = m.membership_id
                  AND p.permission_code = 'iot.alerts.configure' AND p.allowed)
  UNION
  SELECT b.user_id FROM farm.business_users b
  WHERE farm.company() IS NOT NULL AND b.status = 'ACTIVE'
    AND farm.business_user_is_company_permission_owner(b.user_id, farm.company())
$$;
ALTER FUNCTION farm.alert_company_managers() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.alert_company_managers() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_company_managers() TO huahai_farm_runtime;

-- 小程序订阅剩余次数（只返回计数，不返回 openid/授权明细）。订阅表行级隔离只许本人读，
-- 提醒设置页要给有配置权的人看接收人的剩余次数，所以用定义者权限计数；调用方须在应用层先核验 iot.alerts.configure。
-- 只统计本公司在职成员；口径与 alert_notifications.count_grants 一致（被拒收/封禁后的授权失效）。app/template 为 NULL 表示不限。
CREATE OR REPLACE FUNCTION farm.alert_subscription_remaining(user_ids uuid[], app text, template text)
RETURNS TABLE(user_id uuid, remaining integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT s.user_id, count(*)::integer FROM farm.pond_alert_subscriptions s
  WHERE farm.company() IS NOT NULL AND s.organization_id = farm.company()
    AND (EXISTS (SELECT 1 FROM farm.company_memberships c WHERE c.organization_id = farm.company()
                 AND c.user_id = farm.actor() AND c.status = 'ACTIVE')
         OR farm.business_user_is_company_permission_owner(farm.actor(), farm.company()))
    AND s.user_id = ANY(user_ids)
    AND (app IS NULL OR s.appid = app) AND (template IS NULL OR s.template_id = template)
    AND s.available AND s.result = 'accept'
    AND EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.organization_id = farm.company()
                AND m.user_id = s.user_id AND m.status = 'ACTIVE')
    AND NOT EXISTS (SELECT 1 FROM farm.pond_alert_subscriptions r WHERE r.organization_id = s.organization_id
                    AND r.user_id = s.user_id AND r.appid = s.appid AND r.template_id = s.template_id
                    AND r.result IN ('reject', 'ban') AND r.created_at >= s.created_at)
  GROUP BY s.user_id
$$;
ALTER FUNCTION farm.alert_subscription_remaining(uuid[], text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.alert_subscription_remaining(uuid[], text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_subscription_remaining(uuid[], text, text) TO huahai_farm_runtime;

-- 养殖质量与追溯报告的“期间预警清单”读 farm.alerts：预警新开、状态/处理/归属变化时，登记与之重叠的报告重新生成。
-- 沿用既有机制 farm.queue_quality_report（只登记轻量任务、合并未领取任务）；以调用者身份执行（评价器/认领/处理都在本公司事务内）。
-- 只在会改变报告内容的变化上触发：评价器每轮刷新 last_value/peak_value 不触发，免得每 30 秒重做全部报告。
CREATE OR REPLACE FUNCTION farm.invalidate_quality_alerts() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path TO 'pg_catalog' AS $$
DECLARE r record; old_unit uuid;
BEGIN
  IF NEW.organization_id IS DISTINCT FROM farm.company() THEN RETURN NEW; END IF;
  IF TG_OP = 'UPDATE' THEN old_unit := OLD.unit_id; END IF;  -- 设备预警改挂到另一口塘时，原塘的报告也要重做
  IF NEW.unit_id IS NULL AND old_unit IS NULL THEN RETURN NEW; END IF;
  FOR r IN SELECT report_id FROM farm.quality_reports
           WHERE organization_id = NEW.organization_id
             AND (NEW.unit_id = ANY(unit_ids) OR old_unit = ANY(unit_ids))
             AND time_from <= coalesce(NEW.recovered_at, now() + interval '1 day') AND time_to > NEW.opened_at
           ORDER BY report_id LOOP
    PERFORM farm.queue_quality_report(r.report_id, '预警发生变化');
  END LOOP;
  RETURN NEW;
END $$;
ALTER FUNCTION farm.invalidate_quality_alerts() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.invalidate_quality_alerts() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.invalidate_quality_alerts() TO huahai_farm_runtime;
DROP TRIGGER IF EXISTS quality_report_alert_insert ON farm.alerts;
CREATE TRIGGER quality_report_alert_insert AFTER INSERT ON farm.alerts
    FOR EACH ROW EXECUTE FUNCTION farm.invalidate_quality_alerts();
DROP TRIGGER IF EXISTS quality_report_alert_update ON farm.alerts;
CREATE TRIGGER quality_report_alert_update AFTER UPDATE ON farm.alerts
    FOR EACH ROW WHEN ((OLD.condition, OLD.severity, OLD.handling, OLD.handled_by, OLD.handled_at, OLD.unit_id,
                        OLD.recovered_at, OLD.closed_reason, OLD.threshold_text)
                       IS DISTINCT FROM (NEW.condition, NEW.severity, NEW.handling, NEW.handled_by, NEW.handled_at,
                                         NEW.unit_id, NEW.recovered_at, NEW.closed_reason, NEW.threshold_text))
    EXECUTE FUNCTION farm.invalidate_quality_alerts();

-- 评价器心跳：每轮评价成功提交时记一次（失败回滚则不记），大屏/总览据此判断评价器是否停摆。
-- interval_seconds 是同一公司两次评价的实际间隔（--all-companies 时 = 走完一整遍公司的用时 + 配置间隔，单公司时 = 配置间隔）；
-- 超过 3 倍间隔没有心跳即视为停摆。某一轮尝试的塘全部失败时不记心跳。
CREATE TABLE IF NOT EXISTS farm.alert_evaluator_heartbeat (
    organization_id uuid PRIMARY KEY REFERENCES iot.organizations(organization_id),
    last_evaluated_at timestamptz NOT NULL,
    interval_seconds integer NOT NULL DEFAULT 30 CHECK (interval_seconds BETWEEN 1 AND 3600),
    units integer NOT NULL DEFAULT 0
);
COMMENT ON TABLE farm.alert_evaluator_heartbeat IS '预警评价器每公司最近一次成功评价的时间';
ALTER TABLE farm.alert_evaluator_heartbeat OWNER TO huahai_owner;
ALTER TABLE farm.alert_evaluator_heartbeat ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_evaluator_heartbeat FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_evaluator_heartbeat;
CREATE POLICY company_boundary ON farm.alert_evaluator_heartbeat
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_evaluator_heartbeat FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.alert_evaluator_heartbeat TO huahai_farm_runtime;

-- 运行任务的公司范围：notifications 原先只看旧 pond_alert_outbox（旧引擎停用后永远为空，通知任务不会处理任何公司）。
-- 现在：有尚未规划的处理记录、到期/待发的发送行、或还需要提醒/升级的严重预警的公司。
-- evaluate：有进行中的塘，或已开启提醒项（非塘单元也可能有），或有进行中的预警（评价器要负责关闭）。
-- 其余分支与 154 完全一致；属主/SECURITY DEFINER/search_path 不变。回退脚本恢复 154 的原函数体。
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather')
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
      AND (a.remind_count<3 OR a.notified_manager_at IS NULL))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

-- 数据迁移：每个已有公司补默认值；把旧塘规则（base_rules，缺省取 rules）里启用的转成提醒项。
-- 旧规则 lower→预警下限、upper→预警上限；严重线取默认（仅在比预警线更严时保留）；持续时间 = 秒数向上取整成分钟（至少 1）。
-- 持续时间上限取 240 分钟：旧规则最多允许 86400 秒，但新接口与两端界面只接受 1–240 分钟，
-- 超过的若原样迁入，用户再保存这口塘会被拒绝；所以迁移时直接截到 240（表约束仍是 1–1440，回退脚本不受影响）。
DO $$
DECLARE org uuid;
BEGIN
  FOR org IN SELECT organization_id FROM iot.organizations LOOP
    PERFORM set_config('farm.organization_id', org::text, true);
    PERFORM farm.alert_seed_defaults(org);
    INSERT INTO farm.alert_items(organization_id, unit_id, metric_code, enabled, warn_low, warn_high,
                                 crit_low, crit_high, sustain_minutes, updated_by)
    SELECT DISTINCT ON (r.unit_id, r.metric_code)
           r.organization_id, r.unit_id, r.metric_code, true, r.lower, r.upper,
           CASE WHEN r.lower IS NOT NULL AND d.crit_low < r.lower THEN d.crit_low END,
           CASE WHEN r.upper IS NOT NULL AND d.crit_high > r.upper THEN d.crit_high END,
           greatest(1, least(240, ceil(coalesce(r.sustain_seconds, 0) / 60.0)::integer)),
           r.updated_by
    FROM (
      SELECT s.organization_id, s.unit_id, s.updated_by,
             (x.rule ->> 'metric_code')::integer AS metric_code,
             (x.rule ->> 'lower')::numeric AS lower, (x.rule ->> 'upper')::numeric AS upper,
             (x.rule ->> 'sustain_seconds')::numeric AS sustain_seconds,
             x.rule ->> 'severity' AS severity
      FROM farm.pond_alert_settings s
      CROSS JOIN LATERAL jsonb_array_elements(coalesce(s.base_rules, s.rules)) AS x(rule)
      WHERE s.organization_id = org
        AND coalesce((x.rule ->> 'enabled')::boolean, true)
        AND (x.rule ->> 'lower' IS NOT NULL OR x.rule ->> 'upper' IS NOT NULL)
    ) r
    LEFT JOIN farm.alert_defaults d ON d.organization_id = r.organization_id AND d.metric_code = r.metric_code
    ORDER BY r.unit_id, r.metric_code, (r.severity = 'WARNING') DESC
    ON CONFLICT (organization_id, unit_id, metric_code) DO NOTHING;
  END LOOP;
  PERFORM set_config('farm.organization_id', '', true);
END $$;

COMMIT;
