-- 074：保险公司查看授权第 2 期——查看层补强（计划 docs/plans/INSURER_ACCESS_PHASE2_PLAN_20261129.md Task 1，
--   设计 docs/plans/INSURER_ACCESS_DESIGN_20261128.md；第 1 期终审第六节第 3 条与“查实的现状”第 11 条）。
--
--   改写（CREATE OR REPLACE，签名、属主、授权都不变）：
--   farm.insurer_can_read_unit(target uuid)   语义同 072，改成定点查：先按 target 找到单元、基地、公司（都在用，公司是
--                                             水产养殖类型），再查这家保险公司（事务设置项 farm.insurer_id，在用）有没有
--                                             此刻生效（ACTIVE 且 valid_from <= now() < valid_until）、覆盖它的授权
--                                             （UNITS 授权的 insurer_grant_units 里有这个单元，或 STATIONS 授权的
--                                             insurer_grant_stations 里有它的基地）。不再调 farm.insurer_grant_unit_rows
--                                             （那是把这家保险公司的全部授权展开一遍）。人员 / 平台超管那一段原样保留。
--   admin_rpc.insurer_member_update            状态从 ACTIVE 改成 SUSPENDED 时，作废这个人全部未作废的 farm.app_sessions；
--                                             他关联的电脑账号是成员影子账号时，一并作废电脑会话（同 018）。
--   admin_rpc.insurer_member_add               加人（含恢复本家已停用的人）成功后，把这个人在各养殖公司 PENDING 的
--                                             farm.company_join_requests 改成 WITHDRAWN（version + 1，同本人撤回申请）。
--
--   新函数：
--   admin_rpc.insurer_member_unbind_wechat(p_member_id uuid, command_value jsonb) RETURNS jsonb
--                                             后台“解除微信绑定”：删这个人的 farm.wechat_identities、作废他全部小程序会话
--                                             （同 019 farm.unbind_member_wechat：不动手机号与电脑登录，记认领事件 UNBIND），
--                                             返回 Member。开头 admin_rpc.role_settings_actor()；幂等和审计同
--                                             insurer_member_update（route_key insurer.member.unbind_wechat）。
--                                             属主 huahai_admin_rpc_owner，只授 huahai_admin_login。
--   内部辅助（属主 huahai_owner：后台函数属主没有改会话 / 微信身份 / 加入申请的表权限，这几张表还开着行级安全；
--   同 070 farm.insurer_grant_unit_rows 的做法，只授 EXECUTE 给 huahai_admin_rpc_owner；目标必须是保险公司的人）：
--   farm.insurer_person_stop_sessions(p_user uuid)       作废小程序会话 + 成员影子账号的电脑会话（018 写法）
--   farm.insurer_person_unbind_wechat(p_user uuid) RETURNS integer   删微信身份 + 作废小程序会话（019 写法），返回删掉几个
--   farm.insurer_person_withdraw_joins(p_user uuid)       PENDING 加入申请 → WITHDRAWN
--   跨人写会话行时按 012 / 019 写法临时 set_config('farm.actor_id') 为目标人，结束前切回。
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC；不授 BYPASSRLS。
-- 依赖 018（iam.is_member_shadow_account 已授 huahai_owner）、070、072。不改表结构；不改 farm.can_read_unit，
-- 不在历史投影函数指纹契约内（insurer_can_read_unit 不在契约函数表里）。
-- 只改函数、不改已有数据，可重复执行。回退：sql/baseline/next/rollback/074_insurer_phase2_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 保险查看上下文能否读这个单元（定点查） ───────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_can_read_unit(target uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (
    SELECT 1
    FROM farm.production_units u
    JOIN iot.stations s ON s.station_id = u.station_id AND s.organization_id = u.organization_id
     AND s.status = 'ACTIVE'
    JOIN iot.organizations o ON o.organization_id = u.organization_id
     AND o.status = 'ACTIVE' AND o.business_type = 'AQUACULTURE'
    JOIN farm.insurers i ON i.insurer_id = nullif(pg_catalog.current_setting('farm.insurer_id', true), '')::uuid
     AND i.status = 'ACTIVE'
    WHERE u.unit_id = target AND u.status = 'ACTIVE'
      AND (EXISTS (SELECT 1 FROM farm.insurer_grant_units gu
                   JOIN farm.insurer_grants g ON g.grant_id = gu.grant_id
                   WHERE gu.unit_id = u.unit_id AND g.insurer_id = i.insurer_id
                     AND g.organization_id = u.organization_id AND g.scope_mode = 'UNITS' AND g.status = 'ACTIVE'
                     AND g.valid_from <= now() AND now() < g.valid_until)
        OR EXISTS (SELECT 1 FROM farm.insurer_grant_stations gs
                   JOIN farm.insurer_grants g ON g.grant_id = gs.grant_id
                   WHERE gs.station_id = u.station_id AND g.insurer_id = i.insurer_id
                     AND g.organization_id = u.organization_id AND g.scope_mode = 'STATIONS' AND g.status = 'ACTIVE'
                     AND g.valid_from <= now() AND now() < g.valid_until))
      AND (EXISTS (SELECT 1 FROM farm.insurer_members m
                   WHERE m.insurer_id = i.insurer_id AND m.user_id = farm.actor() AND m.status = 'ACTIVE')
           OR pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'))
$$;
ALTER FUNCTION farm.insurer_can_read_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_can_read_unit(uuid)
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

-- ── 内部辅助：停用保险人员时作废他的会话（018 写法） ──────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_person_stop_sessions(p_user uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  admin_id uuid;
  previous_actor text := pg_catalog.current_setting('farm.actor_id', true);
  stopped_at timestamptz := pg_catalog.now();
BEGIN
  IF p_user IS NULL OR NOT EXISTS (SELECT 1 FROM farm.insurer_members m WHERE m.user_id = p_user) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  PERFORM pg_catalog.set_config('farm.actor_id', p_user::text, true);
  UPDATE farm.app_sessions s SET revoked_at = stopped_at WHERE s.user_id = p_user AND s.revoked_at IS NULL;
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(previous_actor, ''), true);

  SELECT b.linked_admin_user_id INTO admin_id FROM farm.business_users b WHERE b.user_id = p_user;
  IF admin_id IS NOT NULL AND iam.is_member_shadow_account(admin_id) THEN
    UPDATE iam.admin_sessions s SET revoked_at = coalesce(s.revoked_at, greatest(stopped_at, s.issued_at)),
      revoke_reason = coalesce(s.revoke_reason, 'MEMBER_STOPPED')
    WHERE s.user_id = admin_id AND s.revoked_at IS NULL;
    UPDATE iam.admin_session_tokens t SET revoked_at = coalesce(t.revoked_at, greatest(stopped_at, t.issued_at))
    FROM iam.admin_sessions s
    WHERE s.session_id = t.session_id AND s.user_id = admin_id AND t.revoked_at IS NULL;
  END IF;
END
$$;
ALTER FUNCTION farm.insurer_person_stop_sessions(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_person_stop_sessions(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_person_stop_sessions(uuid) TO huahai_admin_rpc_owner;

-- ── 内部辅助：解除保险人员的微信绑定（019 farm.unbind_member_wechat 写法） ────────────────
CREATE OR REPLACE FUNCTION farm.insurer_person_unbind_wechat(p_user uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id text := pg_catalog.current_setting('farm.actor_id', true);
  removed uuid[];
BEGIN
  IF p_user IS NULL OR NOT EXISTS (SELECT 1 FROM farm.insurer_members m WHERE m.user_id = p_user) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = p_user FOR UPDATE;
  PERFORM pg_catalog.set_config('farm.actor_id', p_user::text, true);
  SELECT coalesce(pg_catalog.array_agg(w.identity_id ORDER BY w.identity_id), ARRAY[]::uuid[]) INTO removed
  FROM farm.wechat_identities w WHERE w.user_id = p_user;
  DELETE FROM farm.wechat_identities w WHERE w.user_id = p_user;
  UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = p_user AND s.revoked_at IS NULL;
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(me_id, ''), true);
  IF pg_catalog.cardinality(removed) > 0 THEN
    INSERT INTO farm.person_claim_events(outcome, from_user_id, to_user_id, removed_identity_ids)
    VALUES ('UNBIND', p_user, p_user, removed);
  END IF;
  RETURN pg_catalog.cardinality(removed);
END
$$;
ALTER FUNCTION farm.insurer_person_unbind_wechat(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_person_unbind_wechat(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_person_unbind_wechat(uuid) TO huahai_admin_rpc_owner;

-- ── 内部辅助：撤回保险人员在各养殖公司待处理的加入申请（同本人撤回：WITHDRAWN、version + 1） ──────
CREATE OR REPLACE FUNCTION farm.insurer_person_withdraw_joins(p_user uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF p_user IS NULL OR NOT EXISTS (SELECT 1 FROM farm.insurer_members m WHERE m.user_id = p_user) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  UPDATE farm.company_join_requests q SET status = 'WITHDRAWN', version = q.version + 1
  WHERE q.user_id = p_user AND q.status = 'PENDING';
END
$$;
ALTER FUNCTION farm.insurer_person_withdraw_joins(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_person_withdraw_joins(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_person_withdraw_joins(uuid) TO huahai_admin_rpc_owner;

-- ── 加人：070 原文 + 成功后撤回他在各养殖公司待处理的加入申请 ──────────────────────────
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
  -- 074：保险公司的人不再申请加入养殖公司；他在各家待处理的加入申请一并撤回
  PERFORM farm.insurer_person_withdraw_joins(person.user_id);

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

-- ── 改姓名 / 停用 / 恢复：070 原文 + 停用时作废会话 ──────────────────────────────────
-- 恢复为 ACTIVE 时重新检查：人已被平台停用、养殖公司在用人员、别家保险公司在用人员。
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
  -- 074：停用即退出——小程序会话全部作废，关联的成员影子账号的电脑会话一并作废
  IF v_status = 'SUSPENDED' AND member.status = 'ACTIVE' THEN
    PERFORM farm.insurer_person_stop_sessions(member.user_id);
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

-- ── 解除微信绑定（手机丢了）：删微信身份、作废小程序会话；不动手机号与电脑登录 ─────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_unbind_wechat(p_member_id uuid, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  member farm.insurer_members%ROWTYPE;
  v_phone text;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_member_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.member.unbind_wechat', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.member.unbind_wechat', key_hash,
    encode(public.digest(jsonb_build_object('member_id', p_member_id)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 先取手机号锁再锁行（与 insurer_member_add / update 同一顺序）
  SELECT b.phone INTO v_phone FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.insurer_member_id = p_member_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_phone IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || v_phone, 0));
  END IF;
  SELECT * INTO member FROM farm.insurer_members m WHERE m.insurer_member_id = p_member_id FOR UPDATE;
  before_value := admin_rpc.insurer_member_json(p_member_id);
  PERFORM farm.insurer_person_unbind_wechat(member.user_id);

  result := admin_rpc.insurer_member_json(p_member_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.member.unbind_wechat', key_hash, command_value,
    'insurer_member', p_member_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.member.unbind_wechat', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) TO huahai_admin_login;

COMMIT;
