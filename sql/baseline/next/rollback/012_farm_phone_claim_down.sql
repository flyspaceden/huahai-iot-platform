-- 回退 012_farm_phone_claim：恢复 004 版 farm.phone_in_use_by_other，删除两个新函数与认领记录表 farm.person_claim_events。
-- 不回退已发生的认领 / 换绑 / 合并数据（微信身份归属、成员关系、退役的空白记录与空壳均保留）。
BEGIN;
CREATE OR REPLACE FUNCTION farm.phone_in_use_by_other(target text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS(SELECT 1 FROM farm.business_users WHERE phone = target AND user_id <> farm.actor())
$$;
ALTER FUNCTION farm.phone_in_use_by_other(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_in_use_by_other(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_in_use_by_other(text) TO huahai_farm_runtime;

DROP FUNCTION IF EXISTS farm.claim_person_by_phone(text);
DROP FUNCTION IF EXISTS farm.phone_claim_outcome(text);
DROP TABLE IF EXISTS farm.person_claim_events;
COMMIT;
