-- 047：全平台“详细用药”开关（计划见 docs/plans/PLATFORM_DRUG_DETAIL_SWITCH_PLAN_20261128.md Task 1）。
--   把“详细用药”（剂量 / 疗程 / 不能用于 / 注意事项）开关从服务器配置文件改为数据库里的一个全平台设置：
--   平台超级管理员在电脑后台“平台开关”里切换，立即生效（农事侧每次请求读一次，不缓存），每次切换写修改记录。
--
--   farm.platform_settings                      全平台设置（目前只有 pathogen_drug_detail 一项），默认关；
--                                               种子行 ('pathogen_drug_detail', false) 只在缺行时写入，重复执行不覆盖已切换的值。
--   farm.platform_setting_events                修改记录（从开到关 / 从关到开、版本、原因 1–200 字、操作人），只追加
--                                               （授权上只给 INSERT / SELECT，另有触发器拒绝 UPDATE / DELETE）。
--   farm.pathogen_drug_detail_enabled()         农事侧读取：开关当前值；缺行按关闭（false）。SECURITY DEFINER，
--                                               只授 huahai_farm_runtime（运行账号对两张新表没有任何权限）。
--   admin_rpc.get_platform_settings()           平台开关页：各项当前值 + 最近 20 条修改记录（新在前）（只平台超管）
--   admin_rpc.set_platform_setting(p_key, p_enabled, p_expected_version, p_reason, command_value)
--                                               切换：锁行、核对版本、值没变拒绝、版本 +1、写修改记录与审计；
--                                               同一操作编号重放返回第一次结果（照 016 update_role_defaults）。
--     command_value（jsonb）：
--       command_id            操作编号（uuid，后台由 Idempotency-Key 经 uuid5 得到）；幂等键 = sha256('platform.setting.update:'||command_id)。
--       idempotency_key_hash  没有 command_id 时用它作幂等键（64 位十六进制，即通用 WriteCommand 的写法）。两者都没有 → VALIDATION_FAILED。
--       audit_event           可选：trace_id / occurred_at / remote_address / user_agent_hash 等原样写进审计；
--                             trace_id 缺省取 command_id，occurred_at 缺省取 now()。
--     原因码：非平台超管 → ROLE_FORBIDDEN（同 016 admin_rpc.role_settings_actor）；版本不对 VERSION_CONFLICT；
--       值没变 SETTING_UNCHANGED；参数 / 原因不合规（去首尾空格后 1–200 字）VALIDATION_FAILED；未知设置项 RESOURCE_NOT_FOUND；
--       同一操作编号换了内容 IDEMPOTENCY_KEY_REUSED。
--     审计：admin_rpc.write_success_audit，route_key platform.setting.update，object_type platform_setting，
--       object_id = 设置项 key，before / after 为 {enabled, version}。
-- 两张新表不开行级安全（全平台设置，不按公司隔离），不进 runtime.py 的表清单。
-- admin_rpc.* 属主 huahai_admin_rpc_owner，SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，
-- 两个对外函数只授 huahai_admin_login；补充授权只给 huahai_admin_rpc_owner（新表最小权限）。
-- 依赖 016（admin_rpc.role_settings_actor）与 005/011（幂等 / 审计辅助函数）。
-- 不改 farm.company()、iam.*、045 的 farm.koi_unit_telemetry，也不涉及历史投影函数指纹契约
-- （以上对象都不在 sql/postgresql/farm/150*、159*、160* 的契约清单内）。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/047_platform_drug_detail_switch_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 表 ───────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.platform_settings (
    setting_key text PRIMARY KEY
      CONSTRAINT platform_settings_setting_key_check CHECK (setting_key IN ('pathogen_drug_detail')),
    enabled boolean NOT NULL DEFAULT false,
    version bigint NOT NULL DEFAULT 1,
    updated_at timestamptz,
    updated_by uuid
);

