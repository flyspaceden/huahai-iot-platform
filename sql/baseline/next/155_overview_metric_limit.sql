-- 155：farm.overview_iot 一次能查的指标，从最多 12 项放宽到最多 100 项。
--
--   保险公司首页要知道每口塘最后一次收到数据的时间，得把指标目录（现在 57 项）全查一遍。一次最多 12 项就要查 5 次，
--   而每查一次都要把全公司的采集通道重新核对一遍，塘和盒子越多越慢。放宽后一次查完。
--   只改 farm.overview_iot_pre_collection_066(uuid[], uuid[], integer[]) 里的一个数字：farm.overview_iot 先调它核对范围。
--   取库里的原文，换掉这一处再重建。谁能看哪些塘、返回什么都不变；签名、属主、授权、search_path 不变。
--   工作台能选几项指标由接口自己限制（overview.OverviewSettings，最多 12 项），不变。
--   “提醒设置”页把全公司开启的指标一次查完，超过 12 种时原来整次被拒绝、每项都误报“没有收到可用数据”，执行后显示真实状态。
--   不建表、不改数据，和代码谁先谁后都行：没执行时首页照旧分批查。不用重启服务。和 154 互不依赖，谁先执行都行。
--
--   执行前核对现在的定义：只认核对过的原文，或本迁移已执行过的样子，别的一律拒绝、什么都不改。
--   不在历史投影函数指纹契约内，执行前后 farm._history_contract_ok() / _hash() 不变。可重复执行。
-- 回退：sql/baseline/next/rollback/155_overview_metric_limit_down.sql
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
    RAISE EXCEPTION '155 被拒绝：% 的属主或授权和核对过的不一致（%）', target, owner_and_acl
      USING ERRCODE = '55000';
  END IF;
  IF md5(definition) NOT IN ('7f735cef37b18709a592a08e5a308c3b',   -- 最多 12 项
                             'd1797d8b21d7164923bc1108b160a5f6') THEN  -- 最多 100 项
    RAISE EXCEPTION '155 被拒绝：% 的定义和核对过的不一致（%），先查清是谁改的', target, md5(definition)
      USING ERRCODE = '55000';
  END IF;
  EXECUTE replace(definition, 'cardinality(selected_metrics)>12', 'cardinality(selected_metrics)>100');
END $patch$;

DO $post$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p
                 WHERE p.oid = 'farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[])'::regprocedure
                   AND md5(pg_get_functiondef(p.oid)) = 'd1797d8b21d7164923bc1108b160a5f6'
                   AND p.proowner = 'huahai_farm_iot_read_owner'::regrole
                   AND p.proacl::text = '{huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}') THEN
    RAISE EXCEPTION '155 被拒绝：重建后的定义、属主或授权不对'; END IF;
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m155_contract) THEN
    RAISE EXCEPTION '155 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
