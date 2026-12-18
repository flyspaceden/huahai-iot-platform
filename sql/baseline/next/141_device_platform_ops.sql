-- 141：平台运维的“程序版本”和“接入排查”（设计稿 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 第 8.8 节）。
--   只加新函数，另给只读角色补 iot.mqtt_identities 四列、
--   iot.mqtt_admin_requests 两列（只限撤销申请）的读取；不改已有函数、不动数据。全部先判平台超管；跨公司，不用先选塘。
--   admin_rpc.platform_gateway_versions   每种型号：最新安装包的版本、几台已是最新、哪几台没升级、哪几台还不知道
--   admin_rpc.platform_gateway_search     查盒子；默认只列没装完的和离线的；一次最多 100 台，按登记时间倒着翻页
--   admin_rpc.platform_gateway_action     八种操作，逐个调用现有函数（重新开始装、延长凭据、撤销、审批、取消、隔离、
--     激活变更、停用旧登记），另记一条带原因的审计。延长凭据要有迁移 146，没有时不给这个操作。解除隔离：简化管理模式开着时一个平台人员直接解除，
--     并取消还挂着的旧申请；关着时走现有的“激活网关”变更申请，要另一个人批准。
--   admin_rpc.platform_gateway_items、farm.platform_gateway_facts、farm.platform_person_name
--                                         只给上面几个用，不授给登录角色
--   farm.gateway_credential_states         每台盒子的凭据到期时间和状态，146 的农事侧函数也用它
--   离线的时长由后台传进来（huahai_iot_farm/device_state.py 的常量），这里不另写一份。
-- 依赖 134、138、139。可重复执行。先执行本迁移，再上新代码。
-- 回退：sql/baseline/next/rollback/141_device_platform_ops_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 1. 只读帮手 ─────────────────────────────────────────────────────────
-- 判断凭据是不是人撤销的。iot.mqtt_identities 没有开行级安全，策略现在不起作用，留着以后开了也读得到；
-- iot.mqtt_admin_requests 强制行级安全，有授权没策略会静默返回空，这里只放行撤销申请。
GRANT SELECT (gateway_id, status, approval_id, expires_at) ON iot.mqtt_identities TO huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS farm_platform_ops_read ON iot.mqtt_identities;
CREATE POLICY farm_platform_ops_read ON iot.mqtt_identities
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);
GRANT SELECT (id, action) ON iot.mqtt_admin_requests TO huahai_farm_iot_read_owner;
DROP POLICY IF EXISTS farm_platform_ops_read ON iot.mqtt_admin_requests;
CREATE POLICY farm_platform_ops_read ON iot.mqtt_admin_requests
  FOR SELECT TO huahai_farm_iot_read_owner USING (action = 'REVOKE');

