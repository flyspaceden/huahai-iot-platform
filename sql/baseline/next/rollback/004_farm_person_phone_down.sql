-- 回退 004：会删除已验证的手机号与验证码记录。
BEGIN;
DROP FUNCTION IF EXISTS farm.phone_in_use_by_other(text);
DROP FUNCTION IF EXISTS farm.phone_bind_recent_sends(text);
DROP TABLE IF EXISTS farm.phone_bind_challenges;
DROP INDEX IF EXISTS farm.business_users_phone_unique;
ALTER TABLE farm.business_users DROP COLUMN IF EXISTS phone_verified_at, DROP COLUMN IF EXISTS phone;
COMMIT;
