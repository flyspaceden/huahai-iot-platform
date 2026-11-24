-- 职责设置（2026-11-24，用户系统简化第三期 Task 4，计划见 docs/plans/USER_SYSTEM_PHASE3_PLAN_20261124.md Task 4）：
--   平台超级管理员在电脑后台“职责设置”里改 6 个可改职责的默认项（公司超级管理员职责不可改）与显示文字。
--   farm.role_default_items 仍是职责默认的唯一来源：农事侧每个事务读它（effective_permissions.role_items），
--   SQL 读者（farm.role_allows_farm / farm.role_allows_backend）实时读它，改了即对所有公司、所有该职责的人立刻生效；
--   个人调整（farm.member_permission_overrides）不受影响。
--
--   admin_rpc.list_role_definitions()                         7 个职责、默认项、版本、在用人数 / 公司数（只平台超管）
--   admin_rpc.preview_role_defaults(role, items, version, name, who, device)
--                                                             试算：返回将多给 / 收回的项与影响人数，不写入（只平台超管）
--   admin_rpc.update_role_defaults(role, items, version, command_id, name, who, device)
--                                                             改默认：整组替换默认项、可改名称 / 现实里是谁 / 主要用，
--                                                             版本 +1，写变更记录（只追加）与审计；同一操作编号重放第一次结果
--   admin_rpc.list_role_default_events(role, limit)           修改记录（时间、谁改的、多给 / 收回的项名、改名）（只平台超管）
--   farm.role_member_counts()                                 各职责在用人数 / 公司数（只算在用公司里在用的人，不算系统任务账号）；
--                                                             只授给 huahai_admin_rpc_owner
--   farm.role_default_events 加两列 name_from / name_to（改名记录）。
-- 平台超管判定：本事务 iam.authorize_request('surface.backend.access') 的 capability 确定操作人，再查其有效的
-- PLATFORM_SUPER_ADMIN 角色（同 011 open_company）。
-- 新函数 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；admin_rpc.* 只授 huahai_admin_login。
-- 补充授权只给定义者属主 huahai_admin_rpc_owner（职责表的读写最小权限）；不授 BYPASSRLS。可重复执行。
-- 依赖 013（职责表）与 011（幂等 / 审计辅助函数的执行授权）。
-- 回退：sql/baseline/next/rollback/016_role_settings_down.sql（删函数、收回授权、删两列；已改的职责默认不还原）
BEGIN;

ALTER TABLE farm.role_default_events ADD COLUMN IF NOT EXISTS name_from text;
ALTER TABLE farm.role_default_events ADD COLUMN IF NOT EXISTS name_to text;

-- ── 补充授权（huahai_admin_rpc_owner 原先在职责表上没有任何权限） ───────────────────────
GRANT SELECT ON TABLE farm.role_definitions, farm.permission_items, farm.role_default_items, farm.role_default_events
  TO huahai_admin_rpc_owner;
GRANT UPDATE (name, who, device, version) ON TABLE farm.role_definitions TO huahai_admin_rpc_owner;
GRANT INSERT, DELETE ON TABLE farm.role_default_items TO huahai_admin_rpc_owner;
GRANT INSERT (role_code, version, added, removed, actor, name_from, name_to) ON TABLE farm.role_default_events
  TO huahai_admin_rpc_owner;

-- ── 各职责在用人数 / 公司数（成员表 FORCE RLS，按属主读全平台；只返回计数） ─────────────────
CREATE OR REPLACE FUNCTION farm.role_member_counts() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce(jsonb_object_agg(c.role_code,
           jsonb_build_object('people_count', c.people, 'company_count', c.companies)), '{}'::jsonb)
  FROM (
    SELECT m.role_code, count(DISTINCT m.user_id) AS people, count(DISTINCT m.organization_id) AS companies
    FROM farm.company_memberships m
    JOIN farm.business_users u ON u.user_id = m.user_id
    JOIN iot.organizations o ON o.organization_id = m.organization_id
    WHERE m.status = 'ACTIVE' AND u.status = 'ACTIVE' AND o.status = 'ACTIVE'
      AND NOT EXISTS (SELECT 1 FROM farm.runtime_task_actors t WHERE t.membership_id = m.membership_id)
    GROUP BY m.role_code
  ) c
$$;
ALTER FUNCTION farm.role_member_counts() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.role_member_counts() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.role_member_counts() TO huahai_admin_rpc_owner;

-- ── 内部：本事务操作人必须是平台超级管理员（不授权给任何运行角色） ─────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.role_settings_actor() RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
BEGIN
  actor := iam.require_capability('surface.backend.access');
  IF NOT EXISTS (
    SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
    WHERE ur.user_id = actor AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now())) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;
  RETURN actor;
END
$$;
ALTER FUNCTION admin_rpc.role_settings_actor() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.role_settings_actor() FROM PUBLIC;