-- OK 正常；EXPIRING 剩不到 30 天；EXPIRED 自然到期；REVOKED 人撤销的；NONE 还没有能用的凭据（含没装成被收尾停掉的）
CREATE OR REPLACE FUNCTION farm.gateway_credential_states()
RETURNS TABLE(gateway_id uuid, credential_expires_at timestamptz, credential_state text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT j.gateway_id, CASE WHEN j.state IN ('OK', 'EXPIRING', 'EXPIRED') THEN j.expires_at END, j.state
  FROM (SELECT g.gateway_id, i.expires_at, CASE
      WHEN i.gateway_id IS NULL OR i.status = 'PENDING' OR i.status = 'REVOKED' AND NOT n.installed THEN 'NONE'
      WHEN q.id IS NOT NULL OR i.status = 'REVOKED' AND i.expires_at > now() THEN 'REVOKED'
      WHEN i.expires_at <= now() THEN 'EXPIRED'
      WHEN i.expires_at < now() + interval '30 days' THEN 'EXPIRING' ELSE 'OK' END AS state
    FROM iot.gateways g
    LEFT JOIN iot.mqtt_identities i ON i.gateway_id = g.gateway_id
    LEFT JOIN iot.mqtt_admin_requests q ON q.id = i.approval_id AND q.action = 'REVOKE'
    CROSS JOIN LATERAL (SELECT NOT EXISTS (SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id = g.gateway_id)
      OR EXISTS (SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id = g.gateway_id AND o.ready_at IS NOT NULL)
      AS installed) n) j
$$;

-- 有人要撤销现在这一版凭据：没做成（FAILED）也算，免得又续上、又连回来；驳回和取消的不算。
-- 自动续、人工延长（146）和到期服务重新启用账号都用这一条。
CREATE OR REPLACE FUNCTION iot.mqtt_revoke_requested(target uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS (SELECT 1 FROM iot.mqtt_identities i JOIN iot.mqtt_admin_requests q ON q.gateway_id = i.gateway_id
    WHERE i.gateway_id = target AND q.action = 'REVOKE' AND q.status NOT IN ('REJECTED', 'CANCELLED')
      AND q.expected_version >= i.credential_version)
$$;

CREATE OR REPLACE FUNCTION farm.platform_person_name(target uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT u.display_name FROM iam.admin_users u WHERE u.user_id = target
$$;

-- 一台一行。p_only 给了就只取这一台；p_after 是上一页最后一台。
-- problem 和 device_state._box_code 的“安装中”“离线”同一口径：已报废、接入已停、没装的都不算。
CREATE OR REPLACE FUNCTION farm.platform_gateway_facts(p_q text, p_uid_hash text, p_problem boolean,
    p_offline interval, p_after uuid, p_limit integer, p_only uuid)
RETURNS TABLE(gateway_id uuid, gateway_version bigint, gateway_code text, name text, serial_no text, auth_status text,
  created_at timestamptz, organization_id uuid, organization_name text, home_station_id uuid, station_name text,
  unit_id uuid, retirement text, ever_ready boolean, session_id uuid, session_phase text, session_step text,
  session_actor_id uuid, session_actor_name text, session_expires_at timestamptz, written boolean,
  last_hello_at timestamptz, last_contact_at timestamptz, last_data_at timestamptz, problem text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  WITH base AS MATERIALIZED (
    SELECT g.gateway_id, g.version, g.gateway_code, coalesce(g.display_name, s.display_name, g.gateway_code) AS name,
      -- 人撤销的按已撤销显示。自然到期的状态也写成 REVOKED，但还能续期，不算，所以要看最后那条申请是不是撤销；
      -- 没装成的由收尾自动停掉凭据，还能重新装，也不算
      g.serial_no, CASE WHEN i.status = 'REVOKED' AND q.id IS NOT NULL AND (o.ready OR s.id IS NULL)
        THEN 'REVOKED' ELSE g.auth_status END AS auth_status,
      g.created_at, g.station_id, s.id AS session_id, s.phase, s.error_code, s.actor_id, s.expires_at, o.ready,
      c.last_hello_at, d.last_data_at, greatest(c.last_hello_at, g.last_seen_at, d.last_data_at) AS last_contact_at
    FROM iot.gateways g
    CROSS JOIN LATERAL (SELECT EXISTS (SELECT 1 FROM iot.gateway_onboardings r
      WHERE r.gateway_id = g.gateway_id AND r.ready_at IS NOT NULL) AS ready) o
    LEFT JOIN iot.mqtt_identities i ON i.gateway_id = g.gateway_id
    LEFT JOIN iot.mqtt_admin_requests q ON q.id = i.approval_id AND q.action = 'REVOKE'
    LEFT JOIN iot.sensor_control_state c ON c.gateway_id = g.gateway_id
    LEFT JOIN LATERAL (SELECT o.id, o.phase, o.error_code, o.actor_id, o.expires_at, o.display_name FROM iot.gateway_onboardings o
      WHERE o.gateway_id = g.gateway_id ORDER BY o.created_at DESC LIMIT 1) s ON true
    LEFT JOIN LATERAL (SELECT to_timestamp(max(l.observed_at_ms) / 1000.0) AS last_data_at
      FROM iot.channel_public_latest l WHERE l.gateway_id = g.gateway_id) d ON true
    WHERE (p_only IS NULL OR g.gateway_id = p_only)
      AND (p_after IS NULL OR (g.created_at, g.gateway_id) <
        (SELECT a.created_at, a.gateway_id FROM iot.gateways a WHERE a.gateway_id = p_after))
      AND (p_q IS NULL OR g.gateway_id::text = lower(p_q)
        OR position(lower(p_q) IN lower(coalesce(g.display_name, s.display_name, ''))) > 0
        OR position(lower(p_q) IN lower(coalesce(g.serial_no, ''))) > 0
        OR position(lower(p_q) IN lower(g.gateway_code)) > 0
        OR EXISTS (SELECT 1 FROM iot.gateway_onboardings h
          WHERE h.gateway_id = g.gateway_id AND h.hardware_hash = p_uid_hash))
  ), suspect AS (
    SELECT b.*, b.session_id IS NOT NULL AND b.phase <> 'READY' AND NOT b.ready AND b.last_data_at IS NULL AS unfinished,
      b.phase NOT IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED') AND b.expires_at > now() AS in_progress,
      b.auth_status NOT IN ('QUARANTINED', 'REVOKED')
        AND (b.last_contact_at IS NULL OR b.last_contact_at < now() - p_offline) AS silent
    FROM base b
  ), placed AS (  -- 查归属比较慢，只列有问题的时候先用上面便宜的条件挡掉正常的
    SELECT s.*, farm.collection_pond_assignment(s.gateway_id, clock_timestamp()) AS place
    FROM suspect s WHERE NOT p_problem OR s.unfinished OR s.silent
  ), judged AS (
    SELECT p.*, r.retirement, CASE
      WHEN r.retirement = 'SCRAPPED' THEN NULL
      WHEN p.unfinished AND (p.place IS NOT NULL OR p.in_progress) THEN 'INSTALLING'
      WHEN p.place IS NOT NULL AND p.silent THEN 'OFFLINE' END AS problem
    FROM placed p CROSS JOIN LATERAL (
      SELECT CASE WHEN p.place IS NULL THEN farm.gateway_retirement(p.gateway_id) END AS retirement) r
  ), page AS (
    SELECT * FROM judged j WHERE NOT p_problem OR j.problem IS NOT NULL
    ORDER BY j.created_at DESC, j.gateway_id DESC LIMIT p_limit
  )
  SELECT p.gateway_id, p.version, p.gateway_code, p.name, p.serial_no, p.auth_status, p.created_at,
    org.organization_id, org.name, p.station_id, shown.name, (p.place ->> 'unit_id')::uuid, p.retirement, p.ready,
    p.session_id, p.phase, CASE WHEN p.phase IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED') THEN (
      SELECT e.previous_phase FROM iot.gateway_onboarding_events e WHERE e.session_id = p.session_id
        AND e.phase IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED')
        AND e.previous_phase NOT IN ('CANCEL_PENDING', 'CANCELLED', 'EXPIRED')
      ORDER BY e.event_id DESC LIMIT 1) ELSE p.phase END,
    p.actor_id, farm.platform_person_name(p.actor_id), p.expires_at,
    -- 没有接入会话的是老办法装的：联系过就说明程序在里面
    p.ready OR p.session_id IS NULL AND p.last_contact_at IS NOT NULL
      -- 写到一半中断也会走到 WAITING_DEVICE，只多这个错误码；重新写成功才清掉
      OR p.error_code IS DISTINCT FROM 'LOCAL_INSTALL_INTERRUPTED' AND (p.phase = 'WAITING_DEVICE'
        OR EXISTS (SELECT 1 FROM iot.gateway_onboarding_events e
          WHERE e.session_id = p.session_id AND e.phase = 'WAITING_DEVICE')),
    p.last_hello_at, p.last_contact_at, p.last_data_at, p.problem
  FROM page p
  JOIN iot.stations home ON home.station_id = p.station_id
  JOIN iot.organizations org ON org.organization_id = home.organization_id
  -- 拆回的显示原来那个基地，和设备列表一致
  LEFT JOIN LATERAL (SELECT d.station_id FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
    ON r.kind = 'GATEWAY' AND r.id = d.gateway_id AND r.timeline_version = d.version
    WHERE d.gateway_id = p.gateway_id ORDER BY d.valid_from DESC LIMIT 1) last ON p.place IS NULL
  LEFT JOIN iot.stations shown
    ON shown.station_id = coalesce((p.place ->> 'station_id')::uuid, last.station_id, p.station_id)
  ORDER BY p.created_at DESC, p.gateway_id DESC
$$;

-- 一页盒子的完整内容。actions 是操作人现在能做的；真正执行时用同一份再判一次。
CREATE OR REPLACE FUNCTION admin_rpc.platform_gateway_items(actor uuid, p_q text, p_uid_hash text, p_problem boolean,
    p_offline interval, p_after uuid, p_limit integer, p_only uuid) RETURNS jsonb
    LANGUAGE sql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'gateway_id', f.gateway_id,
    -- 盒子登记和凭据各有版本，都只增不减；加起来没变就是两个都没变
    'version', f.gateway_version + coalesce(i.credential_version, 0),
    'organization_id', f.organization_id, 'organization_name', f.organization_name,
    'station_name', f.station_name, 'unit_id', f.unit_id, 'name', f.name, 'serial_no', f.serial_no,
    'gateway_code', f.gateway_code, 'auth_status', f.auth_status, 'retirement', f.retirement, 'problem', f.problem,
    'last_contact_at', f.last_contact_at, 'last_data_at', f.last_data_at,
    'stages', jsonb_build_object('written', f.written, 'online', st.online, 'data', st.data),
    'stopped_at', CASE WHEN NOT f.written THEN 'WRITTEN' WHEN NOT st.online THEN 'ONLINE' WHEN NOT st.data THEN 'DATA' END,
    'onboarding', CASE WHEN f.session_id IS NOT NULL AND NOT f.ever_ready THEN jsonb_build_object(
      'session_id', f.session_id, 'phase', f.session_phase, 'step', f.session_step, 'mine', f.session_actor_id = actor,
      'actor_name', f.session_actor_name, 'expires_at', f.session_expires_at, 'restartable', can.restart) END,
    'requests', req.items, 'legacy_sensors', old.items,
    'credential_expires_at', cred.credential_expires_at, 'credential_state', cred.credential_state,
    'actions', to_jsonb(array_remove(ARRAY[
      CASE WHEN can.restart THEN 'RESTART_INSTALL' END,
      CASE WHEN can.extend THEN 'EXTEND' END,
      CASE WHEN req.approve THEN 'APPROVE' END,
      CASE WHEN req.cancel THEN 'CANCEL_REQUEST' END,
      CASE WHEN old.items <> '[]' THEN 'RETIRE_LEGACY' END,
      CASE WHEN f.auth_status IN ('PENDING', 'ACTIVE') AND old.items = '[]' AND can.installed THEN 'QUARANTINE' END,
      CASE WHEN can.release THEN 'RELEASE' END,
      CASE WHEN can.revoke THEN 'REVOKE' END], NULL)))
    ORDER BY f.created_at DESC, f.gateway_id DESC), '[]')
  FROM farm.platform_gateway_facts(p_q, p_uid_hash, p_problem, p_offline, p_after, p_limit, p_only) f
  LEFT JOIN iot.mqtt_identities i ON i.gateway_id = f.gateway_id
  JOIN farm.gateway_credential_states() cred ON cred.gateway_id = f.gateway_id
  CROSS JOIN LATERAL (SELECT f.written AND coalesce(f.last_contact_at >= now() - p_offline, false) AS online,
    f.written AND coalesce(f.last_data_at >= now() - p_offline, false) AS data) st
  CROSS JOIN LATERAL (SELECT coalesce(jsonb_agg(jsonb_build_object('sensor_id', s.sensor_id,
      'sensor_code', s.sensor_code, 'metric_code', s.metric_code, 'metric_name', m.name,
      'modbus_address', s.modbus_address) ORDER BY s.sensor_code), '[]') AS items
    FROM iot.sensors s LEFT JOIN iot.metric_definitions m ON m.code = s.metric_code
    WHERE s.gateway_id = f.gateway_id AND s.status = 'ACTIVE') old
  CROSS JOIN LATERAL (SELECT coalesce(jsonb_agg(to_jsonb(r) - 'open' ORDER BY r.created_at DESC, r.request_id), '[]') AS items,
      coalesce(bool_or(r.can_approve), false) AS approve, coalesce(bool_or(r.can_cancel), false) AS cancel,
      coalesce(bool_or(r.open AND r.kind = 'CREDENTIAL'), false) AS credential_open,
      coalesce(bool_or(r.open AND r.kind = 'RELEASE'), false) AS release_open
    FROM (SELECT * FROM (
      SELECT 'CREDENTIAL' AS kind, q.id AS request_id, q.action, q.status, q.version::bigint AS version, q.reason,
        farm.platform_person_name(q.actor_id) AS actor_name, q.created_at,
        -- 原始错误不往外带，只说要不要人去维护
        coalesce(q.last_error IN ('DEVICE_MIGRATION_REQUIRED', 'DEVICE_MIGRATION_UPGRADE_REQUIRED'), false) AS maintenance_required,
        q.status = 'PENDING_REVIEW' AND (q.actor_id <> actor OR q.source_policy = 'DEVICE'
          AND iot.mqtt_pilot_review_deadline(q.gateway_id, actor) IS NOT NULL) AS can_approve,
        q.status IN ('PENDING_REVIEW', 'APPROVED') AND q.actor_id = actor AS can_cancel,
        q.status IN ('PENDING_REVIEW', 'APPROVED', 'APPLYING') AS open
      FROM iot.mqtt_admin_requests q WHERE q.gateway_id = f.gateway_id
      UNION ALL
      SELECT 'RELEASE', c.request_id, 'RELEASE', c.status, c.version, c.payload ->> 'reason',
        farm.platform_person_name(c.created_by), c.created_at, false,
        o.open AND c.intended_applier_id = actor AND c.created_by <> actor, false, o.open
      FROM iam.change_requests c CROSS JOIN LATERAL (SELECT c.status = 'PENDING_REVIEW' AND c.expires_at > now()
        AND c.base_version = f.gateway_version AS open) o
      WHERE c.action = 'gateway.activate' AND c.object_type = 'gateway' AND c.object_id = f.gateway_code
    ) both_kinds ORDER BY created_at DESC LIMIT 10) r) req
  CROSS JOIN LATERAL (SELECT iot.mqtt_revoke_requested(f.gateway_id) AS asked) revoking
  -- 撤销没做成、凭据又到期的，也要能再撤销一次
  CROSS JOIN LATERAL (SELECT (i.status = 'ACTIVE' OR cred.credential_state = 'EXPIRED' AND revoking.asked)
    AND NOT req.credential_open
    AND i.source_policy = iot.mqtt_station_source_policy(f.home_station_id) AS ok) credential
  CROSS JOIN LATERAL (SELECT
    f.unit_id IS NOT NULL AND NOT f.ever_ready AND f.session_phase IN ('CANCELLED', 'EXPIRED')
      AND EXISTS (SELECT 1 FROM farm.gateway_pond_targets p
        WHERE p.gateway_id = f.gateway_id AND p.basis = 'REGISTERED_PLAN' AND p.unit_id = f.unit_id)
      AND (admin_rpc.gateway_restart_prior(f.gateway_id)).id IS NOT NULL AS restart,
    -- 真正能不能续由 146 的函数再核对；试点审批有自己的上限，测试来源没有准入记录，都不能续
    cred.credential_state IN ('EXPIRING', 'EXPIRED') AND NOT req.credential_open AND NOT revoking.asked
      AND i.sync_status = 'SYNCED' AND f.auth_status = 'ACTIVE'
      AND (f.ever_ready OR f.session_id IS NULL) AND f.retirement IS DISTINCT FROM 'SCRAPPED'
      AND i.source_policy = 'DEVICE' AND iot.mqtt_station_source_policy(f.home_station_id) = 'DEVICE'
      AND EXISTS (SELECT 1 FROM iot.mqtt_admin_requests q WHERE q.id = i.approval_id AND q.status = 'APPLIED'
        AND q.review_policy <> 'PILOT_ADMIN')
      AND to_regprocedure('iot.mqtt_extend_identity(uuid,uuid,text,uuid)') IS NOT NULL AS extend,
    -- 没装成的要取消那次接入，由收尾停掉凭据；在这里隔离或撤销，以后就不能重新装了
    f.ever_ready OR f.session_id IS NULL AS installed,
    coalesce(credential.ok, false) AND (f.ever_ready OR f.session_id IS NULL) AS revoke,
    -- 凭据被人撤销的这里已是 REVOKED，不会给
    f.auth_status = 'QUARANTINED' AND f.retirement IS DISTINCT FROM 'SCRAPPED' AND CASE
      WHEN iot.simple_device_management_enabled() THEN (f.ever_ready OR f.session_id IS NULL)
        -- 这两条是状态触发器的硬条件，不满足就改不回 ACTIVE
        AND btrim(coalesce(f.serial_no, '')) <> ''
        AND EXISTS (SELECT 1 FROM iot.stations h WHERE h.station_id = f.home_station_id AND h.status = 'ACTIVE')
      ELSE NOT req.release_open
        AND EXISTS (SELECT 1 FROM iot.gateway_credentials k WHERE k.gateway_id = f.gateway_id AND k.revoked_at IS NULL
          AND k.valid_from <= now() AND (k.valid_until IS NULL OR k.valid_until > now())) END AS release) can
