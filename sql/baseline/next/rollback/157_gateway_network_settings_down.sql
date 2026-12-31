-- 回退 157：删联网设置、报告、记录三张表和它们的函数。盒子继续用自己已经存好的设置，不受影响；联网记录会一起删掉。
-- 有哪台盒子的设置还在路上（PENDING / FETCHED）时拒绝，并写明是哪台：盒子可能已经取走、正在试，删了就不知道结果。
-- 随机数表、收图账号、hello 表的索引是 121、149 的，这里不动。
-- 回退前先把农事接口、收图服务切回不依赖 157 的版本。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m157_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $guard$
DECLARE waiting text;
BEGIN
  IF NOT (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION '157 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（新表强制行级安全，看不全会误判）';
  END IF;
  IF to_regclass('farm.gateway_network_settings') IS NOT NULL THEN
    -- 锁住后再查，查完到删表之间不会有人存进新的
    LOCK TABLE farm.gateway_network_settings IN ACCESS EXCLUSIVE MODE;
    SELECT string_agg(format('%s（第 %s 版，%s）', g.node_id, n.version, n.status), '、' ORDER BY g.node_id) INTO waiting
    FROM farm.gateway_network_settings n JOIN iot.gateways g ON g.gateway_id = n.gateway_id
    WHERE n.status IN ('PENDING', 'FETCHED');
    IF waiting IS NOT NULL THEN
      RAISE EXCEPTION '157 回退被拒绝：还有盒子的联网设置在路上' USING ERRCODE = '55000',
        DETAIL = '盒子：' || waiting,
        HINT = '等盒子报完结果再回退。盒子长期离线、确认不要这一版时，先手工把那一行改成 EXPIRED 并清掉密文和 sealed_at。';
    END IF;
  END IF;
END $guard$;

DROP FUNCTION IF EXISTS farm.gateway_network_save(uuid, text, boolean, text, text, bytea, boolean, text);
DROP FUNCTION IF EXISTS farm.gateway_network_retry(uuid);
DROP FUNCTION IF EXISTS farm.gateway_network_view(uuid);
DROP FUNCTION IF EXISTS farm.gateway_network_purge();
DROP FUNCTION IF EXISTS farm.gateway_network_unreadable(uuid, integer);
DROP FUNCTION IF EXISTS farm.gateway_network_exchange(text, text, jsonb);
DROP FUNCTION IF EXISTS farm._gateway_network_event(uuid, uuid, text, jsonb, uuid);
DROP FUNCTION IF EXISTS farm._gateway_network_check(jsonb);
DROP FUNCTION IF EXISTS farm._gateway_network_is_int(jsonb, bigint, bigint);
DROP FUNCTION IF EXISTS farm._gateway_network_next_version(integer);
DROP FUNCTION IF EXISTS farm._gateway_network_enter(text, text);
DO $$
BEGIN
  -- 参数是表的行类型，表已经删掉时连 DROP FUNCTION IF EXISTS 也会报类型不存在
  IF to_regclass('farm.gateway_network_settings') IS NOT NULL THEN
    DROP FUNCTION IF EXISTS farm._gateway_network_can_retry(farm.gateway_network_settings);
  END IF;
END $$;

DROP TABLE IF EXISTS farm.gateway_network_events;
DROP TABLE IF EXISTS farm.gateway_network_reports;
DROP TABLE IF EXISTS farm.gateway_network_settings;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m157_contract) THEN
    RAISE EXCEPTION '157 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
