-- 148：保险授权加“摄像头照片”（CAMERA）和按保险公司的总开关。
--   保险公司能看某地块的相机照片 = 地块在这家保险公司某条有效授权（未收回、在有效期内）范围里，
--   且（这家保险公司的总开关已开通 或 这条授权勾了 CAMERA）。只对地块（FIELD）；塘一律不带 CAMERA。
--   1. farm.insurer_grants 的种类 CHECK 加 CAMERA；admin_rpc.insurer_grant_save、admin_rpc.insurer_unit_matrix 的
--      种类清单加 CAMERA（排在 PHOTOS 后）
--   2. 新表 farm.insurer_camera_access（总开关，没有记录 = 没开通、版本 0）与只追加的修改记录
--      farm.insurer_camera_access_events；运行账号不能直接读写
--   3. admin_rpc.insurer_camera_access_set：只有平台超管能改，原因 1–200 字，有版本号和幂等键，写审计
--      insurer.camera_access.update（照 094 的 company_ai_report_access_set）
--   4. admin_rpc.insurer_json 多带 camera_enabled / camera_version
--   5. farm.insurer_visible_units / farm.insurer_preview / farm.insurer_display_view：每个单元的 categories
--      按上面的规则补 CAMERA
-- 改写的函数各取库里 147 时的最新定义（insurer_visible_units 072、insurer_preview 075、insurer_display_view 077、
-- insurer_json 077、insurer_grant_save 070、insurer_unit_matrix 070），签名、属主、授权、search_path 不变。
-- 都不在 farm.history_projection_contract 的登记清单里。可重复执行。
-- 回退：sql/baseline/next/rollback/148_insurer_camera_access_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m148_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

-- ── 1. 种类 CHECK ──────────────────────────────────────────────────────────────
ALTER TABLE farm.insurer_grants DROP CONSTRAINT IF EXISTS insurer_grants_categories_check;
ALTER TABLE farm.insurer_grants ADD CONSTRAINT insurer_grants_categories_check CHECK (
  categories <@ ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'CAMERA', 'DOCUMENTS',
                      'WEATHER']::text[]
  AND 'PROFILE' = ANY (categories));

