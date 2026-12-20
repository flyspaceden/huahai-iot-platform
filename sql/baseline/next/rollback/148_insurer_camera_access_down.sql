-- 回退 148_insurer_camera_access：删 admin_rpc.insurer_camera_access_set 和两张表
-- farm.insurer_camera_access_events、farm.insurer_camera_access；admin_rpc.insurer_json、insurer_grant_save、
-- insurer_unit_matrix 与 farm.insurer_visible_units、insurer_preview、insurer_display_view 恢复 147 时的定义
-- （分别取自 077、070、070、072、075、077）；种类 CHECK 去掉 CAMERA。
-- 注意：先把各授权种类里的 CAMERA 去掉（不改授权版本号），否则改回 CHECK 会失败；总开关状态与修改记录随表删除
-- （审计日志 iot.audit_logs 保留）。再执行 148 后所有保险公司回到没开通、授权里都不带 CAMERA。
-- 拒绝执行：148 之外还有函数引用这两张表（更晚的迁移，比如保险公司读相机照片的路由）→ 先回退它们。
-- 回退顺序：先回代码（后台总开关、保险读相机照片），再执行本脚本。可重复执行（148 未执行时只重写同样的定义）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m148_down_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND p.prosrc LIKE '%insurer_camera_access%'
    AND p.oid::regprocedure::text NOT IN (
      'admin_rpc.insurer_camera_access_set(uuid,boolean,bigint,text,jsonb)', 'admin_rpc.insurer_json(uuid)',
      'farm.insurer_visible_units()', 'farm.insurer_preview(uuid)', 'farm.insurer_display_view()');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '148 回退被拒绝：这些函数还引用摄像头照片总开关：%，先回退它们', dependent USING ERRCODE = '55000';
  END IF;
END
$$;

-- 授权里的 CAMERA 先去掉，再改回 CHECK
UPDATE farm.insurer_grants g SET categories = array_remove(g.categories, 'CAMERA')
WHERE 'CAMERA' = ANY (g.categories);
ALTER TABLE farm.insurer_grants DROP CONSTRAINT IF EXISTS insurer_grants_categories_check;
ALTER TABLE farm.insurer_grants ADD CONSTRAINT insurer_grants_categories_check CHECK (
  categories <@ ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                      'WEATHER']::text[]
  AND 'PROFILE' = ANY (categories));

