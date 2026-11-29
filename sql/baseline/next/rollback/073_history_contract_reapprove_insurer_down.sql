-- 073 回退：恢复契约哈希函数为 024 写入的原文，can_read_unit 契约行改回 024 批准的 fdbf62fee8e95e2250e68515e2652b14，
-- 哈希函数自己那一行改为恢复后现算的指纹（同 024 执行时的算法）。须在回退 072 之前执行；
-- 回退后到 072 也回退之前，契约会再次失配（索引自停），属预期。
-- 契约表不完整（本机测试库是空表）时只出 NOTICE、什么都不做。可重复执行。
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
DO $down$
BEGIN
 IF (SELECT count(*) FROM farm.history_projection_contract) <> 90 THEN
  RAISE NOTICE '073 回退: history projection contract is not complete (expected contract90 on production), nothing to do';
  RETURN; END IF;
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
  WHEN signature='farm.can_read_unit(uuid)'
   AND expected_fingerprint='fdbf62fee8e95e2250e68515e2652b14'
   THEN '4327e9aec5f25fc8b5d7ae79bd2bee23'
  WHEN signature='iam.company_full_access_active(uuid,uuid)'
   AND expected_fingerprint='663df69e9f12d64335e8fe30ad648161'
   THEN '29f426269bd2d8a51d237d44abde8900'
  WHEN signature='iam.company_member_access_allowed(uuid,uuid)'
   AND expected_fingerprint='e396753dcb174d57731322673da88730'
   THEN '6f4749d270d54488081a40c3c2d183d8'
  WHEN signature='iam.company_permission_owner_active(uuid,uuid)'
   AND expected_fingerprint='564b40fe66d4d3d61e78e747b6604853'
   THEN '5f99716230b4dee1898e53de0fab160d'
  WHEN signature='farm._history_contract_hash()'
   THEN '709af381dc07b00fa4ae1cfc39b6285c'
  ELSE expected_fingerprint
 END,E'\n' ORDER BY signature),'UTF8'),'sha256'),'hex')
 FROM farm.history_projection_contract WHERE version='history-v1-149'
$function$$hash$;
 UPDATE farm.history_projection_contract SET expected_fingerprint = 'fdbf62fee8e95e2250e68515e2652b14'
  WHERE signature = 'farm.can_read_unit(uuid)';
 UPDATE farm.history_projection_contract
  SET expected_fingerprint = farm._history_contract_entry_fingerprint('farm._history_contract_hash()')
  WHERE signature = 'farm._history_contract_hash()';
END $down$;
COMMIT;
