-- 回退 008：删掉“被管理员解除”提示表（只丢提示，不影响绑定）。先把 API 切回不依赖 008 的 release。
BEGIN;
DROP TABLE IF EXISTS farm.alert_channel_unbinds;
COMMIT;
