-- 073：保险公司查看授权（计划 docs/plans/INSURER_ACCESS_PHASE1_PLAN_20261129.md Task 3）。
-- 072 有意改了 farm.can_read_unit（末尾加一支 OR farm.insurer_can_read_unit(u.unit_id)），历史投影的函数指纹契约
-- 随之失配，索引进程自停（CONTRACT_MISMATCH）、趋势读取不可用。本迁移复核后重新批准它的新指纹 X，
-- 并让契约哈希把 X 映射回旧值 4327e9aec5f25fc8b5d7ae79bd2bee23，契约哈希不变 → 已建历史不重建
-- （逐步照 024_history_contract_reapprove.sql）。
-- 只在“恰好 can_read_unit 这 1 项失配、且它当前指纹与复核值 X 一致”时执行；契约已完好则只出 NOTICE；
-- 契约表不完整（本机测试库是空表）时也只出 NOTICE、正常结束（同 026 的写法），所以本机执行它是空操作。
--
-- 新指纹 X = 8bc099a9557a88b46fb7f6e8a30b999c：2026-11-29 在本机测试库（基于提交 476c361，执行 070、072 后）
--   SELECT farm._history_function_fingerprint('farm.can_read_unit(uuid)') 算得；同一库执行 072 前该值为
--   fdbf62fee8e95e2250e68515e2652b14，与生产 024 批准的值一致。
--   X 依赖函数文本、属主、授权：X 必须在生产备份演练库上复核（执行 072 后再算一次），
--   与本机值不同时以演练库为准并更新本文件（两处：new_fp 常量与哈希函数里 can_read_unit 那一支的条件值）。
-- 哈希函数自己那一行的新期望值不写死，执行时用 farm._history_contract_entry_fingerprint 现算（同 024）。
-- 依赖 024（契约哈希函数现文与契约行）、072。可重复执行。
-- 回退：sql/baseline/next/rollback/073_history_contract_reapprove_insurer_down.sql
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
DO $reapprove$
DECLARE
 sig constant text := 'farm.can_read_unit(uuid)';
 old_fp constant text := 'fdbf62fee8e95e2250e68515e2652b14';
 new_fp constant text := '8bc099a9557a88b46fb7f6e8a30b999c';
 hash_sig constant text := 'farm._history_contract_hash()';
 hash_before text; hash_after text; hash_self_before text; mismatched text[]; changed int;
 attributes jsonb; next_attributes jsonb;
BEGIN
 IF (SELECT count(*) FROM farm.history_projection_contract) <> 90 THEN
  RAISE NOTICE '073: history projection contract is not complete (expected contract90 on production), nothing to do';
  RETURN; END IF;
 IF farm._history_contract_ok() THEN RAISE NOTICE '073: history contract already intact, nothing to do'; RETURN; END IF;
 SELECT array_agg(signature ORDER BY signature) INTO mismatched FROM farm.history_projection_contract
  WHERE farm._history_contract_entry_fingerprint(signature) IS DISTINCT FROM expected_fingerprint;
 IF mismatched IS DISTINCT FROM ARRAY[sig] THEN
  RAISE EXCEPTION '073: unexpected contract mismatch set %, separate review required', mismatched; END IF;
 IF farm._history_contract_entry_fingerprint(sig) <> new_fp THEN
  RAISE EXCEPTION '073: % current fingerprint differs from reviewed value', sig; END IF;
 -- 改契约行之前的契约哈希（024 之后生产应为 39d7…）
 hash_before := farm._history_contract_hash();
 IF hash_before <> '39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1' THEN
  RAISE EXCEPTION '073: contract hash before reapproval differs (%)', hash_before; END IF;
 UPDATE farm.history_projection_contract SET expected_fingerprint = new_fp
  WHERE signature = sig AND expected_fingerprint = old_fp;
 GET DIAGNOSTICS changed = ROW_COUNT;
 IF changed <> 1 THEN RAISE EXCEPTION '073: % expected row changed concurrently', sig; END IF;
 -- 哈希函数先核对现文（024 写入、契约行已批准的指纹），再把 can_read_unit 那一支的条件值换成新指纹（其余逐字不变）
 SELECT expected_fingerprint INTO hash_self_before FROM farm.history_projection_contract WHERE signature = hash_sig;
 IF md5(pg_get_functiondef(hash_sig::regprocedure)) IS NULL OR hash_self_before IS NULL
    OR farm._history_contract_entry_fingerprint(hash_sig) <> hash_self_before THEN
  RAISE EXCEPTION '073: _history_contract_hash baseline differs'; END IF;
 SELECT to_jsonb(p)-'prosrc' INTO attributes FROM pg_proc p WHERE oid=hash_sig::regprocedure;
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
   AND expected_fingerprint='8bc099a9557a88b46fb7f6e8a30b999c'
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
 SELECT to_jsonb(p)-'prosrc' INTO next_attributes FROM pg_proc p WHERE oid=hash_sig::regprocedure;
 IF next_attributes IS DISTINCT FROM attributes THEN RAISE EXCEPTION '073: hash function owner/ACL/config changed'; END IF;
 UPDATE farm.history_projection_contract
  SET expected_fingerprint = farm._history_contract_entry_fingerprint(hash_sig)
  WHERE signature = hash_sig AND expected_fingerprint = hash_self_before;
 GET DIAGNOSTICS changed = ROW_COUNT;
 IF changed <> 1 THEN RAISE EXCEPTION '073: hash self row changed concurrently'; END IF;
 hash_after := farm._history_contract_hash();
 IF hash_after <> hash_before THEN RAISE EXCEPTION '073: contract hash would change (% -> %), refusing (would force rebuild)', hash_before, hash_after; END IF;
 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION '073: contract still not intact'; END IF;
END $reapprove$;
COMMIT;