CREATE TABLE IF NOT EXISTS farm.platform_setting_events (
    event_id bigserial PRIMARY KEY,
    setting_key text NOT NULL,
    enabled_from boolean NOT NULL,
    enabled_to boolean NOT NULL,
    version bigint NOT NULL,
    reason text NOT NULL
      CONSTRAINT platform_setting_events_reason_check CHECK (char_length(reason) BETWEEN 1 AND 200),
    actor uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS platform_setting_events_key_idx
    ON farm.platform_setting_events (setting_key, event_id DESC);

INSERT INTO farm.platform_settings (setting_key, enabled) VALUES ('pathogen_drug_detail', false)
ON CONFLICT DO NOTHING;

ALTER TABLE farm.platform_settings OWNER TO huahai_owner;
ALTER TABLE farm.platform_setting_events OWNER TO huahai_owner;
REVOKE ALL ON TABLE farm.platform_settings, farm.platform_setting_events FROM PUBLIC;
REVOKE ALL ON SEQUENCE farm.platform_setting_events_event_id_seq FROM PUBLIC;
-- 运行账号只能执行读取函数，不能直接读写两张表
REVOKE ALL ON TABLE farm.platform_settings, farm.platform_setting_events FROM huahai_farm_runtime;

-- 修改记录只追加
CREATE OR REPLACE FUNCTION farm.platform_setting_events_append_only() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  RAISE EXCEPTION 'HUAI_REASON:PLATFORM_SETTING_EVENTS_APPEND_ONLY';
END
$$;
ALTER FUNCTION farm.platform_setting_events_append_only() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.platform_setting_events_append_only() FROM PUBLIC;
DROP TRIGGER IF EXISTS platform_setting_events_append_only ON farm.platform_setting_events;
CREATE TRIGGER platform_setting_events_append_only
    BEFORE UPDATE OR DELETE ON farm.platform_setting_events
    FOR EACH ROW EXECUTE FUNCTION farm.platform_setting_events_append_only();

-- ── 补充授权（只给后台函数属主） ──────────────────────────────────────────────────
GRANT SELECT ON TABLE farm.platform_settings, farm.platform_setting_events TO huahai_admin_rpc_owner;
GRANT UPDATE (enabled, version, updated_at, updated_by) ON TABLE farm.platform_settings TO huahai_admin_rpc_owner;
GRANT INSERT (setting_key, enabled_from, enabled_to, version, reason, actor) ON TABLE farm.platform_setting_events
  TO huahai_admin_rpc_owner;
GRANT USAGE ON SEQUENCE farm.platform_setting_events_event_id_seq TO huahai_admin_rpc_owner;

-- ── 农事侧读取 ─────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.pathogen_drug_detail_enabled() RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT coalesce((SELECT s.enabled FROM farm.platform_settings s WHERE s.setting_key = 'pathogen_drug_detail'), false)
$$;
ALTER FUNCTION farm.pathogen_drug_detail_enabled() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.pathogen_drug_detail_enabled() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pathogen_drug_detail_enabled() TO huahai_farm_runtime;

-- ── 内部：平台开关页数据（get 与 set 的返回形状；不授权给任何运行角色） ─────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.platform_settings_json() RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'items', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'key', s.setting_key, 'enabled', s.enabled, 'version', s.version, 'updated_at', s.updated_at,
        'updated_by_name', CASE WHEN s.updated_by IS NOT NULL
          THEN coalesce(nullif(btrim(u.display_name), ''), '平台超级管理员') END
      ) ORDER BY s.setting_key)
      FROM farm.platform_settings s
      LEFT JOIN iam.admin_users u ON u.user_id = s.updated_by), '[]'::jsonb),
    'events', coalesce((
      SELECT jsonb_agg(row_value ORDER BY recent.event_id DESC) FROM (
        SELECT e.event_id, jsonb_build_object(
          'key', e.setting_key, 'enabled_from', e.enabled_from, 'enabled_to', e.enabled_to,
          'version', e.version, 'reason', e.reason,
          'actor_name', coalesce(nullif(btrim(u.display_name), ''), '平台超级管理员'),
          'created_at', e.created_at) AS row_value
        FROM farm.platform_setting_events e
        LEFT JOIN iam.admin_users u ON u.user_id = e.actor
        ORDER BY e.event_id DESC
        LIMIT 20
      ) recent), '[]'::jsonb))
