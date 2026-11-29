-- 回退 072_insurer_read_access：farm.can_read_unit 还原为 023 的原文（去掉保险查看那一支，属主与授权不变），
-- 删 farm.insurer_can_read_unit(uuid)、farm.insurer_visible_units()、farm.current_insurer()。不动任何数据。
-- 回退顺序：须先回代码（新代码会调用这三个函数），并先执行 073 的回退
-- （sql/baseline/next/rollback/073_history_contract_reapprove_insurer_down.sql），再执行本脚本；
-- 回退后 can_read_unit 的指纹回到 024 批准的值，契约重新完好。
-- 若 072 之外还有函数引用这三个函数，本脚本拒绝执行。可重复执行（072 未执行时只把 can_read_unit 重写为同一原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE OR REPLACE FUNCTION farm.can_read_unit(target uuid) RETURNS boolean
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog'
    AS $$
 SELECT EXISTS(SELECT 1 FROM farm.production_units u
 JOIN iot.stations st ON st.station_id=u.station_id AND st.organization_id=u.organization_id
 JOIN iot.organizations o ON o.organization_id=u.organization_id
 LEFT JOIN farm.company_memberships m ON m.organization_id=u.organization_id AND m.user_id=farm.actor()
 WHERE u.unit_id=target AND u.organization_id=farm.company() AND st.status='ACTIVE' AND o.status='ACTIVE'
 AND (farm.current_actor_is_company_permission_owner() OR (m.status='ACTIVE'
  AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
   WHERE s.membership_id=m.membership_id AND s.organization_id=m.organization_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
    AND (s.station_id=u.station_id OR s.group_id=u.group_id OR s.unit_id=u.unit_id))))
  OR (farm.actor() IS NULL AND u.station_id = ANY ((SELECT farm.current_screen_account_stations())::uuid[]))))
$$;

-- 回退顺序守卫：072 之外的函数若还引用这三个函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname IN ('current_insurer', 'insurer_visible_units', 'insurer_can_read_unit'))
    AND (p.prosrc LIKE '%current_insurer()%' OR p.prosrc LIKE '%insurer_visible_units%'
         OR p.prosrc LIKE '%insurer_can_read_unit%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '072 回退被拒绝：这些函数仍依赖保险读取函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.insurer_can_read_unit(uuid);
DROP FUNCTION IF EXISTS farm.insurer_visible_units();
DROP FUNCTION IF EXISTS farm.current_insurer();

COMMIT;