-- ── 内部：校验并算出本次改动（多给 / 收回的项、新显示文字、影响范围）；p_lock 时锁住职责行 ─────────
CREATE OR REPLACE FUNCTION admin_rpc.role_defaults_change(
    p_role text, p_items text[], p_expected_version bigint, p_name text, p_who text, p_device text,
    p_lock boolean) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  def farm.role_definitions%ROWTYPE;
  wanted text[];
  current_items text[];
  counts jsonb;
  v_name text;
  v_who text;
  v_device text;
BEGIN
  IF p_role IS NULL OR p_items IS NULL OR p_expected_version IS NULL OR array_position(p_items, NULL) IS NOT NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF p_lock THEN
    SELECT * INTO def FROM farm.role_definitions d WHERE d.role_code = p_role FOR UPDATE;
  ELSE
    SELECT * INTO def FROM farm.role_definitions d WHERE d.role_code = p_role;
  END IF;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_NOT_FOUND'; END IF;
  IF NOT def.editable THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_NOT_EDITABLE'; END IF;
  IF def.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF EXISTS (SELECT 1 FROM unnest(p_items) k WHERE NOT EXISTS (
      SELECT 1 FROM farm.permission_items i WHERE i.item_key = k)) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  v_name := coalesce(nullif(btrim(p_name), ''), def.name);
  v_who := coalesce(nullif(btrim(p_who), ''), def.who);
  v_device := coalesce(nullif(btrim(p_device), ''), def.device);
  IF char_length(v_name) > 32 OR char_length(v_who) > 128 OR char_length(v_device) > 64 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT coalesce(array_agg(DISTINCT k ORDER BY k), ARRAY[]::text[]) INTO wanted FROM unnest(p_items) k;
  SELECT coalesce(array_agg(r.item_key ORDER BY r.item_key), ARRAY[]::text[]) INTO current_items
  FROM farm.role_default_items r WHERE r.role_code = p_role;
  counts := coalesce(farm.role_member_counts() -> p_role, '{}'::jsonb);
  RETURN jsonb_build_object(
    'version', def.version,
    'items', to_jsonb(wanted),
    'added', to_jsonb(ARRAY(SELECT k FROM unnest(wanted) k WHERE NOT k = ANY (current_items) ORDER BY k)),
    'removed', to_jsonb(ARRAY(SELECT k FROM unnest(current_items) k WHERE NOT k = ANY (wanted) ORDER BY k)),
    'current', to_jsonb(current_items),
    'people_count', coalesce((counts ->> 'people_count')::bigint, 0),
    'company_count', coalesce((counts ->> 'company_count')::bigint, 0),
    'name_before', def.name, 'name', v_name, 'who', v_who, 'device', v_device);
END
$$;
ALTER FUNCTION admin_rpc.role_defaults_change(text, text[], bigint, text, text, text, boolean) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.role_defaults_change(text, text[], bigint, text, text, text, boolean) FROM PUBLIC;

