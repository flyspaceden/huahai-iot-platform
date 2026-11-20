-- 服务号绑定（默认关闭，WECHAT_OA_ENABLED 开启后才用）：绑定行补记 AppID 与关注状态。只加可空列，可重复执行。
-- openid 按服务号 AppID 区分，记下 AppID 才能在换服务号后不误发；关注状态在绑定时（以及发送遇“未关注”时）记录，查不到为空。
-- 令牌“只能用一次”复用 farm.command_receipts（个人范围、不可改），不新建表。
-- 回退：sql/baseline/next/rollback/007_farm_oa_binding_down.sql
BEGIN;
ALTER TABLE farm.alert_channel_bindings ADD COLUMN IF NOT EXISTS appid text;
ALTER TABLE farm.alert_channel_bindings ADD COLUMN IF NOT EXISTS subscribed boolean;
ALTER TABLE farm.alert_channel_bindings ADD COLUMN IF NOT EXISTS checked_at timestamptz;
ALTER TABLE farm.alert_channel_bindings DROP CONSTRAINT IF EXISTS alert_channel_bindings_appid_check;
ALTER TABLE farm.alert_channel_bindings ADD CONSTRAINT alert_channel_bindings_appid_check
    CHECK (appid IS NULL OR appid ~ '^wx[0-9a-f]{16}$');
COMMENT ON COLUMN farm.alert_channel_bindings.appid IS '服务号 AppID（openid 只在这个 AppID 下有效）';
COMMENT ON COLUMN farm.alert_channel_bindings.subscribed IS '是否关注服务号（绑定时查询；查不到为空）';
COMMIT;
