-- 服务号“被管理员解除”提示（U1）：管理员在后台替某人解除服务号绑定时记一行，本人在小程序“我的 / 通知方式”看到
-- “你的服务号提醒已被管理员解除（时间）”；本人重新绑定或自己解绑时删掉。只新建一张小表，不改已有表与数据，可重复执行。
-- 新建外键会在 iot.organizations、farm.business_users 上短暂取 SHARE ROW EXCLUSIVE：带 lock_timeout 执行，超时重跑。
-- 回退：sql/baseline/next/rollback/008_farm_oa_unbind_notice_down.sql
BEGIN;
CREATE TABLE IF NOT EXISTS farm.alert_channel_unbinds (
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    channel text NOT NULL CHECK (channel IN ('WECHAT_OA')),
    unbound_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    unbound_by uuid NOT NULL,
    PRIMARY KEY (organization_id, user_id, channel)
);
COMMENT ON TABLE farm.alert_channel_unbinds IS '预警渠道绑定被管理员解除的提示（本人重新绑定或自行解绑后删除）';
ALTER TABLE farm.alert_channel_unbinds OWNER TO huahai_owner;
ALTER TABLE farm.alert_channel_unbinds ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.alert_channel_unbinds FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.alert_channel_unbinds;
CREATE POLICY company_boundary ON farm.alert_channel_unbinds
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.alert_channel_unbinds FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON farm.alert_channel_unbinds TO huahai_farm_runtime;
COMMIT;
