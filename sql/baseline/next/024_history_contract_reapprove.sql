-- 024：用户系统 010 / 023 有意改了 4 个权限函数，历史投影的函数指纹契约随之失配，
-- 索引进程自停（CONTRACT_MISMATCH）、趋势读取不可用。本迁移复核后重新批准这 4 个新指纹，
-- 并让契约哈希把新指纹映射回旧值，契约哈希不变 → 已建历史不重建（沿用生产已有的同类映射做法）。
-- 只在“恰好这 4 项失配、且新旧指纹都与复核值一致”时执行；契约已完好则只出 NOTICE。
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
DO $reapprove$
DECLARE
 expected_pairs constant text[][] := ARRAY[
  ['farm.can_read_unit(uuid)','4327e9aec5f25fc8b5d7ae79bd2bee23','fdbf62fee8e95e2250e68515e2652b14'],
  ['iam.company_full_access_active(uuid,uuid)','29f426269bd2d8a51d237d44abde8900','663df69e9f12d64335e8fe30ad648161'],
  ['iam.company_member_access_allowed(uuid,uuid)','6f4749d270d54488081a40c3c2d183d8','e396753dcb174d57731322673da88730'],
  ['iam.company_permission_owner_active(uuid,uuid)','5f99716230b4dee1898e53de0fab160d','564b40fe66d4d3d61e78e747b6604853']];
 hash_before text; hash_after text; mismatched text[]; i int; changed int; attributes jsonb; next_attributes jsonb;
BEGIN
 IF farm._history_contract_ok() THEN RAISE NOTICE '024: history contract already intact, nothing to do'; RETURN; END IF;
 IF (SELECT count(*) FROM farm.history_projection_contract) <> 90 THEN RAISE EXCEPTION '024 requires contract90'; END IF;
 SELECT array_agg(signature ORDER BY signature) INTO mismatched FROM farm.history_projection_contract
  WHERE farm._history_contract_entry_fingerprint(signature) IS DISTINCT FROM expected_fingerprint;
 IF mismatched IS DISTINCT FROM ARRAY['farm.can_read_unit(uuid)','iam.company_full_access_active(uuid,uuid)',
   'iam.company_member_access_allowed(uuid,uuid)','iam.company_permission_owner_active(uuid,uuid)'] THEN
  RAISE EXCEPTION '024: unexpected contract mismatch set %, separate review required', mismatched; END IF;
 FOR i IN 1..4 LOOP
  IF farm._history_contract_entry_fingerprint(expected_pairs[i][1]) <> expected_pairs[i][3] THEN
   RAISE EXCEPTION '024: % current fingerprint differs from reviewed value', expected_pairs[i][1]; END IF;
  UPDATE farm.history_projection_contract SET expected_fingerprint = expected_pairs[i][3]
   WHERE signature = expected_pairs[i][1] AND expected_fingerprint = expected_pairs[i][2];
  GET DIAGNOSTICS changed = ROW_COUNT;
  IF changed <> 1 THEN RAISE EXCEPTION '024: % expected row changed concurrently', expected_pairs[i][1]; END IF;
 END LOOP;
 -- 哈希函数先核对原文，再加 4 条“新指纹 → 旧值”映射（其余逐字不变）
 IF md5(pg_get_functiondef('farm._history_contract_hash()'::regprocedure)) IS NULL
    OR farm._history_contract_entry_fingerprint('farm._history_contract_hash()') <> '344f9d0e9476015c643d2ffd8fa64207' THEN
  RAISE EXCEPTION '024: _history_contract_hash baseline differs'; END IF;
 SELECT to_jsonb(p)-'prosrc' INTO attributes FROM pg_proc p WHERE oid='farm._history_contract_hash()'::regprocedure;
 hash_before := '39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1';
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
 SELECT to_jsonb(p)-'prosrc' INTO next_attributes FROM pg_proc p WHERE oid='farm._history_contract_hash()'::regprocedure;
 IF next_attributes IS DISTINCT FROM attributes THEN RAISE EXCEPTION '024: hash function owner/ACL/config changed'; END IF;
 UPDATE farm.history_projection_contract
  SET expected_fingerprint = farm._history_contract_entry_fingerprint('farm._history_contract_hash()')
  WHERE signature = 'farm._history_contract_hash()' AND expected_fingerprint = '344f9d0e9476015c643d2ffd8fa64207';
 GET DIAGNOSTICS changed = ROW_COUNT;
 IF changed <> 1 THEN RAISE EXCEPTION '024: hash self row changed concurrently'; END IF;
 hash_after := farm._history_contract_hash();
 IF hash_after <> hash_before THEN RAISE EXCEPTION '024: contract hash would change (% -> %), refusing (would force rebuild)', hash_before, hash_after; END IF;
 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION '024: contract still not intact'; END IF;
END $reapprove$;
COMMIT;