$$;
ALTER FUNCTION admin_rpc.platform_settings_json() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.platform_settings_json() FROM PUBLIC;

-- ── 平台开关页 ────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.get_platform_settings() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  RETURN admin_rpc.platform_settings_json();
END
$$;
ALTER FUNCTION admin_rpc.get_platform_settings() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.get_platform_settings() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.get_platform_settings() TO huahai_admin_login;

-- ── 切换 ──────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.set_platform_setting(
    p_key text, p_enabled boolean, p_expected_version bigint, p_reason text, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  v_reason text := btrim(coalesce(p_reason, ''));
  v_command text := nullif(btrim(coalesce(command_value ->> 'command_id', '')), '');
  v_event jsonb;
  key_hash character(64);
  payload_hash character(64);
  cached jsonb;
  item farm.platform_settings%ROWTYPE;
  new_version bigint;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_key IS NULL OR p_enabled IS NULL OR p_expected_version IS NULL
     OR char_length(v_reason) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 幂等键：优先操作编号（uuid），否则调用方给的 64 位十六进制幂等摘要
  IF v_command IS NOT NULL THEN
    IF v_command !~* '^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
    END IF;
    v_command := v_command::uuid::text;
    key_hash := encode(public.digest('platform.setting.update:' || v_command, 'sha256'), 'hex');
  ELSIF coalesce(command_value ->> 'idempotency_key_hash', '') ~ '^[0-9a-f]{64}$' THEN
    key_hash := command_value ->> 'idempotency_key_hash';
  ELSE
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 同一操作编号重放返回第一次结果；内容不同报 IDEMPOTENCY_KEY_REUSED
  payload_hash := encode(public.digest(jsonb_build_object('key', p_key, 'enabled', p_enabled,
    'expected_version', p_expected_version, 'reason', v_reason)::text, 'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, 'platform.setting.update', key_hash, payload_hash);
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  SELECT * INTO item FROM farm.platform_settings s WHERE s.setting_key = p_key FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.version <> p_expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF item.enabled = p_enabled THEN RAISE EXCEPTION 'HUAI_REASON:SETTING_UNCHANGED'; END IF;

  UPDATE farm.platform_settings s
  SET enabled = p_enabled, version = s.version + 1, updated_at = now(), updated_by = actor
  WHERE s.setting_key = p_key
  RETURNING s.version INTO new_version;
  INSERT INTO farm.platform_setting_events(setting_key, enabled_from, enabled_to, version, reason, actor)
  VALUES (p_key, item.enabled, p_enabled, new_version, v_reason, actor);

  result := admin_rpc.platform_settings_json();
  v_event := CASE WHEN jsonb_typeof(command_value -> 'audit_event') = 'object'
    THEN command_value -> 'audit_event' ELSE '{}'::jsonb END;
  v_event := v_event || jsonb_build_object(
    'trace_id', coalesce(nullif(v_event ->> 'trace_id', ''), v_command, gen_random_uuid()::text),
    'occurred_at', coalesce(nullif(v_event ->> 'occurred_at', ''), now()::text));
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_build_object('route_key', 'platform.setting.update', 'idempotency_key_hash', key_hash,
      'audit_event', v_event),
    'platform_setting', p_key,
    jsonb_build_object('enabled', item.enabled, 'version', item.version),
    jsonb_build_object('enabled', p_enabled, 'version', new_version));
  PERFORM admin_rpc.finish_idempotent_write(actor, 'platform.setting.update', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.set_platform_setting(text, boolean, bigint, text, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.set_platform_setting(text, boolean, bigint, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.set_platform_setting(text, boolean, bigint, text, jsonb) TO huahai_admin_login;

COMMIT;
