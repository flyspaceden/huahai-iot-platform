-- 回退 020_login_records：删登录记录相关函数与登录记录表（记录随之删除；已退出的电脑会话不恢复；
-- 小程序设密码时建的成员影子账号与已设的密码保留，同 015 回退不删已建的影子账号）。可重复执行。
BEGIN;

DROP FUNCTION IF EXISTS farm.set_my_computer_password(text, text);
DROP FUNCTION IF EXISTS farm.sign_out_my_computers();
DROP FUNCTION IF EXISTS farm.my_login_records();
DROP FUNCTION IF EXISTS farm.my_login_alert_count();
DROP FUNCTION IF EXISTS admin_rpc.my_phone_masked(text);
DROP FUNCTION IF EXISTS admin_rpc.revoke_my_other_sessions(text);
DROP FUNCTION IF EXISTS admin_rpc.my_login_records(text);
DROP FUNCTION IF EXISTS admin_rpc.login_record_create(text, text, text, inet, text);
DROP FUNCTION IF EXISTS iam.login_record_member_account(uuid);
DROP FUNCTION IF EXISTS iam.login_record_revoke_sessions(uuid, uuid, text);
DROP FUNCTION IF EXISTS iam.login_record_items(uuid, uuid, boolean);
DROP FUNCTION IF EXISTS iam.login_record_current_session(text);
DROP FUNCTION IF EXISTS iam.login_ip_masked(inet);
DROP TABLE IF EXISTS iam.admin_login_records;

COMMIT;