-- ── 2. 总开关与修改记录 ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.insurer_camera_access (
    insurer_id uuid PRIMARY KEY REFERENCES farm.insurers(insurer_id),
    enabled boolean NOT NULL DEFAULT false,
    version bigint NOT NULL CONSTRAINT insurer_camera_access_version_check CHECK (version >= 1),
    updated_by uuid,
    updated_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS farm.insurer_camera_access_events (
    event_id bigserial PRIMARY KEY,
    insurer_id uuid NOT NULL REFERENCES farm.insurers(insurer_id),
    enabled_from boolean NOT NULL,
    enabled_to boolean NOT NULL,
    version bigint NOT NULL,
    reason text NOT NULL
      CONSTRAINT insurer_camera_access_events_reason_check CHECK (char_length(btrim(reason)) BETWEEN 1 AND 200),
    actor uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS insurer_camera_access_events_insurer_idx
  ON farm.insurer_camera_access_events (insurer_id, event_id DESC);
-- 修改记录只追加
DROP TRIGGER IF EXISTS immutable_history ON farm.insurer_camera_access_events;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.insurer_camera_access_events
  FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

-- 属主与授权（照 094）：运行账号不能直接读写；三个可见单元函数的属主 huahai_owner 是表属主，能读
ALTER TABLE farm.insurer_camera_access OWNER TO huahai_owner;
ALTER TABLE farm.insurer_camera_access_events OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.insurer_camera_access, farm.insurer_camera_access_events FROM PUBLIC;
REVOKE ALL ON SEQUENCE farm.insurer_camera_access_events_event_id_seq FROM PUBLIC;
REVOKE ALL ON TABLE farm.insurer_camera_access, farm.insurer_camera_access_events FROM huahai_farm_runtime;
REVOKE ALL ON SEQUENCE farm.insurer_camera_access_events_event_id_seq FROM huahai_farm_runtime;
-- 只给后台函数属主
GRANT SELECT ON TABLE farm.insurer_camera_access, farm.insurer_camera_access_events TO huahai_admin_rpc_owner;
GRANT INSERT (insurer_id, enabled, version, updated_by, updated_at),
      UPDATE (enabled, version, updated_by, updated_at) ON TABLE farm.insurer_camera_access TO huahai_admin_rpc_owner;
GRANT INSERT (insurer_id, enabled_from, enabled_to, version, reason, actor)
  ON TABLE farm.insurer_camera_access_events TO huahai_admin_rpc_owner;
GRANT USAGE ON SEQUENCE farm.insurer_camera_access_events_event_id_seq TO huahai_admin_rpc_owner;

-- ── 3. 平台管理：改总开关 ─────────────────────────────────────────────────────────
-- 返回 {insurer_id, enabled, version, updated_at}
CREATE OR REPLACE FUNCTION admin_rpc.insurer_camera_access_set(
    p_insurer_id uuid, p_enabled boolean, p_expected_version bigint, p_reason text, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_reason text := btrim(coalesce(p_reason, ''));
  key_hash character(64);
  cached jsonb;
  item farm.insurer_camera_access%ROWTYPE;
  before_value jsonb;
  new_version bigint;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_insurer_id IS NULL OR p_enabled IS NULL OR p_expected_version IS NULL OR p_expected_version < 0
     OR char_length(v_reason) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.camera_access.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.camera_access.update', key_hash,
    encode(public.digest(jsonb_build_object('insurer_id', p_insurer_id, 'enabled', p_enabled,
      'expected_version', p_expected_version, 'reason', v_reason)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT * INTO item FROM farm.insurer_camera_access a WHERE a.insurer_id = p_insurer_id FOR UPDATE;
  IF NOT FOUND THEN
    -- 没有记录 = 没开通、版本 0
    IF p_expected_version <> 0 THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF NOT p_enabled THEN RAISE EXCEPTION 'HUAI_REASON:SETTING_UNCHANGED'; END IF;
    INSERT INTO farm.insurer_camera_access(insurer_id, enabled, version, updated_by, updated_at)
    VALUES (p_insurer_id, p_enabled, 1, actor, now())
    ON CONFLICT (insurer_id) DO NOTHING
    RETURNING version INTO new_version;
    -- 并发下别人先建了这一行
    IF new_version IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    INSERT INTO farm.insurer_camera_access_events(insurer_id, enabled_from, enabled_to, version, reason, actor)
    VALUES (p_insurer_id, false, p_enabled, new_version, v_reason, actor);
  ELSE
    IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF item.enabled = p_enabled THEN RAISE EXCEPTION 'HUAI_REASON:SETTING_UNCHANGED'; END IF;
    before_value := jsonb_build_object('insurer_id', item.insurer_id, 'enabled', item.enabled,
                                       'version', item.version, 'updated_at', item.updated_at);
    UPDATE farm.insurer_camera_access a
    SET enabled = p_enabled, version = a.version + 1, updated_by = actor, updated_at = now()
    WHERE a.insurer_id = p_insurer_id
    RETURNING a.version INTO new_version;
    INSERT INTO farm.insurer_camera_access_events(insurer_id, enabled_from, enabled_to, version, reason, actor)
    VALUES (p_insurer_id, item.enabled, p_enabled, new_version, v_reason, actor);
  END IF;
  SELECT jsonb_build_object('insurer_id', a.insurer_id, 'enabled', a.enabled, 'version', a.version,
                            'updated_at', a.updated_at)
  INTO result FROM farm.insurer_camera_access a WHERE a.insurer_id = p_insurer_id;
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.camera_access.update', key_hash, command_value,
    'insurer_camera_access', p_insurer_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.camera_access.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_camera_access_set(uuid, boolean, bigint, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_camera_access_set(uuid, boolean, bigint, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_camera_access_set(uuid, boolean, bigint, text, jsonb)
  TO huahai_admin_login;

-- ── 4. 改写 077：Insurer 返回形状（多 camera_enabled / camera_version） ─────────────────────────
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
                            WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()),
    -- 148：摄像头照片总开关（没有记录 = 没开通、版本 0）
    'camera_enabled', coalesce((SELECT a.enabled FROM farm.insurer_camera_access a
                                WHERE a.insurer_id = i.insurer_id), false),
    'camera_version', coalesce((SELECT a.version FROM farm.insurer_camera_access a
                                WHERE a.insurer_id = i.insurer_id), 0))
  FROM farm.insurers i WHERE i.insurer_id = p_insurer
$$;
ALTER FUNCTION admin_rpc.insurer_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_json(uuid) FROM PUBLIC;

-- ── 1（续）. 改写 070：保存授权、能看的单元总览的种类清单加 CAMERA ─────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_save(
    p_insurer_id uuid, p_grant_id uuid, p_body jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  all_codes constant text[] := ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS',
                                     'CAMERA', 'DOCUMENTS', 'WEATHER'];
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
      JOIN unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'CAMERA',
                        'DOCUMENTS', 'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord) ON c.code = ANY (l.categories)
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

-- ── 5. 改写 072 / 075 / 077：三个可见单元函数补 CAMERA ──────────────────────────────────────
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
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'CAMERA',
                         'DOCUMENTS', 'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE CASE WHEN c.code = 'CAMERA' THEN
         -- 148：摄像头照片只给地块；有效授权里勾了 CAMERA，或这家保险公司的总开关已开通
         EXISTS (SELECT 1 FROM farm.production_units p WHERE p.unit_id = l.unit_id AND p.unit_type = 'FIELD')
         AND (EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND 'CAMERA' = ANY (x.categories))
              OR EXISTS (SELECT 1 FROM farm.insurer_camera_access a
                         WHERE a.insurer_id = me.insurer_id AND a.enabled))
       ELSE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories)) END)
        AS categories
    FROM live l CROSS JOIN me GROUP BY l.unit_id, l.organization_id, l.station_id, me.insurer_id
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
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'CAMERA',
                         'DOCUMENTS', 'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE CASE WHEN c.code = 'CAMERA' THEN
         -- 148：摄像头照片只给地块；有效授权里勾了 CAMERA，或这家保险公司的总开关已开通
         EXISTS (SELECT 1 FROM farm.production_units p WHERE p.unit_id = l.unit_id AND p.unit_type = 'FIELD')
         AND (EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND 'CAMERA' = ANY (x.categories))
              OR EXISTS (SELECT 1 FROM farm.insurer_camera_access a
                         WHERE a.insurer_id = me.insurer_id AND a.enabled))
       ELSE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories)) END)
        AS categories
    FROM live l CROSS JOIN me GROUP BY l.unit_id, l.organization_id, l.station_id, me.insurer_id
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
       FROM unnest(ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'CAMERA',
                         'DOCUMENTS', 'WEATHER']::text[]) WITH ORDINALITY AS c(code, ord)
       WHERE CASE WHEN c.code = 'CAMERA' THEN
         -- 148：摄像头照片只给地块；有效授权里勾了 CAMERA，或这家保险公司的总开关已开通
         EXISTS (SELECT 1 FROM farm.production_units p WHERE p.unit_id = l.unit_id AND p.unit_type = 'FIELD')
         AND (EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND 'CAMERA' = ANY (x.categories))
              OR EXISTS (SELECT 1 FROM farm.insurer_camera_access a
                         WHERE a.insurer_id = me.insurer_id AND a.enabled))
       ELSE EXISTS (SELECT 1 FROM live x WHERE x.unit_id = l.unit_id AND c.code = ANY (x.categories)) END)
        AS categories
    FROM live l CROSS JOIN me GROUP BY l.unit_id, l.organization_id, l.station_id, me.insurer_id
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

DO $post$
BEGIN
  IF (SELECT ok_before FROM _m148_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '148 被拒绝：历史合同被改坏'; END IF;
END $post$;
COMMIT;