$$;

-- ── 2. 给后台用的三个函数 ───────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.platform_gateway_search(p_q text, p_uid_hash text, p_problem boolean,
    p_offline interval, p_after uuid, p_limit integer) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE actor uuid; items jsonb;
BEGIN
  actor := iam.require_capability('gateway.read');
  PERFORM admin_rpc.require_platform_admin(actor);
  IF p_problem IS NULL OR p_offline IS NULL OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  IF p_after IS NOT NULL AND NOT EXISTS (SELECT 1 FROM iot.gateways g WHERE g.gateway_id = p_after) THEN
    RAISE EXCEPTION 'HUAI_REASON:CURSOR_INVALID'; END IF;
  -- 多取一台，看还有没有下一页
  items := admin_rpc.platform_gateway_items(actor, p_q, p_uid_hash, p_problem, p_offline, p_after, p_limit + 1, NULL);
  IF jsonb_array_length(items) <= p_limit THEN
    RETURN jsonb_build_object('items', items, 'next_cursor', NULL); END IF;
  RETURN jsonb_build_object('items', items - p_limit, 'next_cursor', items -> (p_limit - 1) ->> 'gateway_id');
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.platform_gateway_versions() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE actor uuid;
BEGIN
  actor := iam.require_capability('gateway.read');
  PERFORM admin_rpc.require_platform_admin(actor);
  RETURN (
    WITH latest AS (  -- 和安装包列表的 latest 同一口径（138）
      SELECT DISTINCT ON (b.hardware) b.hardware, r.version, r.registered_at
      FROM iot.gateway_install_bundles b JOIN iot.sensor_app_releases r USING (release_id)
      JOIN iot.gateway_hardware_profiles p ON p.hardware = b.hardware AND p.vendor_firmware = b.vendor_firmware
        AND p.status = 'ACTIVE'
      ORDER BY b.hardware, r.registered_at DESC, b.created_at DESC, b.bundle_id DESC
    ), boxes AS (
      SELECT g.gateway_id, st.organization_id, o.name AS organization_name,
        coalesce(g.display_name, g.gateway_code) AS name,
        coalesce(cap.hardware, base.hardware, made.hardware) AS hardware,
        coalesce(active.version, base.version) AS version, coalesce(active.registered_at, first.registered_at) AS registered_at
      FROM iot.gateways g JOIN iot.stations st USING (station_id) JOIN iot.organizations o USING (organization_id)
      LEFT JOIN iot.sensor_app_gateway_capabilities cap ON cap.gateway_id = g.gateway_id
      LEFT JOIN iot.sensor_app_gateway_state s ON s.gateway_id = g.gateway_id
      LEFT JOIN iot.sensor_app_releases active ON active.release_id = s.active_release_id
      LEFT JOIN iot.sensor_app_gateway_baselines base ON base.gateway_id = g.gateway_id
      LEFT JOIN iot.sensor_app_releases first ON first.release_id = base.release_id
      LEFT JOIN LATERAL (SELECT b.hardware FROM iot.gateway_onboardings x
        JOIN iot.gateway_install_bundles b ON b.bundle_id = x.bundle_id
        WHERE x.gateway_id = g.gateway_id ORDER BY x.created_at DESC LIMIT 1) made ON true
      -- 拆回、报废、取消了没装成的都不在任何地方，不算
      WHERE farm.collection_pond_assignment(g.gateway_id, clock_timestamp()) IS NOT NULL
    ), models AS (
      SELECT h.hardware, h.display_name FROM iot.gateway_hardware_models h
      UNION ALL SELECT DISTINCT b.hardware, b.hardware FROM boxes b
        WHERE NOT EXISTS (SELECT 1 FROM iot.gateway_hardware_models h WHERE h.hardware IS NOT DISTINCT FROM b.hardware)
    )
    SELECT coalesce(jsonb_agg(jsonb_build_object('hardware', m.hardware, 'display_name', m.display_name,
      'latest_version', l.version, 'up_to_date', x.up_to_date, 'behind', x.behind, 'unknown', x.unknown)
      ORDER BY m.hardware NULLS LAST), '[]')
    FROM models m LEFT JOIN latest l ON l.hardware = m.hardware
    CROSS JOIN LATERAL (
      SELECT count(*) FILTER (WHERE b.registered_at >= l.registered_at) AS up_to_date,
        coalesce(jsonb_agg(row_value ORDER BY b.organization_name, b.name, b.gateway_id)
          FILTER (WHERE b.registered_at < l.registered_at), '[]') AS behind,
        coalesce(jsonb_agg(row_value ORDER BY b.organization_name, b.name, b.gateway_id)
          -- 没报过版本，或这个型号没有安装包、没得比
          FILTER (WHERE b.version IS NULL OR l.version IS NULL), '[]') AS unknown
      FROM boxes b CROSS JOIN LATERAL (SELECT jsonb_build_object('gateway_id', b.gateway_id,
        'organization_id', b.organization_id, 'organization_name', b.organization_name, 'name', b.name,
        'version', b.version) AS row_value) v
      WHERE b.hardware IS NOT DISTINCT FROM m.hardware) x);
