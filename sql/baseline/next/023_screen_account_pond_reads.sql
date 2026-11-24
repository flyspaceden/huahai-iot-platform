-- 办公室大屏幕账号读本基地塘口（2026-11-24，用户系统简化第六期验收 F1，记录见
-- docs/plans/USER_SYSTEM_PHASE6_ACCEPTANCE_20261124.md）：
--   大屏幕账号（022，iam.screen_accounts）不是人，没有 farm.business_users 行；大屏塘口接口原来要求一个关联的业务身份，
--   对它一律 403。本迁移给它一条窄的只读路径，不建假业务身份：
--   farm.current_screen_account_stations()   当前电脑会话（farm.admin_id，由运行时在核验电脑会话后写入，不从参数拿）
--                                            若是本公司（farm.company()）在用的大屏幕账号、且没有业务身份（farm.actor() 为空），
--                                            返回它在效的基地范围（iam.user_station_scopes）与本公司在用基地的交集；否则空数组。
--   farm.can_read_unit(uuid)                 CREATE OR REPLACE：原文逐字不变，只在末尾加一支
--                                            “没有业务身份 + 塘所在基地在上面的范围里”（标量子查询，每次判定只算一次范围）。大屏塘口的读函数
--                                            （screen_pond_current_channels / _telemetry / _legacy_* 等）都经它判定，
--                                            所以大屏幕账号只读到自己基地的塘，别的基地 / 别家公司一律 RESOURCE_NOT_FOUND。
--   农事侧权限（看不看读数 / 预警 / 设备）由 Python 按“只看大屏”职责算（同只看大屏的人），事务只读。
-- 新函数属主 huahai_admin_rpc_owner（能读 iam.screen_accounts），SECURITY DEFINER + search_path=pg_catalog + 全限定名
-- + REVOKE PUBLIC；EXECUTE 只授给 can_read_unit 现有的调用方（属主 huahai_farm_iot_read_owner、huahai_farm_runtime、
-- huahai_farm_water_read_owner），否则这些角色调 can_read_unit 会因缺执行权报错。不授 BYPASSRLS。
-- can_read_unit CREATE OR REPLACE 保留属主与授权。依赖 022。可重复执行。
-- 回退：sql/baseline/next/rollback/023_screen_account_pond_reads_down.sql
BEGIN;

CREATE OR REPLACE FUNCTION farm.current_screen_account_stations() RETURNS uuid[]
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce((
    SELECT pg_catalog.array_agg(DISTINCT s.station_id ORDER BY s.station_id)
    FROM iam.screen_accounts a
    JOIN iam.admin_users u ON u.user_id = a.admin_user_id
    JOIN iam.user_station_scopes s ON s.user_id = a.admin_user_id
    JOIN iot.stations st ON st.station_id = s.station_id AND st.organization_id = a.organization_id
    WHERE farm.actor() IS NULL
      AND a.admin_user_id = nullif(pg_catalog.current_setting('farm.admin_id', true), '')::uuid
      AND a.organization_id = farm.company()
      AND a.status = 'ACTIVE' AND u.status = 'ACTIVE' AND st.status = 'ACTIVE'
      AND s.valid_from <= now() AND (s.valid_until IS NULL OR s.valid_until > now())
  ), ARRAY[]::uuid[])
$$;
ALTER FUNCTION farm.current_screen_account_stations() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_screen_account_stations() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_screen_account_stations()
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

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

COMMIT;