-- 先恢复读这两张表的函数，再删函数和表
CREATE OR REPLACE FUNCTION admin_rpc.insurer_json(p_insurer uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'insurer_id', i.insurer_id, 'name', i.name, 'status', i.status, 'note', i.note, 'version', i.version,
    'member_count', (SELECT count(*) FROM farm.insurer_members m
                     WHERE m.insurer_id = i.insurer_id AND m.status = 'ACTIVE'),
    'grant_count', (SELECT count(*) FROM farm.insurer_grants g
                    WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()),
    'unit_count', (SELECT count(DISTINCT r.unit_id) FROM farm.insurer_grant_unit_rows(i.insurer_id) r
                   WHERE r.valid_until > now()),
    'next_expiry', (SELECT to_char(min((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1), 'YYYY-MM-DD')
                    FROM farm.insurer_grants g
                    WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()),
    -- 077：与 next_expiry 同一条授权；算法同 Grant.expires_in_days（结束日 − 今天，北京时间）
    'next_expiry_in_days', (SELECT min((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1)
                                   - (now() AT TIME ZONE 'Asia/Shanghai')::date
                            FROM farm.insurer_grants g
                            WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()))
  FROM farm.insurers i WHERE i.insurer_id = p_insurer
$$;
ALTER FUNCTION admin_rpc.insurer_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_json(uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_save(
    p_insurer_id uuid, p_grant_id uuid, p_body jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  all_codes constant text[] := ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS',
                                     'DOCUMENTS', 'WEATHER'];
  key_hash character(64);
  cached jsonb;
  v_org uuid;
  v_mode text;
  v_stations uuid[];
  v_units uuid[];
  v_input text[];
  v_categories text[];
  v_from date;
  v_until date;
  v_note text;
  item farm.insurer_grants%ROWTYPE;
  grant_id_value uuid := p_grant_id;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_insurer_id IS NULL OR jsonb_typeof(p_body) IS DISTINCT FROM 'object'
     OR jsonb_typeof(p_body -> 'scope') IS DISTINCT FROM 'object'
     OR jsonb_typeof(p_body -> 'categories') IS DISTINCT FROM 'array'
     OR coalesce(p_body ->> 'valid_from', '') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
     OR coalesce(p_body ->> 'valid_until', '') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
     OR jsonb_typeof(p_body -> 'note') NOT IN ('string', 'null')
     OR (p_grant_id IS NOT NULL AND p_expected_version IS NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  BEGIN
    v_org := (p_body ->> 'organization_id')::uuid;
    v_mode := p_body #>> '{scope,mode}';
    v_stations := ARRAY(SELECT DISTINCT x::uuid FROM jsonb_array_elements_text(
      coalesce(nullif(p_body #> '{scope,station_ids}', 'null'::jsonb), '[]'::jsonb)) x);
    v_units := ARRAY(SELECT DISTINCT x::uuid FROM jsonb_array_elements_text(
      coalesce(nullif(p_body #> '{scope,unit_ids}', 'null'::jsonb), '[]'::jsonb)) x);
    v_input := ARRAY(SELECT x FROM jsonb_array_elements_text(p_body -> 'categories') x);
    v_from := (p_body ->> 'valid_from')::date;
    v_until := (p_body ->> 'valid_until')::date;
  EXCEPTION WHEN invalid_text_representation OR invalid_datetime_format OR datetime_field_overflow
                 OR invalid_parameter_value THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END;
  v_note := nullif(btrim(coalesce(p_body ->> 'note', '')), '');
  IF v_org IS NULL OR v_mode IS NULL OR v_mode NOT IN ('STATIONS', 'UNITS') OR v_until < v_from
     OR NOT (v_input <@ all_codes) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 种类自动补上 PROFILE，按固定顺序存
  v_categories := ARRAY(SELECT c.code FROM unnest(all_codes) WITH ORDINALITY AS c(code, ord)
                        WHERE c.code = 'PROFILE' OR c.code = ANY (v_input) ORDER BY c.ord);
  IF v_mode = 'STATIONS' THEN v_units := ARRAY[]::uuid[]; ELSE v_stations := ARRAY[]::uuid[]; END IF;

  key_hash := admin_rpc.insurer_command_key('insurer.grant.save', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.grant.save', key_hash,
    encode(public.digest(jsonb_build_object('insurer_id', p_insurer_id, 'grant_id', p_grant_id,
      'organization_id', v_org, 'mode', v_mode,
      'station_ids', (SELECT to_jsonb(array_agg(s ORDER BY s)) FROM unnest(v_stations) s),
      'unit_ids', (SELECT to_jsonb(array_agg(u ORDER BY u)) FROM unnest(v_units) u),
      'categories', to_jsonb(v_categories), 'valid_from', v_from, 'valid_until', v_until, 'note', v_note,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  IF p_grant_id IS NOT NULL THEN
    SELECT * INTO item FROM farm.insurer_grants g
    WHERE g.grant_id = p_grant_id AND g.insurer_id = p_insurer_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF item.status = 'REVOKED' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
    IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  END IF;

  -- 公司必须在用且是水产养殖类型
  IF NOT EXISTS (SELECT 1 FROM iot.organizations o
                 WHERE o.organization_id = v_org AND o.status = 'ACTIVE' AND o.business_type = 'AQUACULTURE') THEN
    RAISE EXCEPTION 'HUAI_REASON:COMPANY_NOT_GRANTABLE';
  END IF;
  -- 选的基地 / 单元必须属于这家公司；至少选一个。新加进来的必须在用（单元所在基地也须在用）；
  -- 修改时原本就在这条授权里的允许原样保留（即使现在停用）：设计 §7“塘停用期间看不到，重新启用后恢复”，
  -- 停用期间读取侧 farm.insurer_grant_unit_rows 本来就滤掉它。新建时 p_grant_id 为空，下面的 EXISTS 恒为假。
  IF v_mode = 'STATIONS' THEN
    IF cardinality(v_stations) = 0 OR (
         SELECT count(*) FROM iot.stations s
         WHERE s.station_id = ANY (v_stations) AND s.organization_id = v_org
           AND (s.status = 'ACTIVE'
                OR EXISTS (SELECT 1 FROM farm.insurer_grant_stations gs
                           WHERE gs.grant_id = p_grant_id AND gs.station_id = s.station_id)))
       <> cardinality(v_stations) THEN
      RAISE EXCEPTION 'HUAI_REASON:GRANT_SCOPE_INVALID';
    END IF;
  ELSIF cardinality(v_units) = 0 OR (
         SELECT count(*) FROM farm.production_units u
         JOIN iot.stations s ON s.station_id = u.station_id AND s.organization_id = v_org
         WHERE u.unit_id = ANY (v_units) AND u.organization_id = v_org
           AND ((u.status = 'ACTIVE' AND s.status = 'ACTIVE')
                OR EXISTS (SELECT 1 FROM farm.insurer_grant_units gu
                           WHERE gu.grant_id = p_grant_id AND gu.unit_id = u.unit_id)))
       <> cardinality(v_units) THEN
    RAISE EXCEPTION 'HUAI_REASON:GRANT_SCOPE_INVALID';
  END IF;

  IF p_grant_id IS NULL THEN
    INSERT INTO farm.insurer_grants(insurer_id, organization_id, scope_mode, categories, valid_from, valid_until,
      note, created_by, updated_by)
    VALUES (p_insurer_id, v_org, v_mode, v_categories,
      v_from::timestamp AT TIME ZONE 'Asia/Shanghai', (v_until + 1)::timestamp AT TIME ZONE 'Asia/Shanghai',
      v_note, actor, actor)
    RETURNING grant_id INTO grant_id_value;
  ELSE
    before_value := admin_rpc.insurer_grant_json(p_grant_id);
    UPDATE farm.insurer_grants g
    SET organization_id = v_org, scope_mode = v_mode, categories = v_categories,
        valid_from = v_from::timestamp AT TIME ZONE 'Asia/Shanghai',
        valid_until = (v_until + 1)::timestamp AT TIME ZONE 'Asia/Shanghai',
        note = v_note, version = g.version + 1, updated_by = actor, updated_at = now()
    WHERE g.grant_id = p_grant_id;
    DELETE FROM farm.insurer_grant_stations gs WHERE gs.grant_id = p_grant_id;
    DELETE FROM farm.insurer_grant_units gu WHERE gu.grant_id = p_grant_id;
  END IF;
  INSERT INTO farm.insurer_grant_stations(grant_id, station_id) SELECT grant_id_value, s FROM unnest(v_stations) s;
  INSERT INTO farm.insurer_grant_units(grant_id, unit_id) SELECT grant_id_value, u FROM unnest(v_units) u;

  result := admin_rpc.insurer_grant_json(grant_id_value);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.grant.save', key_hash, command_value, 'insurer_grant',
    grant_id_value, v_org, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.grant.save', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_grant_save(uuid, uuid, jsonb, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_grant_save(uuid, uuid, jsonb, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_grant_save(uuid, uuid, jsonb, bigint, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_unit_matrix(p_insurer_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN (
    WITH live AS (
      SELECT r.* FROM farm.insurer_grant_unit_rows(p_insurer_id) r WHERE r.valid_until > now()
    ), codes AS (
      SELECT l.unit_id, c.code, c.ord, bool_or(l.valid_from <= now()) AS started
      FROM live l
      JOIN unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                        'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord) ON c.code = ANY (l.categories)
      GROUP BY l.unit_id, c.code, c.ord
    ), units AS (
      SELECT l.unit_id, l.organization_id, l.station_id, max(l.valid_until) AS valid_until
      FROM live l GROUP BY l.unit_id, l.organization_id, l.station_id
    ), grouped AS (
      SELECT o.name AS org_name, s.name AS station_name, s.station_id,
        jsonb_build_object(
          'organization', jsonb_build_object('id', o.organization_id, 'name', o.name),
          'station', jsonb_build_object('station_id', s.station_id, 'name', s.name),
          'units', jsonb_agg(jsonb_build_object(
            'unit_id', u.unit_id, 'name', u.name, 'unit_type', u.unit_type,
            'active', coalesce((SELECT jsonb_agg(c.code ORDER BY c.ord) FROM codes c
                                WHERE c.unit_id = x.unit_id AND c.started), '[]'::jsonb),
            'pending', coalesce((SELECT jsonb_agg(c.code ORDER BY c.ord) FROM codes c
                                 WHERE c.unit_id = x.unit_id AND NOT c.started), '[]'::jsonb),
            'valid_until', to_char((x.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1, 'YYYY-MM-DD'))
            ORDER BY u.name, u.unit_id)) AS grp
      FROM units x
      JOIN farm.production_units u ON u.unit_id = x.unit_id
      JOIN iot.stations s ON s.station_id = x.station_id
      JOIN iot.organizations o ON o.organization_id = x.organization_id
      GROUP BY o.organization_id, o.name, s.station_id, s.name
    )
    SELECT jsonb_build_object('groups', coalesce(
      jsonb_agg(g.grp ORDER BY g.org_name, g.station_name, g.station_id), '[]'::jsonb))
    FROM grouped g);
END
$$;
ALTER FUNCTION admin_rpc.insurer_unit_matrix(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_unit_matrix(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_unit_matrix(uuid) TO huahai_admin_login;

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

CREATE OR REPLACE FUNCTION farm.insurer_preview(p_insurer uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT i.insurer_id, i.name FROM farm.insurers i
    WHERE i.insurer_id = p_insurer AND i.status = 'ACTIVE'
      AND pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'
      AND nullif(pg_catalog.current_setting('farm.admin_id', true), '') IS NOT NULL
  ), live AS (
    SELECT r.* FROM me CROSS JOIN LATERAL farm.insurer_grant_unit_rows(me.insurer_id) r
    WHERE r.valid_from <= now() AND now() < r.valid_until
  ), units AS (
    SELECT l.unit_id, l.organization_id, l.station_id, max(l.valid_until) AS valid_until,
      (SELECT pg_catalog.jsonb_agg(c.code ORDER BY c.ord)
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                         'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories))) AS categories
    FROM live l GROUP BY l.unit_id, l.organization_id, l.station_id
  )
  SELECT pg_catalog.jsonb_build_object(
    'insurer', pg_catalog.jsonb_build_object('insurer_id', me.insurer_id, 'name', me.name,
                                             'insurer_member_id', NULL, 'alert_push', false),
    'units', (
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
      JOIN iot.organizations o ON o.organization_id = x.organization_id))
  FROM me
$$;
ALTER FUNCTION farm.insurer_preview(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_preview(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_preview(uuid) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.insurer_display_view() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH me AS (
    SELECT (x.d ->> 'insurer_id')::uuid AS insurer_id, x.d ->> 'name' AS name
    FROM (SELECT farm.current_insurer_display() AS d) x
    WHERE x.d IS NOT NULL
  ), live AS (
    SELECT r.* FROM me CROSS JOIN LATERAL farm.insurer_grant_unit_rows(me.insurer_id) r
    WHERE r.valid_from <= now() AND now() < r.valid_until
  ), units AS (
    SELECT l.unit_id, l.organization_id, l.station_id, max(l.valid_until) AS valid_until,
      (SELECT pg_catalog.jsonb_agg(c.code ORDER BY c.ord)
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                         'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories))) AS categories
    FROM live l GROUP BY l.unit_id, l.organization_id, l.station_id
  )
  SELECT pg_catalog.jsonb_build_object(
    'insurer', pg_catalog.jsonb_build_object('insurer_id', me.insurer_id, 'name', me.name,
                                             'insurer_member_id', NULL, 'alert_push', false),
    'units', (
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
      JOIN iot.organizations o ON o.organization_id = x.organization_id))
  FROM me
$$;
ALTER FUNCTION farm.insurer_display_view() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_display_view() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_display_view() TO huahai_farm_runtime;

DROP FUNCTION IF EXISTS admin_rpc.insurer_camera_access_set(uuid, boolean, bigint, text, jsonb);
DROP TABLE IF EXISTS farm.insurer_camera_access_events;
DROP TABLE IF EXISTS farm.insurer_camera_access;

DO $post$
BEGIN
  IF (SELECT ok_before FROM _m148_down_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '148 回退被拒绝：历史合同被改坏'; END IF;
END $post$;
COMMIT;
