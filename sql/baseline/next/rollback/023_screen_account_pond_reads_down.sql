-- 回退 023_screen_account_pond_reads：farm.can_read_unit 还原为线上原文（去掉大屏幕账号那一支），删
-- farm.current_screen_account_stations()。不动任何数据；回退后大屏幕账号读塘口回到 403。可重复执行。
-- 须先回代码（新代码对大屏幕账号会调用 farm.current_screen_account_stations()）。
BEGIN;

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
    AND (s.station_id=u.station_id OR s.group_id=u.group_id OR s.unit_id=u.unit_id))))))
$$;

DROP FUNCTION IF EXISTS farm.current_screen_account_stations();

COMMIT;
