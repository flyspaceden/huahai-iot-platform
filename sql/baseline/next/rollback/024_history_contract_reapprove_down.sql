-- 024 回退：恢复契约哈希函数原文与 5 行原期望指纹。须在回退 023 / 010 之前执行；
-- 回退后到 023 / 010 也回退之前，契约会再次失配（索引自停），属预期。
BEGIN;
SET LOCAL lock_timeout='5s';
DO $down$
BEGIN
 EXECUTE $hash$CREATE OR REPLACE FUNCTION farm._history_contract_hash()
 RETURNS text
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm'
AS $function$
 SELECT encode(public.digest(convert_to(string_agg(signature||':'||
 CASE
  WHEN signature='farm.current_actor_is_company_permission_owner()'
   AND expected_fingerprint='a0779d4e15db1ce184a0534f7fc2c914'
   THEN '5db30fc61cc6b63c88c9502c7866596d'
  WHEN signature='farm._history_contract_hash()'
   THEN '709af381dc07b00fa4ae1cfc39b6285c'
  ELSE expected_fingerprint
 END,E'\n' ORDER BY signature),'UTF8'),'sha256'),'hex')
 FROM farm.history_projection_contract WHERE version='history-v1-149'
$function$$hash$;
 UPDATE farm.history_projection_contract c SET expected_fingerprint = v.old
 FROM (VALUES ('farm.can_read_unit(uuid)','4327e9aec5f25fc8b5d7ae79bd2bee23'),
  ('iam.company_full_access_active(uuid,uuid)','29f426269bd2d8a51d237d44abde8900'),
  ('iam.company_member_access_allowed(uuid,uuid)','6f4749d270d54488081a40c3c2d183d8'),
  ('iam.company_permission_owner_active(uuid,uuid)','5f99716230b4dee1898e53de0fab160d'),
  ('farm._history_contract_hash()','344f9d0e9476015c643d2ffd8fa64207')) v(sig, old)
 WHERE c.signature = v.sig;
END $down$;
COMMIT;
