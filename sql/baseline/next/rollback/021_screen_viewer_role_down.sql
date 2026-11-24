-- 回退 021_screen_viewer_role：原样恢复 farm.role_allows_backend（013 原文）、iam.farm_member_permission（015 原文）、
-- farm.add_member_by_phone（019 原文），删“只看大屏”职责行与默认项，职责码约束恢复为 7 个职责（成员表仍兼容 PHOTO_MANAGER）。
-- 有成员关系（含已停用 / 离开的）用着 SCREEN_VIEWER 时拒绝回退（HUAI_REASON:SCREEN_VIEWER_ROLLBACK_BLOCKED）：
-- 先由人决定这些人改成哪个职责，不在回退里悄悄改人。可重复执行。
BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.role_code = 'SCREEN_VIEWER')
     OR EXISTS (SELECT 1 FROM farm.role_default_events e WHERE e.role_code = 'SCREEN_VIEWER') THEN
    RAISE EXCEPTION 'HUAI_REASON:SCREEN_VIEWER_ROLLBACK_BLOCKED';
  END IF;
END
$$;

-- 013 原文
CREATE OR REPLACE FUNCTION farm.role_allows_backend(p_role text, p_code text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (SELECT 1 FROM farm.role_definitions d WHERE d.role_code = p_role)
    AND (p_code = ANY (ARRAY['surface.backend.access', 'organization:read', 'station:read'])
      OR EXISTS (
        SELECT 1 FROM farm.permission_items i
        WHERE (p_code = ANY (i.backend_codes) OR p_code = ANY (i.backend_implied))
          AND (p_role = 'COMPANY_ADMIN' OR EXISTS (
            SELECT 1 FROM farm.role_default_items r WHERE r.role_code = p_role AND r.item_key = i.item_key))))
$$;
ALTER FUNCTION farm.role_allows_backend(text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.role_allows_backend(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.role_allows_backend(text, text) TO huahai_farm_runtime, huahai_admin_rpc_owner;

-- 015 原文
CREATE OR REPLACE FUNCTION iam.farm_member_permission(target uuid, org uuid, code text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  WITH member AS (
    SELECT m.organization_id, m.membership_id,
           CASE WHEN m.role_code = 'COMPANY_ADMIN' THEN 'MANAGER' ELSE m.role_code END AS role_code
    FROM farm.business_users b
    JOIN farm.company_memberships m ON m.user_id = b.user_id
    JOIN iam.admin_users a ON a.user_id = b.linked_admin_user_id
    WHERE b.linked_admin_user_id = target AND m.organization_id = org
      AND b.status = 'ACTIVE' AND m.status = 'ACTIVE' AND a.status = 'ACTIVE'
      AND iam.is_member_shadow_account(target)
      AND NOT EXISTS (SELECT 1 FROM iam.company_permission_owners o
                      WHERE o.organization_id = org AND o.user_id = target AND o.state = 'ACTIVE')
    ORDER BY m.membership_id
    LIMIT 1
  )
  SELECT CASE
    WHEN code IS NULL THEN NULL
    WHEN EXISTS (SELECT 1 FROM iam.function_permission_catalog c WHERE c.permission_code = code AND c.platform_only)
      THEN false
    ELSE coalesce(
      (SELECT o.allowed FROM farm.member_permission_overrides o
       WHERE o.organization_id = member.organization_id AND o.membership_id = member.membership_id
         AND o.permission_code = code),
      CASE WHEN EXISTS (
        SELECT 1 FROM farm.member_permission_overrides o
        JOIN farm.permission_items i ON o.permission_code = ANY (i.backend_codes)
        WHERE o.organization_id = member.organization_id AND o.membership_id = member.membership_id
          AND o.allowed AND code = ANY (i.backend_implied)) THEN true END,
      farm.role_allows_backend(member.role_code, code))
  END
  FROM member
$$;
ALTER FUNCTION iam.farm_member_permission(uuid, uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.farm_member_permission(uuid, uuid, text) FROM PUBLIC;

-- 019 原文
CREATE OR REPLACE FUNCTION farm.add_member_by_phone(
    p_display_name text, p_phone text, p_role text, p_scope_mode text, p_if_stopped text)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  org uuid := farm.company();
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  judged jsonb;
  outcome text;
  person_id uuid;
  member_id uuid;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_role = 'COMPANY_ADMIN' THEN RAISE EXCEPTION 'HUAI_REASON:SUPER_ADMIN_ROLE_RESERVED'; END IF;
  IF p_phone IS NULL OR p_phone !~ '^\+861[3-9][0-9]{9}$'
     OR p_display_name IS NULL OR pg_catalog.btrim(p_display_name) = '' OR pg_catalog.length(pg_catalog.btrim(p_display_name)) > 40
     OR p_role IS NULL OR p_role NOT IN ('MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER')
     OR p_scope_mode IS NULL OR p_scope_mode NOT IN ('SCOPED', 'ALL_COMPANY')
     OR (p_if_stopped IS NOT NULL AND p_if_stopped NOT IN ('RESTORE', 'NEW_PERSON')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || p_phone, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.phone = p_phone FOR UPDATE;
  judged := farm.member_phone_outcome(org, p_phone);
  outcome := judged ->> 'outcome';

  IF outcome = 'ACTIVE_HERE' THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_ACTIVE_HERE'; END IF;
  IF outcome = 'STOPPED' AND p_if_stopped IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_STOPPED_CHOICE_REQUIRED';
  END IF;
  IF outcome = 'STOPPED' AND p_if_stopped = 'NEW_PERSON' AND NOT (judged ->> 'can_be_new_person')::boolean THEN
    RAISE EXCEPTION 'HUAI_REASON:NEW_PERSON_NOT_ALLOWED';
  END IF;
  -- 用户决定 6：号码的旧主人从没在本公司待过（只在别家公司待过、都已停用）→ 只有公司超管 / 平台超管能选“是另一个人”
  IF outcome = 'STOPPED' AND p_if_stopped = 'NEW_PERSON' AND judged ->> 'membership_id' IS NULL
     AND NOT farm.current_actor_is_company_permission_owner() AND NOT farm.current_actor_is_platform_super_admin() THEN
    RAISE EXCEPTION 'HUAI_REASON:NEW_PERSON_SUPER_ADMIN_ONLY';
  END IF;

  IF outcome = 'STOPPED' AND p_if_stopped = 'RESTORE' THEN
    person_id := (judged ->> 'user_id')::uuid;
    PERFORM pg_catalog.set_config('farm.actor_id', person_id::text, true);
    UPDATE farm.business_users b SET status = 'ACTIVE', version = b.version + 1
    WHERE b.user_id = person_id AND b.status <> 'ACTIVE';
    PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
    member_id := (judged ->> 'membership_id')::uuid;
    IF member_id IS NOT NULL THEN
      UPDATE farm.company_memberships m
      SET status = 'ACTIVE', role_code = p_role, scope_mode = p_scope_mode, revoked_at = NULL,
          version = m.version + 1
      WHERE m.organization_id = org AND m.membership_id = member_id;
    ELSE
      INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
      VALUES (org, person_id, p_role, p_scope_mode, 'ACTIVE') RETURNING membership_id INTO member_id;
    END IF;
    RETURN jsonb_build_object('membership_id', member_id, 'user_id', person_id, 'outcome', 'RESTORED');
  END IF;

  IF outcome = 'SAME_PERSON' THEN
    person_id := (judged ->> 'user_id')::uuid;
    INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
    VALUES (org, person_id, p_role, p_scope_mode, 'ACTIVE') RETURNING membership_id INTO member_id;
    RETURN jsonb_build_object('membership_id', member_id, 'user_id', person_id, 'outcome', 'ADDED_EXISTING');
  END IF;

  -- NEW，或 STOPPED + NEW_PERSON（先清掉旧人的号码）
  person_id := gen_random_uuid();
  IF outcome = 'STOPPED' THEN
    PERFORM farm.release_person_phone((judged ->> 'user_id')::uuid, person_id, 'RETIRE');
  END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', person_id::text, true);
  INSERT INTO farm.business_users(user_id, display_name, phone)
  VALUES (person_id, pg_catalog.btrim(p_display_name), p_phone);
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
  INSERT INTO farm.company_memberships(organization_id, user_id, role_code, scope_mode, status)
  VALUES (org, person_id, p_role, p_scope_mode, 'ACTIVE') RETURNING membership_id INTO member_id;
  RETURN jsonb_build_object('membership_id', member_id, 'user_id', person_id,
    'outcome', CASE WHEN outcome = 'STOPPED' THEN 'NEW_PERSON' ELSE 'CREATED' END);
END
$$;
ALTER FUNCTION farm.add_member_by_phone(text, text, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.add_member_by_phone(text, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.add_member_by_phone(text, text, text, text, text) TO huahai_farm_runtime;

DELETE FROM farm.role_default_items r WHERE r.role_code = 'SCREEN_VIEWER';
DELETE FROM farm.role_definitions d WHERE d.role_code = 'SCREEN_VIEWER';

ALTER TABLE farm.role_definitions DROP CONSTRAINT IF EXISTS role_definitions_code_check;
ALTER TABLE farm.role_definitions ADD CONSTRAINT role_definitions_code_check CHECK (role_code = ANY (ARRAY[
  'COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER']));

ALTER TABLE farm.company_memberships DROP CONSTRAINT IF EXISTS company_memberships_role_code_check;
ALTER TABLE farm.company_memberships ADD CONSTRAINT company_memberships_role_code_check
  CHECK (role_code = ANY (ARRAY['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT',
                                'OBSERVER', 'PHOTO_MANAGER']));

COMMIT;
