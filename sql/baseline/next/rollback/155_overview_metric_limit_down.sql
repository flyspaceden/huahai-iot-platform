-- 回退 155：farm.overview_iot 一次能查的指标改回最多 12 项。
-- 不改数据，和代码谁先谁后都行：保险公司首页会自己退回分批查。不用重启服务。
-- 155 没执行过时重跑也只是原样再建一遍。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m155_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $patch$
DECLARE
  target constant regprocedure := 'farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[])'::regprocedure;
  definition text;
  owner_and_acl text;
BEGIN
  SELECT pg_get_functiondef(p.oid), p.proowner::regrole::text || ' ' || p.proacl::text INTO definition, owner_and_acl
  FROM pg_catalog.pg_proc p WHERE p.oid = target;
  IF owner_and_acl IS DISTINCT FROM
     'huahai_farm_iot_read_owner {huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}' THEN
    RAISE EXCEPTION '155 回退被拒绝：% 的属主或授权和核对过的不一致（%）', target, owner_and_acl
      USING ERRCODE = '55000';
  END IF;
  IF md5(definition) NOT IN ('7f735cef37b18709a592a08e5a308c3b',   -- 最多 12 项
                             'd1797d8b21d7164923bc1108b160a5f6') THEN  -- 最多 100 项
    RAISE EXCEPTION '155 回退被拒绝：% 的定义和核对过的不一致（%），先查清是谁改的', target, md5(definition)
      USING ERRCODE = '55000';
  END IF;
  EXECUTE replace(definition, 'cardinality(selected_metrics)>100', 'cardinality(selected_metrics)>12');
END $patch$;

DO $post$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p
                 WHERE p.oid = 'farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[])'::regprocedure
                   AND md5(pg_get_functiondef(p.oid)) = '7f735cef37b18709a592a08e5a308c3b'
                   AND p.proowner = 'huahai_farm_iot_read_owner'::regrole
                   AND p.proacl::text = '{huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}') THEN
    RAISE EXCEPTION '155 回退被拒绝：重建后的定义、属主或授权不对'; END IF;
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m155_contract) THEN
    RAISE EXCEPTION '155 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