-- ── 7 个职责（平台“职责设置”页） ───────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.list_role_definitions() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  counts jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  counts := farm.role_member_counts();
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(jsonb_build_object(
      'role_code', d.role_code, 'name', d.name, 'who', d.who, 'device', d.device,
      'editable', d.editable, 'version', d.version,
      'item_keys', CASE WHEN d.role_code = 'COMPANY_ADMIN'
        THEN coalesce((SELECT jsonb_agg(i.item_key ORDER BY i.category, i.item_key) FROM farm.permission_items i), '[]'::jsonb)
        ELSE coalesce((SELECT jsonb_agg(r.item_key ORDER BY r.item_key) FROM farm.role_default_items r
                       WHERE r.role_code = d.role_code), '[]'::jsonb) END,
      'people_count', coalesce((counts #>> ARRAY[d.role_code, 'people_count'])::bigint, 0),
      'company_count', coalesce((counts #>> ARRAY[d.role_code, 'company_count'])::bigint, 0)
    ) ORDER BY d.sort, d.role_code)
    FROM farm.role_definitions d), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.list_role_definitions() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.list_role_definitions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.list_role_definitions() TO huahai_admin_login;

-- ── 试算（不写入） ─────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.preview_role_defaults(
    p_role text, p_items text[], p_expected_version bigint,
    p_name text DEFAULT NULL, p_who text DEFAULT NULL, p_device text DEFAULT NULL) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  change jsonb;
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  change := admin_rpc.role_defaults_change(p_role, p_items, p_expected_version, p_name, p_who, p_device, false);
  RETURN jsonb_build_object('version', change -> 'version', 'added', change -> 'added', 'removed', change -> 'removed',
    'people_count', change -> 'people_count', 'company_count', change -> 'company_count');
END
$$;
ALTER FUNCTION admin_rpc.preview_role_defaults(text, text[], bigint, text, text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.preview_role_defaults(text, text[], bigint, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.preview_role_defaults(text, text[], bigint, text, text, text) TO huahai_admin_login;

-- ── 改职责默认 ────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.update_role_defaults(
    p_role text, p_items text[], p_expected_version bigint, p_command_id uuid,
    p_name text DEFAULT NULL, p_who text DEFAULT NULL, p_device text DEFAULT NULL) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  payload_hash character(64);
  cached jsonb;
  change jsonb;
  wanted text[];
  added text[];
  removed text[];
  new_version bigint;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_command_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  -- 幂等：同一操作编号重放返回第一次结果；内容不同报 IDEMPOTENCY_KEY_REUSED。
  key_hash := encode(public.digest('role.defaults.update:' || p_command_id::text, 'sha256'), 'hex');
  payload_hash := encode(public.digest(jsonb_build_object('role', p_role,
    'items', (SELECT coalesce(jsonb_agg(DISTINCT k ORDER BY k), '[]'::jsonb) FROM unnest(p_items) k),
    'expected_version', p_expected_version, 'name', btrim(coalesce(p_name, '')),
    'who', btrim(coalesce(p_who, '')), 'device', btrim(coalesce(p_device, '')))::text, 'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, 'role.defaults.update', key_hash, payload_hash);
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  change := admin_rpc.role_defaults_change(p_role, p_items, p_expected_version, p_name, p_who, p_device, true);
  SELECT coalesce(array_agg(v), ARRAY[]::text[]) INTO wanted FROM jsonb_array_elements_text(change -> 'items') v;
  SELECT coalesce(array_agg(v), ARRAY[]::text[]) INTO added FROM jsonb_array_elements_text(change -> 'added') v;
  SELECT coalesce(array_agg(v), ARRAY[]::text[]) INTO removed FROM jsonb_array_elements_text(change -> 'removed') v;

  DELETE FROM farm.role_default_items r WHERE r.role_code = p_role AND r.item_key = ANY (removed);
  INSERT INTO farm.role_default_items(role_code, item_key) SELECT p_role, k FROM unnest(added) k;
  UPDATE farm.role_definitions d
  SET version = d.version + 1, name = change ->> 'name', who = change ->> 'who', device = change ->> 'device'
  WHERE d.role_code = p_role
  RETURNING d.version INTO new_version;
  INSERT INTO farm.role_default_events(role_code, version, added, removed, actor, name_from, name_to)
  VALUES (p_role, new_version, added, removed, actor,
    CASE WHEN change ->> 'name' <> change ->> 'name_before' THEN change ->> 'name_before' END,
    CASE WHEN change ->> 'name' <> change ->> 'name_before' THEN change ->> 'name' END);

  result := jsonb_build_object('version', new_version, 'added', change -> 'added', 'removed', change -> 'removed',
    'people_count', change -> 'people_count', 'company_count', change -> 'company_count');
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_build_object('route_key', 'role.defaults.update', 'idempotency_key_hash', key_hash,
      'audit_event', jsonb_build_object('trace_id', p_command_id, 'occurred_at', now())),
    'role_definition', p_role, jsonb_build_object('version', p_expected_version, 'items', change -> 'current',
      'name', change ->> 'name_before'),
    jsonb_build_object('version', new_version, 'items', to_jsonb(wanted), 'name', change ->> 'name'));
  PERFORM admin_rpc.finish_idempotent_write(actor, 'role.defaults.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.update_role_defaults(text, text[], bigint, uuid, text, text, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.update_role_defaults(text, text[], bigint, uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.update_role_defaults(text, text[], bigint, uuid, text, text, text) TO huahai_admin_login;

-- ── 修改记录 ──────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.list_role_default_events(p_role text, p_limit integer DEFAULT 20) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.role_definitions d WHERE d.role_code = p_role) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(row_value ORDER BY event_id DESC) FROM (
      SELECT e.event_id, jsonb_strip_nulls(jsonb_build_object(
        'at', e.at,
        'actor_name', coalesce(nullif(btrim(u.display_name), ''), '平台超级管理员'),
        'added', to_jsonb(ARRAY(SELECT coalesce(i.label, k) FROM unnest(e.added) WITH ORDINALITY a(k, n)
                                LEFT JOIN farm.permission_items i ON i.item_key = a.k ORDER BY a.n)),
        'removed', to_jsonb(ARRAY(SELECT coalesce(i.label, k) FROM unnest(e.removed) WITH ORDINALITY a(k, n)
                                  LEFT JOIN farm.permission_items i ON i.item_key = a.k ORDER BY a.n)),
        'renamed', CASE WHEN e.name_to IS NOT NULL THEN jsonb_build_object('from', e.name_from, 'to', e.name_to) END
      )) AS row_value
      FROM farm.role_default_events e
      LEFT JOIN iam.admin_users u ON u.user_id = e.actor
      WHERE e.role_code = p_role
      ORDER BY e.event_id DESC
      LIMIT least(greatest(coalesce(p_limit, 20), 1), 100)
    ) recent), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.list_role_default_events(text, integer) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.list_role_default_events(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.list_role_default_events(text, integer) TO huahai_admin_login;

COMMIT;
