-- 回退 074_insurer_phase2：farm.insurer_can_read_unit 还原为 072 的原文（经 farm.insurer_grant_unit_rows 展开），
-- admin_rpc.insurer_member_add / insurer_member_update 还原为 070 的原文（属主与授权不变）；
-- 删 admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) 与三个内部辅助 farm.insurer_person_stop_sessions /
-- insurer_person_unbind_wechat / insurer_person_withdraw_joins。
-- 不动任何数据：已作废的会话、已删的微信身份、已撤回的加入申请都不恢复。
-- 回退顺序：须先回代码（后台“解除微信绑定”会调用新函数），再执行本脚本；之后才能回退 073 / 072 / 071 / 070。
-- 075 或 076 还在时拒绝执行。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：075 或 076 还在时拒绝（075 改写过 insurer_can_read_unit，076 的 insurer_member_unbind_wechat
-- 调用本脚本要删的 farm.insurer_person_unbind_wechat），须先回退 076、075
DO $$
BEGIN
  IF to_regclass('iam.insurer_screen_accounts') IS NOT NULL OR to_regclass('farm.insurer_alert_deliveries') IS NOT NULL THEN
    RAISE EXCEPTION '074 回退被拒绝：075 或 076 仍在库里，先回退 076、075' USING ERRCODE = '55000';
  END IF;
END $$;

-- 回退顺序守卫：077 还在时拒绝（077 的 admin_rpc.insurer_update 调用本脚本要删的 farm.insurer_person_stop_sessions），
-- 须先回退 077
DO $$
BEGIN
  IF to_regclass('iam.insurer_display_accounts') IS NOT NULL THEN
    RAISE EXCEPTION '074 回退被拒绝：077 仍在库里，先回退 077' USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS admin_rpc.insurer_member_unbind_wechat(uuid, jsonb);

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

DROP FUNCTION IF EXISTS farm.insurer_person_stop_sessions(uuid);
DROP FUNCTION IF EXISTS farm.insurer_person_unbind_wechat(uuid);
DROP FUNCTION IF EXISTS farm.insurer_person_withdraw_joins(uuid);

COMMIT;
