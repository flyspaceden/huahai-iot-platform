-- 回退 007：去掉绑定行的 AppID / 关注状态列（绑定本身保留）。先把 API 切回不依赖 007 的 release。
BEGIN;
ALTER TABLE farm.alert_channel_bindings DROP CONSTRAINT IF EXISTS alert_channel_bindings_appid_check;
ALTER TABLE farm.alert_channel_bindings DROP COLUMN IF EXISTS checked_at;
ALTER TABLE farm.alert_channel_bindings DROP COLUMN IF EXISTS subscribed;
ALTER TABLE farm.alert_channel_bindings DROP COLUMN IF EXISTS appid;
COMMIT;
