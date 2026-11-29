-- 072：保险公司查看授权——保险人员读取函数与 farm.can_read_unit 的保险查看分支
--   （计划 docs/plans/INSURER_ACCESS_PHASE1_PLAN_20261129.md Task 3，设计 docs/plans/INSURER_ACCESS_DESIGN_20261128.md）。
--   “此刻生效”的授权 = 授权 status='ACTIVE' 且 valid_from <= now() < valid_until，并且保险公司 status='ACTIVE'；
--   授权展开到单元用 070 的 farm.insurer_grant_unit_rows（只含在用的单元、基地、水产养殖公司；“整个基地”跟随基地里当前的单元）。
--
--   新函数（属主 huahai_owner，SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，不授 BYPASSRLS）：
--   farm.current_insurer() RETURNS jsonb             当前 farm.actor() 是在用保险公司的在用人员（且该人 farm.business_users.status
--                                                    ='ACTIVE'，平台停用的人不算）时返回
--                                                    {insurer_id, name, insurer_member_id, alert_push}，否则 NULL。
--                                                    EXECUTE 只授 huahai_farm_runtime。
--   farm.insurer_visible_units() RETURNS jsonb       当前保险人员此刻能看的单元数组，每项 {organization_id, organization_name,
--                                                    station_id, station_name, unit_id, name, code, unit_type, categories,
--                                                    valid_until}；同一单元多条授权时种类取并集（按九类固定顺序）、valid_until
--                                                    取最晚（北京时间结束日 YYYY-MM-DD，含当天，同 070 的写法）；
--                                                    不是保险人员返回 []。EXECUTE 只授 huahai_farm_runtime。
--   farm.insurer_can_read_unit(target uuid) RETURNS boolean
--                                                    保险查看上下文能否读这个单元，下面三条全部满足才为真：
--                                                    1. 事务设置项 farm.insurer_id 不为空，记为 I（由运行时写入，不从参数拿）；
--                                                    2. I 是在用的保险公司，且 farm.insurer_grant_unit_rows(I) 里有此刻生效、
--                                                       unit_id = target 的行；
--                                                    3. 当前身份属于 I：farm.actor() 是 I 的在用人员，或
--                                                       farm.platform_super_admin = 'true'（平台预览）。
--                                                    （第 5 期加保险公司的大屏幕账号时只改第 3 条，不再改 can_read_unit。）
--                                                    EXECUTE 只授 can_read_unit 现有的调用方（同 023）：huahai_farm_iot_read_owner、
--                                                    huahai_farm_runtime、huahai_farm_water_read_owner。
--   farm.can_read_unit(uuid)                         CREATE OR REPLACE：以 023 的原文为底逐字保留，只在最外层那组 OR 的末尾
--                                                    （大屏幕账号那一支之后）加 OR farm.insurer_can_read_unit(u.unit_id)。
--                                                    外层“塘属于当前公司（farm.company()）、基地和公司在用”的条件不变。
--                                                    保留属主 huahai_farm_iot_read_owner 和现有授权，不新增任何 GRANT / REVOKE。
--   注意：can_read_unit 在历史投影函数指纹契约内，本迁移使它的指纹变化，生产上须紧接着执行 073 重新批准
--   （两者之间索引进程会因 CONTRACT_MISMATCH 自停，同 023 → 024）。
-- 依赖 023（can_read_unit 原文、farm.current_screen_account_stations）、070（保险公司表、farm.insurer_grant_unit_rows）。
-- 不改表结构、不改数据。可重复执行。回退：sql/baseline/next/rollback/072_insurer_read_access_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 当前保险人员 ─────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.current_insurer() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object('insurer_id', i.insurer_id, 'name', i.name,
                                       'insurer_member_id', m.insurer_member_id, 'alert_push', m.alert_push)
  FROM farm.insurer_members m
  JOIN farm.insurers i ON i.insurer_id = m.insurer_id
  JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.user_id = farm.actor() AND m.status = 'ACTIVE' AND i.status = 'ACTIVE' AND b.status = 'ACTIVE'
  ORDER BY m.insurer_member_id
  LIMIT 1
$$;
ALTER FUNCTION farm.current_insurer() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.current_insurer() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_insurer() TO huahai_farm_runtime;

-- ── 当前保险人员此刻能看的单元 ──────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_visible_units() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT (farm.current_insurer() ->> 'insurer_id')::uuid AS insurer_id
  ), live AS (
    SELECT r.* FROM me CROSS JOIN LATERAL farm.insurer_grant_unit_rows(me.insurer_id) r
    WHERE me.insurer_id IS NOT NULL AND r.valid_from <= now() AND now() < r.valid_until
  ), units AS (
    SELECT l.unit_id, l.organization_id, l.station_id, max(l.valid_until) AS valid_until,
      (SELECT pg_catalog.jsonb_agg(c.code ORDER BY c.ord)
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                         'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories))) AS categories
    FROM live l GROUP BY l.unit_id, l.organization_id, l.station_id
  )
  SELECT coalesce(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'organization_id', o.organization_id, 'organization_name', o.name,
      'station_id', s.station_id, 'station_name', s.name,
      'unit_id', u.unit_id, 'name', u.name, 'code', u.code, 'unit_type', u.unit_type,
      'categories', x.categories,
      'valid_until', pg_catalog.to_char((x.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1, 'YYYY-MM-DD'))
    ORDER BY o.name, o.organization_id, s.name, s.station_id, u.name, u.unit_id), '[]'::jsonb)
  FROM units x
  JOIN farm.production_units u ON u.unit_id = x.unit_id
  JOIN iot.stations s ON s.station_id = x.station_id
  JOIN iot.organizations o ON o.organization_id = x.organization_id
$$;
ALTER FUNCTION farm.insurer_visible_units() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_visible_units() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_visible_units() TO huahai_farm_runtime;

-- ── 保险查看上下文能否读这个单元 ──────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_can_read_unit(target uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (
    SELECT 1
    FROM farm.insurers i
    CROSS JOIN LATERAL farm.insurer_grant_unit_rows(i.insurer_id) r
    WHERE i.insurer_id = nullif(pg_catalog.current_setting('farm.insurer_id', true), '')::uuid
      AND i.status = 'ACTIVE'
      AND r.unit_id = target AND r.valid_from <= now() AND now() < r.valid_until
      AND (EXISTS (SELECT 1 FROM farm.insurer_members m
                   WHERE m.insurer_id = i.insurer_id AND m.user_id = farm.actor() AND m.status = 'ACTIVE')
           OR pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'))
$$;
ALTER FUNCTION farm.insurer_can_read_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_can_read_unit(uuid)
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

-- ── can_read_unit：023 原文 + 末尾一支保险查看 ────────────────────────────────────────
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
  OR (farm.actor() IS NULL AND u.station_id = ANY ((SELECT farm.current_screen_account_stations())::uuid[]))
  OR farm.insurer_can_read_unit(u.unit_id)))
$$;

COMMIT;
