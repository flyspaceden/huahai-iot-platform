-- 回退 077_insurer_display_accounts：admin_rpc.insurer_screen_identity 与 farm.insurer_can_read_unit 还原为 075 的原文、
-- admin_rpc.insurer_update 与 admin_rpc.insurer_json 还原为 070 的原文、farm.insurer_alert_finish 还原为 076（最终修复版）的原文，
-- 属主与授权不变；删 admin_rpc.insurer_display_list / insurer_display_create / insurer_display_update /
-- insurer_display_set_password、farm.insurer_display_view、farm.current_insurer_display、farm.insurer_oa_mark_unsubscribed、
-- iam.insurer_display_item 和表 iam.insurer_display_accounts；通用账号管理的五个函数（update_admin_user、
-- create_user_role_change_request、create_user_access_change_request、apply_user_role_change_request、
-- set_function_permissions）删掉 077 包的一层、<名字>_before_077 改回原名并还回 huahai_admin_login 的执行权，
-- 删 admin_rpc.insurer_managed_account。
-- 回退会停用全部保险大屏幕账号：删表之前，表里登记的每个电脑账号 iam.admin_users.status 改为 DISABLED，并用
-- iam.login_record_revoke_sessions 作废它全部电脑会话（否则回退后它们是只有 VIEWER 角色、没有公司范围的普通账号，
-- 默认带后台只读）。账号行与角色保留不删。
-- 回退顺序：须先回代码（后台按 insurer_screen_identity 的 DISPLAY 放行保险接口、农事侧调 insurer_display_view），
-- 再执行本脚本；之后才能回退 076 / 075。若 077 之外还有函数引用本迁移的表或函数（更晚的迁移），本脚本拒绝执行。
-- 不涉及历史投影函数指纹契约。可重复执行（077 未执行时只把五个函数重写为同一原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：077 之外的函数若还引用这些表或函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'admin_rpc' AND p.proname IN (
      'insurer_display_list', 'insurer_display_create', 'insurer_display_update', 'insurer_display_set_password',
      'insurer_screen_identity', 'insurer_update', 'insurer_json'))
    AND NOT (n.nspname = 'farm' AND p.proname IN (
      'current_insurer_display', 'insurer_display_view', 'insurer_oa_mark_unsubscribed', 'insurer_can_read_unit',
      'insurer_alert_finish'))
    AND NOT (n.nspname = 'iam' AND p.proname = 'insurer_display_item')
    AND NOT (n.nspname = 'admin_rpc' AND p.proname = 'insurer_managed_account')
    AND (p.prosrc LIKE '%insurer_display_accounts%' OR p.prosrc LIKE '%insurer_display_item%'
         OR p.prosrc LIKE '%current_insurer_display%' OR p.prosrc LIKE '%insurer_display_view%'
         OR p.prosrc LIKE '%insurer_oa_mark_unsubscribed%' OR p.prosrc LIKE '%insurer_display_list%'
         OR p.prosrc LIKE '%insurer_display_create%' OR p.prosrc LIKE '%insurer_display_update%'
         OR p.prosrc LIKE '%insurer_display_set_password%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '077 回退被拒绝：这些函数仍依赖 077 的表或函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 停用全部登记的大屏幕账号并作废会话（表不在时跳过）
DO $$
BEGIN
  IF to_regclass('iam.insurer_display_accounts') IS NOT NULL THEN
    EXECUTE $q$
      UPDATE iam.admin_users u SET status = 'DISABLED' FROM iam.insurer_display_accounts d
      WHERE u.user_id = d.admin_user_id AND u.status <> 'DISABLED'$q$;
    EXECUTE $q$
      SELECT count(iam.login_record_revoke_sessions(d.admin_user_id, NULL, 'INSURER_DISPLAY_RETIRED'))
      FROM iam.insurer_display_accounts d$q$;
    -- 自检：执行者不能绕过 iam.admin_users 的行级安全时上面的 UPDATE 会静默改 0 行（行被藏起来时 NOT EXISTS 为真，
    -- 这里拒绝而不是放过），删表后它们就成了带后台只读的普通账号
    IF EXISTS (SELECT 1 FROM iam.insurer_display_accounts d
               WHERE NOT EXISTS (SELECT 1 FROM iam.admin_users u
                                 WHERE u.user_id = d.admin_user_id AND u.status = 'DISABLED')) THEN
      RAISE EXCEPTION '077 回退被拒绝：有大屏幕账号没能停用（执行者须能绕过 iam.admin_users 的行级安全，见部署说明 §10.7.4(d)）'
        USING ERRCODE = '42501';
    END IF;
  END IF;
END $$;

-- ── 075 原文：电脑账号的保险身份 ─────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_screen_identity(p_admin_user uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT pg_catalog.jsonb_build_object('insurer', (
    SELECT pg_catalog.jsonb_build_object('insurer_id', i.insurer_id, 'name', i.name)
    FROM farm.insurer_members m
    JOIN farm.insurers i ON i.insurer_id = m.insurer_id
    JOIN farm.business_users b ON b.user_id = m.user_id
    WHERE m.user_id = a.user_id AND m.status = 'ACTIVE' AND i.status = 'ACTIVE' AND b.status = 'ACTIVE'
    ORDER BY m.insurer_member_id
    LIMIT 1))
  FROM iam.insurer_screen_accounts a
  WHERE a.admin_user_id = p_admin_user
$$;
ALTER FUNCTION admin_rpc.insurer_screen_identity(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_screen_identity(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_screen_identity(uuid) TO huahai_admin_login;

-- ── 075 原文：保险查看上下文能否读这个单元 ───────────────────────────────────────────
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
           OR (pg_catalog.current_setting('farm.platform_super_admin', true) = 'true'
               AND nullif(pg_catalog.current_setting('farm.admin_id', true), '') IS NOT NULL)))
$$;
ALTER FUNCTION farm.insurer_can_read_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_can_read_unit(uuid)
  TO huahai_farm_iot_read_owner, huahai_farm_runtime, huahai_farm_water_read_owner;

-- ── 070 原文：Insurer 返回形状 ─────────────────────────────────────────────────────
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

-- ── 070 原文：改保险公司 ───────────────────────────────────────────────────────────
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

-- ── 076 原文：回写发送结果 ─────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.insurer_alert_finish(
    p_delivery uuid, p_status text, p_reason text, p_message_id text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  d farm.insurer_alert_deliveries%ROWTYPE;
BEGIN
  IF p_status IS NULL OR p_status NOT IN ('SENT', 'FAILED') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF farm.company() IS NULL THEN RETURN; END IF;
  SELECT * INTO d FROM farm.insurer_alert_deliveries x
  WHERE x.delivery_id = p_delivery AND x.organization_id = farm.company() AND x.status = 'SENDING'
  FOR UPDATE;
  IF NOT FOUND THEN RETURN; END IF;

  IF p_status = 'SENT' THEN
    UPDATE farm.insurer_alert_deliveries x
    SET status = 'SENT', reason_code = NULL, provider_message_id = left(p_message_id, 200), next_attempt_at = NULL,
        updated_at = now()
    WHERE x.delivery_id = d.delivery_id;
    RETURN;
  END IF;

  -- 小程序发送失败：把这次扣掉的订阅额度还回去
  IF d.channel = 'MINIAPP' AND d.credit_grant_id IS NOT NULL THEN
    UPDATE farm.insurer_alert_subscriptions s SET available = s.available + 1
    WHERE s.user_id = d.user_id AND s.grant_id = d.credit_grant_id AND s.template_id = d.credit_template_id;
  END IF;
  UPDATE farm.insurer_alert_deliveries x
  SET status = 'FAILED', reason_code = left(p_reason, 64), provider_message_id = left(p_message_id, 200),
      next_attempt_at = CASE WHEN p_reason = 'NOT_CONFIGURED' THEN NULL ELSE now() + interval '60 seconds' END,
      credit_grant_id = NULL, credit_template_id = NULL, updated_at = now()
  WHERE x.delivery_id = d.delivery_id;
END
$$;
ALTER FUNCTION farm.insurer_alert_finish(uuid, text, text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.insurer_alert_finish(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.insurer_alert_finish(uuid, text, text, text) TO huahai_farm_runtime;

-- 通用账号管理的五个函数：删掉 077 包的一层，<名字>_before_077 改回原名、还回 huahai_admin_login 的执行权
-- （原文与属主本来就没动；未改名过时跳过）
DO $$
DECLARE
  f record;
BEGIN
  FOR f IN SELECT * FROM (VALUES
    ('update_admin_user', 'uuid, bigint, text, text, jsonb'),
    ('create_user_role_change_request', 'uuid, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb'),
    ('create_user_access_change_request',
     'uuid, text, text, uuid[], uuid[], timestamptz, text, bigint, timestamptz, jsonb'),
    ('apply_user_role_change_request', 'uuid, uuid, character, timestamptz, jsonb'),
    ('set_function_permissions', 'uuid, uuid, bigint, jsonb, text, text, uuid')) v(name, args)
  LOOP
    IF to_regprocedure(format('admin_rpc.%s_before_077(%s)', f.name, f.args)) IS NOT NULL THEN
      EXECUTE format('DROP FUNCTION IF EXISTS admin_rpc.%I(%s)', f.name, f.args);
      EXECUTE format('ALTER FUNCTION admin_rpc.%I(%s) RENAME TO %I', f.name || '_before_077', f.args, f.name);
      EXECUTE format('GRANT EXECUTE ON FUNCTION admin_rpc.%I(%s) TO huahai_admin_login', f.name, f.args);
    END IF;
  END LOOP;
END $$;
DROP FUNCTION IF EXISTS admin_rpc.insurer_managed_account(uuid);

DROP FUNCTION IF EXISTS admin_rpc.insurer_display_set_password(uuid, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_display_update(uuid, jsonb, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_display_create(uuid, text, text, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_display_list(uuid);
DROP FUNCTION IF EXISTS farm.insurer_display_view();
DROP FUNCTION IF EXISTS farm.current_insurer_display();
DROP FUNCTION IF EXISTS farm.insurer_oa_mark_unsubscribed(uuid);
DROP FUNCTION IF EXISTS iam.insurer_display_item(iam.insurer_display_accounts);

-- 删表会一并删掉其上的索引、约束、策略与授权
DROP TABLE IF EXISTS iam.insurer_display_accounts;

COMMIT;
