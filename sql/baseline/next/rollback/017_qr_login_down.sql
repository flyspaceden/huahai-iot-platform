-- 回退 017_qr_login：删扫码登录的函数与挑战表（未结束的扫码挑战随之作废；已签发的电脑会话不受影响）。可重复执行。
BEGIN;

DROP FUNCTION IF EXISTS farm.qr_login_cancel(text);
DROP FUNCTION IF EXISTS farm.qr_login_confirm(text);
DROP FUNCTION IF EXISTS farm.qr_login_scan(text);
DROP FUNCTION IF EXISTS iam.qr_login_live(text);
DROP FUNCTION IF EXISTS admin_rpc.qr_login_refuse(uuid, text);
DROP FUNCTION IF EXISTS admin_rpc.qr_login_consume(uuid, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.qr_login_poll(uuid, text);
DROP FUNCTION IF EXISTS admin_rpc.qr_login_create(text, text);
DROP FUNCTION IF EXISTS iam.qr_login_person_allowed(uuid);
DROP TABLE IF EXISTS iam.qr_login_challenges;

COMMIT;
