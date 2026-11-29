-- 070：保险公司查看授权——表和平台管理函数（计划 docs/plans/INSURER_ACCESS_PHASE1_PLAN_20261129.md Task 1，
--   设计 docs/plans/INSURER_ACCESS_DESIGN_20261128.md）。
--   平台新建“保险公司”，给它加人，并把某家水产养殖公司的整个基地 / 指定的塘按数据种类、有效期授权给它看。
--   保险公司是平台级的单位（不属于任何养殖公司），它的人绝不写入 farm.company_memberships。
--
--   表（farm 模式，属主 huahai_owner，不开行级安全，REVOKE PUBLIC 与 huahai_farm_runtime，
--   只给 huahai_admin_rpc_owner 需要的列权限；运行账号读它们一律经函数）：
--   farm.insurers                 保险公司：名称（去首尾空格后唯一）、状态 ACTIVE / SUSPENDED、备注、版本、建改人和时间
--   farm.insurer_members          保险公司的人：→ farm.business_users；状态 ACTIVE / SUSPENDED；alert_push 默认 true；
--                                 UNIQUE(insurer_id, user_id)；部分唯一索引 (user_id) WHERE status='ACTIVE'（一个人只能在一家在用）
--   farm.insurer_grants           授权：→ iot.organizations；范围 STATIONS / UNITS；数据种类 text[]（九个代码的子集且含 PROFILE，
--                                 按固定顺序存）；valid_from = 开始日 00:00+08，valid_until = 结束日次日 00:00+08（不含）；
--                                 状态 ACTIVE / REVOKED；备注、版本、建改人和时间、收回时间和人
--   farm.insurer_grant_stations   授权的基地 (grant_id, station_id)
--   farm.insurer_grant_units      授权的单元 (grant_id, unit_id)，索引 (unit_id)
--
--   内部辅助（属主 huahai_owner，不授给任何运行角色；为让下面的平台函数调用，只授 EXECUTE 给定义者属主
--   huahai_admin_rpc_owner，同 016 farm.role_member_counts 的做法）：
--   farm.insurer_grant_unit_rows(p_insurer)  该保险公司所有未收回的授权展开到单元（“整个基地”展开成基地里当前全部单元）；
--                                 只含在用单元、在用基地、在用且是水产养殖类型的公司；不按时间过滤
--   farm.person_is_active_insurer(p_user)    这个人是否是某家保险公司的在用人员（不授任何角色，供 071 / 072 使用）
--
--   平台管理函数（属主 huahai_admin_rpc_owner，只授 huahai_admin_login；开头 actor := admin_rpc.role_settings_actor()，
--   非平台超管 ROLE_FORBIDDEN）：
--   admin_rpc.insurer_list() / insurer_create / insurer_update
--   admin_rpc.insurer_member_list / insurer_member_add / insurer_member_update
--   admin_rpc.insurer_grant_list / insurer_grant_save / insurer_grant_revoke
--   admin_rpc.insurer_unit_matrix / insurer_grant_options
--   内部（不授权给任何运行角色）：admin_rpc.insurer_command_key / insurer_write_audit / insurer_json /
--     insurer_member_json / insurer_grant_json
--     写函数的 command_value（jsonb）照 047 admin_rpc.set_platform_setting：command_id（uuid）→ 幂等键
--     sha256('<route_key>:'||command_id)；否则 idempotency_key_hash（64 位十六进制）；都没有 VALIDATION_FAILED。
--     同一操作编号重放返回第一次结果，换了内容 IDEMPOTENCY_KEY_REUSED。审计 admin_rpc.write_success_audit：
--     route_key insurer.create / insurer.update / insurer.member.add / insurer.member.update / insurer.grant.save /
--     insurer.grant.revoke；object_type insurer / insurer_member / insurer_grant；带前后值。
--     按手机号写人前先取 pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:'||phone,0))（同 011）。
--     “养殖公司的在用人员” = 有成员关系且 farm.person_fully_stopped(user) 为假（019）。
--     第 1 期不建电脑后台影子账号（第 3 期做）。
--
--   补充授权（只给 huahai_admin_rpc_owner，均为它原先没有的最小权限）：
--     新五张表的列权限；farm.production_units 的 SELECT (name, code, unit_type, status)；
--     EXECUTE farm.person_fully_stopped(uuid)、farm.insurer_grant_unit_rows(uuid)。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；不授 BYPASSRLS。
-- 依赖 005/011（幂等 / 审计辅助）、016（admin_rpc.role_settings_actor）、019（farm.person_fully_stopped）、
-- 040（iot.organizations.business_type）。不改任何已有函数、不在历史投影函数指纹契约内。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/070_insurers_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 表 ───────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.insurers (
    insurer_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CONSTRAINT insurers_name_check CHECK (btrim(name) <> ''),
    status text NOT NULL DEFAULT 'ACTIVE' CONSTRAINT insurers_status_check CHECK (status IN ('ACTIVE', 'SUSPENDED')),
    note text,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS insurers_name_key ON farm.insurers (btrim(name));

CREATE TABLE IF NOT EXISTS farm.insurer_members (
    insurer_member_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    insurer_id uuid NOT NULL REFERENCES farm.insurers(insurer_id),
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    status text NOT NULL DEFAULT 'ACTIVE'
      CONSTRAINT insurer_members_status_check CHECK (status IN ('ACTIVE', 'SUSPENDED')),
    alert_push boolean NOT NULL DEFAULT true,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT insurer_members_insurer_user_key UNIQUE (insurer_id, user_id)
);
-- 一个人只能在一家保险公司在用
CREATE UNIQUE INDEX IF NOT EXISTS insurer_members_one_active ON farm.insurer_members (user_id) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS farm.insurer_grants (
    grant_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    insurer_id uuid NOT NULL REFERENCES farm.insurers(insurer_id),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    scope_mode text NOT NULL CONSTRAINT insurer_grants_scope_mode_check CHECK (scope_mode IN ('STATIONS', 'UNITS')),
    categories text[] NOT NULL CONSTRAINT insurer_grants_categories_check CHECK (
      categories <@ ARRAY['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'AI', 'RECORDS', 'PHOTOS', 'DOCUMENTS',
                          'WEATHER']::text[]
      AND 'PROFILE' = ANY (categories)),
    valid_from timestamptz NOT NULL,
    valid_until timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'ACTIVE' CONSTRAINT insurer_grants_status_check CHECK (status IN ('ACTIVE', 'REVOKED')),
    note text,
    version bigint NOT NULL DEFAULT 1,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    revoked_by uuid,
    CONSTRAINT insurer_grants_valid_range_check CHECK (valid_until > valid_from),
    CONSTRAINT insurer_grants_revoked_check CHECK ((status = 'REVOKED') = (revoked_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS insurer_grants_insurer_idx ON farm.insurer_grants (insurer_id);
CREATE INDEX IF NOT EXISTS insurer_grants_organization_idx ON farm.insurer_grants (organization_id);

CREATE TABLE IF NOT EXISTS farm.insurer_grant_stations (
    grant_id uuid NOT NULL REFERENCES farm.insurer_grants(grant_id) ON DELETE CASCADE,
    station_id uuid NOT NULL REFERENCES iot.stations(station_id),
    PRIMARY KEY (grant_id, station_id)
);
CREATE INDEX IF NOT EXISTS insurer_grant_stations_station_idx ON farm.insurer_grant_stations (station_id);

CREATE TABLE IF NOT EXISTS farm.insurer_grant_units (
    grant_id uuid NOT NULL REFERENCES farm.insurer_grants(grant_id) ON DELETE CASCADE,
    unit_id uuid NOT NULL REFERENCES farm.production_units(unit_id),
    PRIMARY KEY (grant_id, unit_id)
);
CREATE INDEX IF NOT EXISTS insurer_grant_units_unit_idx ON farm.insurer_grant_units (unit_id);

ALTER TABLE farm.insurers OWNER TO huahai_owner;
ALTER TABLE farm.insurer_members OWNER TO huahai_owner;
ALTER TABLE farm.insurer_grants OWNER TO huahai_owner;
ALTER TABLE farm.insurer_grant_stations OWNER TO huahai_owner;
ALTER TABLE farm.insurer_grant_units OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.insurers, farm.insurer_members, farm.insurer_grants, farm.insurer_grant_stations,
  farm.insurer_grant_units FROM PUBLIC;
-- 运行账号不能直接读写这五张表
REVOKE ALL ON TABLE farm.insurers, farm.insurer_members, farm.insurer_grants, farm.insurer_grant_stations,
  farm.insurer_grant_units FROM huahai_farm_runtime;

-- ── 补充授权（只给后台函数属主） ──────────────────────────────────────────────────
GRANT SELECT ON TABLE farm.insurers, farm.insurer_members, farm.insurer_grants, farm.insurer_grant_stations,
  farm.insurer_grant_units TO huahai_admin_rpc_owner;
GRANT INSERT (name, note, created_by, updated_by),
      UPDATE (name, note, status, version, updated_by, updated_at) ON TABLE farm.insurers TO huahai_admin_rpc_owner;
GRANT INSERT (insurer_id, user_id, created_by, updated_by),
      UPDATE (status, updated_by, updated_at) ON TABLE farm.insurer_members TO huahai_admin_rpc_owner;
GRANT INSERT (insurer_id, organization_id, scope_mode, categories, valid_from, valid_until, note, created_by, updated_by),
      UPDATE (organization_id, scope_mode, categories, valid_from, valid_until, note, status, version,
              updated_by, updated_at, revoked_at, revoked_by) ON TABLE farm.insurer_grants TO huahai_admin_rpc_owner;
GRANT INSERT, DELETE ON TABLE farm.insurer_grant_stations, farm.insurer_grant_units TO huahai_admin_rpc_owner;
-- 授权页要显示 / 校验塘的名称、编号、类型和状态（行级策略 member_scope_iam_unit 已对它放开读取）
GRANT SELECT (name, code, unit_type, status) ON TABLE farm.production_units TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION farm.person_fully_stopped(uuid) TO huahai_admin_rpc_owner;

-- ── 内部辅助：授权展开到单元 ────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_grant_unit_rows(p_insurer uuid)
RETURNS TABLE(grant_id uuid, unit_id uuid, organization_id uuid, station_id uuid, categories text[],
              valid_from timestamptz, valid_until timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT g.grant_id, u.unit_id, u.organization_id, u.station_id, g.categories, g.valid_from, g.valid_until
  FROM farm.insurer_grants g
  JOIN iot.organizations o ON o.organization_id = g.organization_id
   AND o.status = 'ACTIVE' AND o.business_type = 'AQUACULTURE'
  JOIN farm.production_units u ON u.organization_id = g.organization_id AND u.status = 'ACTIVE'
  JOIN iot.stations s ON s.station_id = u.station_id AND s.organization_id = g.organization_id AND s.status = 'ACTIVE'
  WHERE g.insurer_id = p_insurer AND g.status = 'ACTIVE'
    AND ((g.scope_mode = 'UNITS' AND EXISTS (
            SELECT 1 FROM farm.insurer_grant_units gu WHERE gu.grant_id = g.grant_id AND gu.unit_id = u.unit_id))
      OR (g.scope_mode = 'STATIONS' AND EXISTS (
            SELECT 1 FROM farm.insurer_grant_stations gs WHERE gs.grant_id = g.grant_id AND gs.station_id = u.station_id)))
$$;
ALTER FUNCTION farm.insurer_grant_unit_rows(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_grant_unit_rows(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_grant_unit_rows(uuid) TO huahai_admin_rpc_owner;

-- ── 内部辅助：是否是某家保险公司的在用人员 ───────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.person_is_active_insurer(p_user uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (SELECT 1 FROM farm.insurer_members m WHERE m.user_id = p_user AND m.status = 'ACTIVE')
$$;
ALTER FUNCTION farm.person_is_active_insurer(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.person_is_active_insurer(uuid) FROM PUBLIC;

-- ── 内部：幂等键（同 047：command_id → sha256(route:command_id)，否则 idempotency_key_hash） ─────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_command_key(p_route text, command_value jsonb) RETURNS character(64)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  v_command text := nullif(btrim(coalesce(command_value ->> 'command_id', '')), '');
BEGIN
  IF v_command IS NOT NULL THEN
    IF v_command !~* '^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
    END IF;
    RETURN encode(public.digest(p_route || ':' || v_command::uuid::text, 'sha256'), 'hex');
  ELSIF coalesce(command_value ->> 'idempotency_key_hash', '') ~ '^[0-9a-f]{64}$' THEN
    RETURN command_value ->> 'idempotency_key_hash';
  END IF;
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
END
$$;
ALTER FUNCTION admin_rpc.insurer_command_key(text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_command_key(text, jsonb) FROM PUBLIC;

-- ── 内部：写审计（trace_id 缺省取 command_id，occurred_at 缺省取 now()） ─────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_write_audit(
    p_actor uuid, p_route text, p_key_hash character, command_value jsonb, p_object_type text, p_object_id uuid,
    p_organization_id uuid, p_before jsonb, p_after jsonb) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  v_command text := nullif(btrim(coalesce(command_value ->> 'command_id', '')), '');
  v_event jsonb := CASE WHEN jsonb_typeof(command_value -> 'audit_event') = 'object'
    THEN command_value -> 'audit_event' ELSE '{}'::jsonb END;
BEGIN
  v_event := v_event || jsonb_build_object(
    'trace_id', coalesce(nullif(v_event ->> 'trace_id', ''), v_command::uuid::text, gen_random_uuid()::text),
    'occurred_at', coalesce(nullif(v_event ->> 'occurred_at', ''), now()::text));
  IF p_organization_id IS NOT NULL THEN
    v_event := v_event || jsonb_build_object('organization_id', p_organization_id);
  END IF;
  PERFORM admin_rpc.write_success_audit(p_actor,
    jsonb_build_object('route_key', p_route, 'idempotency_key_hash', p_key_hash, 'audit_event', v_event),
    p_object_type, p_object_id::text, p_before, p_after);
END
$$;
ALTER FUNCTION admin_rpc.insurer_write_audit(uuid, text, character, jsonb, text, uuid, uuid, jsonb, jsonb)
  OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_write_audit(uuid, text, character, jsonb, text, uuid, uuid, jsonb, jsonb)
  FROM PUBLIC;

-- ── 内部：返回形状 ─────────────────────────────────────────────────────────────
-- Insurer：人数 = 在用人员；授权条数 / 能看的单元数 / 最近到期日只算待生效和生效中（未收回、未到期）的授权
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
                    WHERE g.insurer_id = i.insurer_id AND g.status = 'ACTIVE' AND g.valid_until > now()))
  FROM farm.insurers i WHERE i.insurer_id = p_insurer
$$;
ALTER FUNCTION admin_rpc.insurer_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_json(uuid) FROM PUBLIC;

-- Member：手机号去掉 +86 前缀
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_json(p_member uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'insurer_member_id', m.insurer_member_id, 'user_id', m.user_id, 'display_name', b.display_name,
    'phone', CASE WHEN b.phone LIKE '+86%' THEN substr(b.phone, 4) ELSE b.phone END,
    'status', m.status,
    'wechat_bound', EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = m.user_id))
  FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.insurer_member_id = p_member
$$;
ALTER FUNCTION admin_rpc.insurer_member_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_json(uuid) FROM PUBLIC;

-- Grant：日期按北京时间；valid_until 显示为结束日（含当天）；state 由状态与时间推出；expires_in_days 只在 ACTIVE 时有值
CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_json(p_grant uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'grant_id', g.grant_id,
    'organization', jsonb_build_object('id', o.organization_id, 'name', o.name),
    'scope', jsonb_build_object(
      'mode', g.scope_mode,
      'stations', coalesce((
        SELECT jsonb_agg(jsonb_build_object('station_id', s.station_id, 'name', s.name) ORDER BY s.name, s.station_id)
        FROM farm.insurer_grant_stations gs JOIN iot.stations s ON s.station_id = gs.station_id
        WHERE gs.grant_id = g.grant_id), '[]'::jsonb),
      'units', coalesce((
        SELECT jsonb_agg(jsonb_build_object('unit_id', u.unit_id, 'name', u.name, 'unit_type', u.unit_type,
                                            'station_id', u.station_id, 'station_name', s.name)
                         ORDER BY s.name, u.name, u.unit_id)
        FROM farm.insurer_grant_units gu
        JOIN farm.production_units u ON u.unit_id = gu.unit_id
        JOIN iot.stations s ON s.station_id = u.station_id
        WHERE gu.grant_id = g.grant_id), '[]'::jsonb)),
    'categories', to_jsonb(g.categories),
    'valid_from', to_char((g.valid_from AT TIME ZONE 'Asia/Shanghai')::date, 'YYYY-MM-DD'),
    'valid_until', to_char((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1, 'YYYY-MM-DD'),
    'state', st.state,
    'expires_in_days', CASE WHEN st.state = 'ACTIVE'
      THEN ((g.valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1) - (now() AT TIME ZONE 'Asia/Shanghai')::date END,
    'note', g.note, 'version', g.version)
  FROM farm.insurer_grants g
  JOIN iot.organizations o ON o.organization_id = g.organization_id
  CROSS JOIN LATERAL (SELECT CASE
      WHEN g.status = 'REVOKED' THEN 'REVOKED'
      WHEN now() < g.valid_from THEN 'PENDING'
      WHEN now() >= g.valid_until THEN 'EXPIRED'
      ELSE 'ACTIVE' END AS state) st
  WHERE g.grant_id = p_grant
$$;
ALTER FUNCTION admin_rpc.insurer_grant_json(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_grant_json(uuid) FROM PUBLIC;

-- ── 保险公司 ──────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_list() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.insurer_json(i.insurer_id) ORDER BY i.created_at, i.insurer_id)
    FROM farm.insurers i), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_list() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_list() TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_create(p_name text, p_note text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_name text := btrim(coalesce(p_name, ''));
  v_note text := nullif(btrim(coalesce(p_note, '')), '');
  key_hash character(64);
  cached jsonb;
  new_id uuid;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF v_name = '' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.create', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.create', key_hash,
    encode(public.digest(jsonb_build_object('name', v_name, 'note', v_note)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  BEGIN
    INSERT INTO farm.insurers(name, note, created_by, updated_by) VALUES (v_name, v_note, actor, actor)
    RETURNING insurer_id INTO new_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_NAME_TAKEN';
  END;
  result := admin_rpc.insurer_json(new_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.create', key_hash, command_value, 'insurer', new_id,
    NULL, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.create', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_create(text, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_create(text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_create(text, text, jsonb) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.insurer_update(
    p_insurer_id uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.insurers%ROWTYPE;
  v_name text;
  v_note text;
  v_status text;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_insurer_id IS NULL OR p_expected_version IS NULL OR jsonb_typeof(p_patch) IS DISTINCT FROM 'object'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_patch) k WHERE k NOT IN ('name', 'note', 'status'))
     OR (p_patch ? 'name' AND (jsonb_typeof(p_patch -> 'name') <> 'string' OR btrim(p_patch ->> 'name') = ''))
     OR (p_patch ? 'note' AND jsonb_typeof(p_patch -> 'note') NOT IN ('string', 'null'))
     OR (p_patch ? 'status' AND coalesce(p_patch ->> 'status', '') NOT IN ('ACTIVE', 'SUSPENDED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.update', key_hash,
    encode(public.digest(jsonb_build_object('insurer_id', p_insurer_id, 'patch', p_patch,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.insurers i WHERE i.insurer_id = p_insurer_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  v_name := CASE WHEN p_patch ? 'name' THEN btrim(p_patch ->> 'name') ELSE item.name END;
  v_note := CASE WHEN p_patch ? 'note' THEN nullif(btrim(coalesce(p_patch ->> 'note', '')), '') ELSE item.note END;
  v_status := coalesce(p_patch ->> 'status', item.status);
  before_value := admin_rpc.insurer_json(p_insurer_id);

  BEGIN
    UPDATE farm.insurers i
    SET name = v_name, note = v_note, status = v_status, version = i.version + 1, updated_by = actor, updated_at = now()
    WHERE i.insurer_id = p_insurer_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'HUAI_REASON:INSURER_NAME_TAKEN';
  END;
  result := admin_rpc.insurer_json(p_insurer_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.update', key_hash, command_value, 'insurer', p_insurer_id,
    NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb) TO huahai_admin_login;

-- ── 人员 ──────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_list(p_insurer_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.insurer_member_json(m.insurer_member_id)
                     ORDER BY m.status = 'ACTIVE' DESC, b.display_name, m.insurer_member_id)
    FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
    WHERE m.insurer_id = p_insurer_id), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_list(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_list(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_list(uuid) TO huahai_admin_login;

-- 手机号接受 +861xxxxxxxxxx（库里格式）或 11 位 1xxxxxxxxxx。
-- 判定顺序：人已被平台停用 → 养殖公司在用人员 → 已是保险公司在用人员（本家 / 别家）→ 本家已停用的恢复 → 新加。
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_add(
    p_insurer_id uuid, p_display_name text, p_phone text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_name text := btrim(coalesce(p_display_name, ''));
  v_phone text := btrim(coalesce(p_phone, ''));
  key_hash character(64);
  cached jsonb;
  person farm.business_users%ROWTYPE;
  member farm.insurer_members%ROWTYPE;
  member_id uuid;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF v_phone ~ '^1[3-9][0-9]{9}$' THEN v_phone := '+86' || v_phone; END IF;
  IF p_insurer_id IS NULL OR v_name = '' OR v_phone !~ '^\+861[3-9][0-9]{9}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.member.add', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.member.add', key_hash,
    encode(public.digest(jsonb_build_object('insurer_id', p_insurer_id, 'display_name', v_name,
      'phone', v_phone)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;

  -- 同一手机号串行（与开通公司 / 加公司超管共用同一把锁）
  PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || v_phone, 0));
  SELECT * INTO person FROM farm.business_users b WHERE b.phone = v_phone FOR UPDATE;
  IF NOT FOUND THEN
    INSERT INTO farm.business_users(display_name, phone) VALUES (v_name, v_phone) RETURNING * INTO person;
  ELSE
    IF person.status = 'DISABLED' THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_DISABLED'; END IF;
    IF EXISTS (SELECT 1 FROM farm.company_memberships cm WHERE cm.user_id = person.user_id)
       AND NOT farm.person_fully_stopped(person.user_id) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_FARM';
    END IF;
    SELECT * INTO member FROM farm.insurer_members m WHERE m.user_id = person.user_id AND m.status = 'ACTIVE';
    IF FOUND THEN
      IF member.insurer_id = p_insurer_id THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_ACTIVE_HERE'; END IF;
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER_INSURER';
    END IF;
  END IF;

  SELECT * INTO member FROM farm.insurer_members m
  WHERE m.insurer_id = p_insurer_id AND m.user_id = person.user_id FOR UPDATE;
  IF FOUND THEN
    -- 本保险公司里已停用的：恢复为在用并更新姓名
    before_value := admin_rpc.insurer_member_json(member.insurer_member_id);
    member_id := member.insurer_member_id;
    UPDATE farm.insurer_members m SET status = 'ACTIVE', updated_by = actor, updated_at = now()
    WHERE m.insurer_member_id = member_id;
    IF person.display_name IS DISTINCT FROM v_name THEN
      UPDATE farm.business_users b SET display_name = v_name, version = b.version + 1 WHERE b.user_id = person.user_id;
    END IF;
  ELSE
    INSERT INTO farm.insurer_members(insurer_id, user_id, created_by, updated_by)
    VALUES (p_insurer_id, person.user_id, actor, actor)
    RETURNING insurer_member_id INTO member_id;
  END IF;

  result := admin_rpc.insurer_member_json(member_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.member.add', key_hash, command_value, 'insurer_member',
    member_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.member.add', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_add(uuid, text, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_add(uuid, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_add(uuid, text, text, jsonb) TO huahai_admin_login;

-- 改姓名 / 停用 / 恢复；恢复为 ACTIVE 时重新检查：人已被平台停用、养殖公司在用人员、别家保险公司在用人员。
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_update(p_member_id uuid, p_patch jsonb, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  member farm.insurer_members%ROWTYPE;
  person farm.business_users%ROWTYPE;
  v_phone text;
  v_status text;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_member_id IS NULL OR jsonb_typeof(p_patch) IS DISTINCT FROM 'object'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_patch) k WHERE k NOT IN ('display_name', 'status'))
     OR (p_patch ? 'display_name' AND (jsonb_typeof(p_patch -> 'display_name') <> 'string'
                                      OR btrim(p_patch ->> 'display_name') = ''))
     OR (p_patch ? 'status' AND coalesce(p_patch ->> 'status', '') NOT IN ('ACTIVE', 'SUSPENDED')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.member.update', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.member.update', key_hash,
    encode(public.digest(jsonb_build_object('member_id', p_member_id, 'patch', p_patch)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 先取手机号锁再锁行（与 insurer_member_add 同一顺序，避免互等）
  SELECT b.phone INTO v_phone FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.insurer_member_id = p_member_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_phone IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || v_phone, 0));
  END IF;
  SELECT * INTO member FROM farm.insurer_members m WHERE m.insurer_member_id = p_member_id FOR UPDATE;
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = member.user_id FOR UPDATE;
  v_status := coalesce(p_patch ->> 'status', member.status);
  before_value := admin_rpc.insurer_member_json(p_member_id);

  IF v_status = 'ACTIVE' AND member.status <> 'ACTIVE' THEN
    IF person.status = 'DISABLED' THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_DISABLED'; END IF;
    IF EXISTS (SELECT 1 FROM farm.company_memberships cm WHERE cm.user_id = person.user_id)
       AND NOT farm.person_fully_stopped(person.user_id) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_FARM';
    END IF;
    IF EXISTS (SELECT 1 FROM farm.insurer_members m
               WHERE m.user_id = person.user_id AND m.status = 'ACTIVE' AND m.insurer_member_id <> p_member_id) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER_INSURER';
    END IF;
  END IF;

  IF v_status IS DISTINCT FROM member.status THEN
    UPDATE farm.insurer_members m SET status = v_status, updated_by = actor, updated_at = now()
    WHERE m.insurer_member_id = p_member_id;
  END IF;
  IF p_patch ? 'display_name' AND btrim(p_patch ->> 'display_name') IS DISTINCT FROM person.display_name THEN
    UPDATE farm.business_users b SET display_name = btrim(p_patch ->> 'display_name'), version = b.version + 1
    WHERE b.user_id = person.user_id;
  END IF;

  result := admin_rpc.insurer_member_json(p_member_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.member.update', key_hash, command_value, 'insurer_member',
    p_member_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.member.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_update(uuid, jsonb, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_update(uuid, jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_update(uuid, jsonb, jsonb) TO huahai_admin_login;

-- ── 授权 ──────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_list(p_insurer_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.insurer_grant_json(g.grant_id) ORDER BY g.created_at DESC, g.grant_id)
    FROM farm.insurer_grants g WHERE g.insurer_id = p_insurer_id), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_grant_list(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_grant_list(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_grant_list(uuid) TO huahai_admin_login;

-- p_body：{organization_id, scope:{mode, station_ids:[…], unit_ids:[…]}, categories:[…], valid_from, valid_until, note}
-- p_grant_id 为空 = 新建；否则整条替换并 version+1（要 p_expected_version；已收回的不能再改 VALIDATION_FAILED）。
-- 范围：新加的基地 / 单元须在用；修改时原授权里已有的即使停用也可原样保留（停用期间读不到，重新启用后恢复）。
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

-- 收回：置 REVOKED、记时间和操作人、version+1；已收回的按幂等返回当前内容（不再核对版本、不重复记审计）
CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_revoke(p_grant_id uuid, p_expected_version bigint, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  item farm.insurer_grants%ROWTYPE;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_grant_id IS NULL OR p_expected_version IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.grant.revoke', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.grant.revoke', key_hash,
    encode(public.digest(jsonb_build_object('grant_id', p_grant_id,
      'expected_version', p_expected_version)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.insurer_grants g WHERE g.grant_id = p_grant_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.status = 'REVOKED' THEN
    result := admin_rpc.insurer_grant_json(p_grant_id);
  ELSE
    IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    before_value := admin_rpc.insurer_grant_json(p_grant_id);
    UPDATE farm.insurer_grants g
    SET status = 'REVOKED', revoked_at = now(), revoked_by = actor, version = g.version + 1,
        updated_by = actor, updated_at = now()
    WHERE g.grant_id = p_grant_id;
    result := admin_rpc.insurer_grant_json(p_grant_id);
    PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.grant.revoke', key_hash, command_value, 'insurer_grant',
      p_grant_id, item.organization_id, before_value, result);
  END IF;
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.grant.revoke', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_grant_revoke(uuid, bigint, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_grant_revoke(uuid, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_grant_revoke(uuid, bigint, jsonb) TO huahai_admin_login;

-- ── 能看的单元总览 ───────────────────────────────────────────────────────────────
-- 只统计待生效和生效中的授权；active = 此刻生效的种类，pending = 只在还没开始的授权里出现的种类；
-- valid_until = 这些授权里最晚的结束日。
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

-- ── 新建 / 修改授权时可选的基地和单元（只列在用的） ───────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_grant_options(p_organization_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  org iot.organizations%ROWTYPE;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  SELECT * INTO org FROM iot.organizations o WHERE o.organization_id = p_organization_id;
  IF NOT FOUND OR org.status <> 'ACTIVE' OR org.business_type <> 'AQUACULTURE' THEN
    RAISE EXCEPTION 'HUAI_REASON:COMPANY_NOT_GRANTABLE';
  END IF;
  RETURN jsonb_build_object(
    'organization', jsonb_build_object('id', org.organization_id, 'name', org.name),
    'stations', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'station_id', s.station_id, 'name', s.name,
        'units', coalesce((
          SELECT jsonb_agg(jsonb_build_object('unit_id', u.unit_id, 'name', u.name, 'code', u.code,
                                              'unit_type', u.unit_type) ORDER BY u.name, u.unit_id)
          FROM farm.production_units u
          WHERE u.station_id = s.station_id AND u.organization_id = org.organization_id AND u.status = 'ACTIVE'),
          '[]'::jsonb)) ORDER BY s.name, s.station_id)
      FROM iot.stations s WHERE s.organization_id = org.organization_id AND s.status = 'ACTIVE'), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_grant_options(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_grant_options(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_grant_options(uuid) TO huahai_admin_login;

COMMIT;
