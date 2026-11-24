-- 回退 022_screen_accounts：删大屏幕账号的函数、触发器与 iam.screen_accounts 表，收回补充授权。
-- 已建的大屏幕电脑账号（iam.admin_users 行与角色 / 范围历史）按 015 / 020 回退的惯例保留不删，
-- 但先停用并退出全部电脑会话：回退后没有页面能管它们，不能让它们继续登录。可重复执行。
BEGIN;

DO $$
BEGIN
  IF pg_catalog.to_regclass('iam.screen_accounts') IS NOT NULL THEN
    UPDATE iam.admin_sessions s SET revoked_at = greatest(pg_catalog.clock_timestamp(), s.issued_at),
      revoke_reason = coalesce(s.revoke_reason, 'SCREEN_ACCOUNT_ROLLBACK')
    WHERE s.revoked_at IS NULL AND s.user_id IN (SELECT a.admin_user_id FROM iam.screen_accounts a);
    UPDATE iam.admin_session_tokens t SET revoked_at = greatest(pg_catalog.clock_timestamp(), t.issued_at)
    FROM iam.admin_sessions s
    WHERE s.session_id = t.session_id AND t.revoked_at IS NULL
      AND s.user_id IN (SELECT a.admin_user_id FROM iam.screen_accounts a);
    UPDATE iam.admin_users u SET status = 'DISABLED'
    WHERE u.status <> 'DISABLED' AND u.user_id IN (SELECT a.admin_user_id FROM iam.screen_accounts a);
  END IF;
END
$$;

DROP TRIGGER IF EXISTS screen_accounts_new_station ON iot.stations;
DROP FUNCTION IF EXISTS farm.screen_account_set_password(uuid, text);
DROP FUNCTION IF EXISTS farm.screen_account_update(uuid, text, text, uuid[], text);
DROP FUNCTION IF EXISTS farm.screen_account_create(text, text, text, text, uuid[]);
DROP FUNCTION IF EXISTS farm.screen_accounts_list();
DROP FUNCTION IF EXISTS iam.screen_accounts_new_station();
DROP FUNCTION IF EXISTS iam.screen_account_heal(iam.screen_accounts, uuid);
DROP FUNCTION IF EXISTS iam.screen_account_for_update(uuid, text, uuid[]);
DROP FUNCTION IF EXISTS iam.screen_account_actor_admin();
DROP FUNCTION IF EXISTS iam.screen_account_set_stations(uuid, uuid[], uuid);
DROP FUNCTION IF EXISTS iam.screen_account_scope_targets(text, uuid[], text, uuid[]);
DROP FUNCTION IF EXISTS iam.screen_account_manageable(iam.screen_accounts, text, uuid[]);
DROP FUNCTION IF EXISTS iam.screen_account_item(iam.screen_accounts);
DROP FUNCTION IF EXISTS iam.screen_account_stations(uuid);
DROP FUNCTION IF EXISTS farm.screen_account_authority();
DROP TABLE IF EXISTS iam.screen_accounts;
REVOKE INSERT (user_id, station_id, valid_from, granted_by) ON TABLE iam.user_station_scopes FROM huahai_admin_rpc_owner;

COMMIT;