END $$;

-- p_version：APPROVE、CANCEL_REQUEST 用那条申请的版本，其余用盒子那一行的 version。
CREATE OR REPLACE FUNCTION admin_rpc.platform_gateway_action(target uuid, p_action text, p_request uuid, p_reason text,
    p_version bigint, p_offline interval, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  route constant text := 'device.platform.action';
  actor uuid; key_hash character(64); cached jsonb; item jsonb; ask jsonb; box iot.gateways%ROWTYPE; step jsonb;
  credential integer; done jsonb; change jsonb; sensor record; trace uuid; result jsonb; made_request uuid; made_session uuid;
  cancelled jsonb; outcome text;
BEGIN
  actor := iam.require_capability(CASE p_action WHEN 'RESTART_INSTALL' THEN 'gateway.create' WHEN 'QUARANTINE' THEN 'gateway.quarantine'
    WHEN 'RELEASE' THEN 'gateway.activate' WHEN 'APPROVE' THEN 'gateway.activate' WHEN 'RETIRE_LEGACY' THEN 'sensor.transition'
    ELSE 'gateway.update' END);
  PERFORM admin_rpc.require_platform_admin(actor);
  IF p_action IS NULL OR p_action NOT IN ('RESTART_INSTALL', 'EXTEND', 'QUARANTINE', 'RELEASE', 'REVOKE', 'APPROVE',
      'CANCEL_REQUEST', 'RETIRE_LEGACY') OR p_version IS NULL OR p_offline IS NULL
    OR char_length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 1 AND 500
    OR (p_request IS NOT NULL) <> (p_action IN ('APPROVE', 'CANCEL_REQUEST')) THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  trace := (command_value ->> 'command_id')::uuid;
  IF trace IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := encode(public.digest(route || ':' || trace::text, 'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, route, key_hash, encode(public.digest(jsonb_build_object(
    'gateway', target, 'action', p_action, 'request', p_request, 'reason', p_reason, 'version', p_version)::text,
    'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  IF p_action = 'RELEASE' THEN
    -- 先锁再判断。顺序和批准申请的函数一样：先申请，后盒子
    PERFORM 1 FROM iam.change_requests c WHERE c.action = 'gateway.activate' AND c.object_type = 'gateway'
      AND c.object_id = (SELECT g.gateway_code FROM iot.gateways g WHERE g.gateway_id = target)
      AND c.status IN ('DRAFT', 'PENDING_REVIEW', 'APPROVED') ORDER BY c.request_id FOR UPDATE;
    PERFORM 1 FROM iot.gateways g WHERE g.gateway_id = target FOR UPDATE;
  END IF;
  item := admin_rpc.platform_gateway_items(actor, NULL, NULL, false, p_offline, NULL, 1, target) -> 0;
  IF item IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF p_request IS NOT NULL THEN
    SELECT r.value INTO ask FROM jsonb_array_elements(item -> 'requests') r WHERE r.value ->> 'request_id' = p_request::text;
    IF ask IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  END IF;
  IF (coalesce(ask, item) ->> 'version')::bigint <> p_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF p_action = 'QUARANTINE' AND item -> 'legacy_sensors' <> '[]' THEN
    RAISE EXCEPTION 'HUAI_REASON:GATEWAY_ACTIVE_SENSORS_PRESENT'; END IF;
  -- 两个人同时点延长，后一个看到的已经是正常：交给 146 的函数认，刚续过就算成功
  IF NOT item -> 'actions' ? p_action AND NOT (p_action = 'EXTEND' AND item ->> 'credential_state' = 'OK'
      AND to_regprocedure('iot.mqtt_extend_identity(uuid,uuid,text,uuid)') IS NOT NULL) OR ask IS NOT NULL
      AND NOT (ask ->> CASE p_action WHEN 'APPROVE' THEN 'can_approve' ELSE 'can_cancel' END)::boolean THEN
    RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;

  SELECT * INTO box FROM iot.gateways g WHERE g.gateway_id = target;
  -- 里面几步不单独去重：整个操作由上面那个编号去重
  step := jsonb_build_object('audit_event', (command_value -> 'audit_event') || jsonb_build_object(
    'organization_id', item ->> 'organization_id', 'station_id', box.station_id));

  IF p_action = 'RESTART_INSTALL' THEN
    done := admin_rpc.gateway_onboarding_restart((item #>> '{onboarding,session_id}')::uuid, (item ->> 'unit_id')::uuid,
      item ->> 'name', coalesce(box.install_position, ''), key_hash, trace);
    made_session := (done ->> 'id')::uuid;
  ELSIF p_action = 'EXTEND' THEN
    outcome := iot.mqtt_extend_identity(target, actor, btrim(p_reason), trace);
    IF outcome = 'BUSY' THEN RAISE EXCEPTION 'HUAI_REASON:SERIALIZATION_CONFLICT'; END IF;
    IF outcome NOT IN ('EXTENDED', 'ALREADY') THEN RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;
  ELSIF p_action = 'REVOKE' THEN
    SELECT i.credential_version INTO credential FROM iot.mqtt_identities i WHERE i.gateway_id = target;
    done := admin_rpc.mqtt_submit(jsonb_build_object('station_id', box.station_id, 'gateway_id', target,
      'action', 'REVOKE', 'expected_version', credential, 'reason', btrim(p_reason)), key_hash, trace);
    made_request := (done ->> 'id')::uuid;
  ELSIF p_action = 'CANCEL_REQUEST' THEN
    PERFORM admin_rpc.mqtt_cancel(p_request, p_version::integer, key_hash, trace);
  ELSIF p_action = 'APPROVE' AND ask ->> 'kind' = 'CREDENTIAL' THEN
    PERFORM admin_rpc.mqtt_review(p_request, 'APPROVE', p_version::integer, btrim(p_reason), key_hash, trace);
  ELSIF p_action = 'APPROVE' THEN
    change := admin_rpc.change_request_json(p_request);
    PERFORM admin_rpc.review_change_request(p_request, actor, 'APPROVE', change ->> 'payload_hash', now(),
      step || '{"route_key":"change_request.review"}');
    PERFORM admin_rpc.apply_gateway_change_request(p_request, actor, change ->> 'payload_hash', 'gateway.activate',
      box.gateway_code, now(), step || '{"route_key":"change_request.apply"}');
  ELSIF p_action = 'RELEASE' AND iot.simple_device_management_enabled() THEN
    UPDATE iot.gateways SET auth_status = 'ACTIVE'
      WHERE gateway_id = target AND auth_status = 'QUARANTINED' AND version = box.version;
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    -- 还没批的旧申请一并作废，不管是谁提的
    WITH dropped AS (UPDATE iam.change_requests c SET status = 'CANCELLED'
      WHERE c.action = 'gateway.activate' AND c.object_type = 'gateway' AND c.object_id = box.gateway_code
        AND c.status IN ('DRAFT', 'PENDING_REVIEW', 'APPROVED') RETURNING c.request_id)
    SELECT jsonb_agg(d.request_id ORDER BY d.request_id) INTO cancelled FROM dropped d;
  ELSIF p_action = 'RELEASE' THEN
    done := admin_rpc.create_gateway_change_request('gateway.activate', target::text, box.version,
      jsonb_build_object('target_status', 'ACTIVE', 'reason', btrim(p_reason)), now() + interval '7 days',
      step || '{"route_key":"change_request.create"}') -> 'value';
    made_request := (done ->> 'request_id')::uuid;
    PERFORM admin_rpc.submit_change_request(made_request, actor, now(), step || '{"route_key":"change_request.submit"}');
  ELSIF p_action = 'QUARANTINE' THEN
    PERFORM admin_rpc.quarantine_gateway(target::text, box.version, step || '{"route_key":"gateway.quarantine"}');
  ELSE
    FOR sensor IN SELECT s.sensor_id, s.version FROM iot.sensors s
      WHERE s.gateway_id = target AND s.status = 'ACTIVE' ORDER BY s.sensor_id LOOP
      PERFORM admin_rpc.transition_sensor(sensor.sensor_id::text, sensor.version, 'INACTIVE', now(),
        step || '{"route_key":"sensor.transition"}');
    END LOOP;
  END IF;

  result := jsonb_build_object('action', p_action, 'request_id', coalesce(made_request, p_request),
    'session_id', made_session,
    'gateway', admin_rpc.platform_gateway_items(actor, NULL, NULL, false, p_offline, NULL, 1, target) -> 0);
  -- 现有函数的审计不记原因，这里补一条带原因的
  INSERT INTO iot.audit_logs (trace_id, actor_type, actor_id, action, object_type, object_id, before_hash, after_hash,
    context, occurred_at)
  VALUES (trace, 'ADMIN', actor::text, route, 'gateway', target::text,
    encode(public.digest(item::text, 'sha256'), 'hex'), encode(public.digest((result -> 'gateway')::text, 'sha256'), 'hex'),
    jsonb_build_object('organization_id', item ->> 'organization_id', 'station_id', box.station_id,
      'reason_code', 'DEVICE_PLATFORM_' || p_action, 'reason', btrim(p_reason),
      'request_id', coalesce(made_request, p_request), 'session_id', made_session, 'cancelled_requests', cancelled,
      'remote_address', command_value #>> '{audit_event,remote_address}',
      'user_agent_hash', command_value #>> '{audit_event,user_agent_hash}', 'idempotency_key_hash', key_hash), now());
  PERFORM admin_rpc.finish_idempotent_write(actor, route, key_hash, result);
  RETURN result;
END $$;

-- ── 3. 属主和授权 ───────────────────────────────────────────────────────
ALTER FUNCTION farm.gateway_credential_states() OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION iot.mqtt_revoke_requested(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.mqtt_revoke_requested(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_revoke_requested(uuid) TO huahai_admin_data_rpc_owner, huahai_mqtt_provisioner;
ALTER FUNCTION farm.platform_person_name(uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION admin_rpc.platform_gateway_items(uuid,text,text,boolean,interval,uuid,integer,uuid)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.platform_gateway_search(text,text,boolean,interval,uuid,integer)
  OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.platform_gateway_versions() OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.platform_gateway_action(uuid,text,uuid,text,bigint,interval,jsonb)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION farm.gateway_credential_states(), farm.platform_person_name(uuid),
  farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid),
  admin_rpc.platform_gateway_items(uuid,text,text,boolean,interval,uuid,integer,uuid),
  admin_rpc.platform_gateway_search(text,text,boolean,interval,uuid,integer),
  admin_rpc.platform_gateway_versions(),
  admin_rpc.platform_gateway_action(uuid,text,uuid,text,bigint,interval,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.gateway_credential_states(), farm.platform_person_name(uuid),
  farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid) TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION admin_rpc.platform_gateway_search(text,text,boolean,interval,uuid,integer),
  admin_rpc.platform_gateway_versions(),
  admin_rpc.platform_gateway_action(uuid,text,uuid,text,bigint,interval,jsonb) TO huahai_admin_login;

COMMIT;
