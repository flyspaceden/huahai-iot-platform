-- 027：管理员在电脑后台改成员的姓名、改“没登录过”的人的手机号（用户决定 2026-11-24）。
--   姓名：存在人身上（farm.business_users.display_name），改了同步到他的成员影子账号；
--         这个人还在别的公司在用时只有平台超管能改（同 019 解绑微信的规则），免得一家公司改了别家看到的名字。
--   手机号：只限从没登录过的人（手机号没验证、没绑微信、没有电脑账号、从没在别的公司待过），用来纠正填错的号；
--         新号必须没人用（member_phone_outcome = NEW）。登录过的人只能本人在小程序里换。
--   “场长只能管本基地的人 / 不能改超管”等由 Python 闸门（member_authority.check_target）先查。
-- 不改任何已有函数，不涉及历史投影函数指纹契约。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE OR REPLACE FUNCTION farm.edit_member_profile(p_membership uuid, p_name text, p_phone text)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  target uuid;
  old_phone text;
  member_status text;
  person farm.business_users%ROWTYPE;
  name_value text := pg_catalog.btrim(p_name);
  name_changed boolean := false;
  phone_changed boolean := false;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION 'HUAI_REASON:CLAIM_UNAVAILABLE';
  END IF;
  IF NOT farm.current_actor_can_manage_members() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF p_name IS NOT NULL AND (name_value = '' OR pg_catalog.length(name_value) > 40) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF p_phone IS NOT NULL AND p_phone !~ '^\+861[3-9][0-9]{9}$' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT m.user_id, m.status INTO target, member_status FROM farm.company_memberships m
  WHERE m.organization_id = farm.company() AND m.membership_id = p_membership;
  IF target IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF target = farm.actor() THEN RAISE EXCEPTION 'HUAI_REASON:CANNOT_CHANGE_SELF'; END IF;
  -- 加锁顺序与 019 一致：手机号（新旧两个号按字典序）→ 人与新号主人的行（按 user_id 顺序）
  SELECT b.phone INTO old_phone FROM farm.business_users b WHERE b.user_id = target;
  IF p_phone IS NOT NULL THEN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || x, 0))
    FROM (SELECT DISTINCT v AS x FROM pg_catalog.unnest(ARRAY[p_phone, old_phone]) v WHERE v IS NOT NULL ORDER BY 1) k;
  END IF;
  PERFORM 1 FROM farm.business_users b
  WHERE b.user_id = target OR (p_phone IS NOT NULL AND b.phone = p_phone) ORDER BY b.user_id FOR UPDATE;
  SELECT * INTO person FROM farm.business_users b WHERE b.user_id = target;
  IF p_phone IS NOT NULL AND person.phone IS DISTINCT FROM old_phone THEN
    RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';  -- 号码刚被别处改过：重新读取再改
  END IF;

  IF p_name IS NOT NULL AND person.display_name IS DISTINCT FROM name_value THEN
    IF NOT farm.current_actor_is_platform_super_admin() AND (
         EXISTS (SELECT 1 FROM farm.company_memberships m
                 WHERE m.user_id = target AND m.organization_id <> farm.company() AND m.status = 'ACTIVE')
      OR EXISTS (SELECT 1 FROM farm.company_permission_owners o
                 WHERE o.user_id = target AND o.organization_id <> farm.company() AND o.state = 'ACTIVE')
      OR EXISTS (SELECT 1 FROM iam.company_permission_owners o
                 WHERE o.user_id = person.linked_admin_user_id AND o.organization_id <> farm.company()
                   AND o.state = 'ACTIVE')) THEN
      RAISE EXCEPTION 'HUAI_REASON:PERSON_ACTIVE_ELSEWHERE';
    END IF;
    name_changed := true;
  END IF;

  IF p_phone IS NOT NULL AND person.phone IS DISTINCT FROM p_phone THEN
    -- 停用 / 移出的人先恢复（恢复时号码已让人的，走 019 的补新号流程）
    IF member_status <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:MEMBER_NOT_ACTIVE'; END IF;
    IF person.phone_verified_at IS NOT NULL OR person.linked_admin_user_id IS NOT NULL
       OR EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = target)
       OR EXISTS (SELECT 1 FROM farm.app_sessions s WHERE s.user_id = target)
       OR EXISTS (SELECT 1 FROM farm.company_memberships m
                  WHERE m.user_id = target AND m.organization_id <> farm.company()) THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_LOCKED_AFTER_LOGIN';
    END IF;
    IF farm.member_phone_outcome(farm.company(), p_phone) ->> 'outcome' <> 'NEW' THEN
      RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
    END IF;
    phone_changed := true;
  END IF;

  IF name_changed OR phone_changed THEN
    -- 与 019 restore_member_phone 一样以本人身份写（人表的行级规则 / 审计按本人记）
    PERFORM pg_catalog.set_config('farm.actor_id', target::text, true);
    UPDATE farm.business_users b
    SET display_name = CASE WHEN name_changed THEN name_value ELSE b.display_name END,
        phone = CASE WHEN phone_changed THEN p_phone ELSE b.phone END,
        phone_verified_at = CASE WHEN phone_changed THEN NULL ELSE b.phone_verified_at END,
        version = b.version + 1
    WHERE b.user_id = target;
    PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
    IF name_changed AND person.linked_admin_user_id IS NOT NULL THEN
      PERFORM admin_rpc.sync_shadow_display_name(person.linked_admin_user_id, name_value);
    END IF;
  END IF;
  RETURN jsonb_build_object('user_id', target, 'name_changed', name_changed, 'phone_changed', phone_changed);
END
$$;
ALTER FUNCTION farm.edit_member_profile(uuid, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.edit_member_profile(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.edit_member_profile(uuid, text, text) TO huahai_farm_runtime;

COMMIT;
