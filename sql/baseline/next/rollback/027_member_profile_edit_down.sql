-- 回退 027_member_profile_edit：删掉管理员改成员姓名 / 手机号的函数。已改过的姓名、手机号保留不动。可重复执行。
BEGIN;
DROP FUNCTION IF EXISTS farm.edit_member_profile(uuid, text, text);
COMMIT;
