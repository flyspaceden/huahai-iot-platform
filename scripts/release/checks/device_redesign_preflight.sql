-- 设备管理改版（迁移 134–147）上线前后的只读检查。说明见 docs/DEPLOYMENT.md 第 26 章。
-- 用 huahai_owner（能绕过行级安全）跑：  pgdb <库名> -P pager=off < device_redesign_preflight.sql
-- 整个脚本在只读事务里，最后 ROLLBACK，不写任何东西。执行前（133）和执行后（147）都能跑。
-- 输出带公司、盒子编号和账号编号，只在服务器上看，不要贴进提交或公开的地方。
\set ON_ERROR_STOP on
\set QUIET on
\pset pager off
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '60s';
SET LOCAL lock_timeout = '3s';
SET LOCAL TimeZone = 'Asia/Shanghai';
SET LOCAL search_path = pg_catalog;

\echo
\echo '== 1. 底子。正常：两个都是 t，报错语言是英文（en_US 或 C）。任何一个 f：停。'
SELECT farm._history_contract_ok() AS "历史合同", farm._history_contract_hash() AS "合同指纹（记下，每条迁移后都要一样）",
  (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user) AS "执行账号能绕过行级安全",
  current_setting('lc_messages') AS "报错语言";

\echo
\echo '== 2. 迁移到哪一步。执行前：120、121、130–133 都是 t，134 起都是 f。不是这样：停，先弄清线上执行过什么。'
SELECT n AS "迁移", done AS "已执行" FROM (VALUES
  (120, to_regclass('farm.cameras') IS NOT NULL),
  (121, to_regclass('farm.camera_uploads') IS NOT NULL),
  (130, to_regclass('iot.gateway_hardware_models') IS NOT NULL),
  (131, to_regprocedure('iot.gateway_bus_ids(uuid)') IS NOT NULL),
  (132, to_regprocedure('farm.device_gateway_link(uuid[])') IS NOT NULL),
  (133, (SELECT count(*) FROM pg_proc p WHERE p.pronamespace = 'admin_rpc'::regnamespace AND p.proname = 'create_station'
    AND md5(p.prosrc) IN ('8f39ad8ac5b8af283eb07276972a2b6e', '63639d179a63914182292cb5b8fdee3e', '2fa743732f984e0db8c1645982a3cf16')) = 3),
  (134, to_regprocedure('farm.device_box_facts(uuid[])') IS NOT NULL),
  (135, to_regprocedure('farm.device_box_records(uuid)') IS NOT NULL),
  (136, to_regprocedure('iot.set_gateway_display_name(uuid,text)') IS NOT NULL),
  (137, to_regprocedure('farm.station_gateways(uuid)') IS NOT NULL),
  (138, to_regprocedure('farm.gateway_unfinished_unit(uuid)') IS NOT NULL),
  (139, to_regclass('iot.sensor_template_platform') IS NOT NULL),
  (140, to_regclass('farm.alert_weather_auto_points') IS NOT NULL),
  (141, to_regprocedure('farm.gateway_credential_states()') IS NOT NULL),
  (142, to_regprocedure('farm.collection_probe_plan_span(uuid)') IS NOT NULL),
  (143, to_regprocedure('farm.collection_box_configuration_gap(uuid)') IS NOT NULL),
  (144, to_regclass('farm.device_replacements') IS NOT NULL),
  (145, to_regprocedure('farm.ensure_station_unit(uuid)') IS NOT NULL),
  (146, to_regprocedure('iot.mqtt_extend_identity_auto(uuid)') IS NOT NULL),
  (147, to_regprocedure('farm.gateway_shown_serial(uuid,text)') IS NOT NULL)) v(n, done) ORDER BY n;

\echo
\echo '== 3. 超过 1 分钟的事务。正常：没有结果。有：等它结束再执行迁移，不要强行断开。'
SELECT pid, usename AS "账号", state AS "状态", now() - xact_start AS "开了多久", left(query, 80) AS "语句"
FROM pg_stat_activity
WHERE xact_start < now() - interval '1 minute' AND pid <> pg_backend_pid() AND backend_type = 'client backend' ORDER BY xact_start;

\echo
\echo '== 4. 没做完的装机、凭据迁移和凭据申请。正常：三个都是 0。不是 0：等它做完或取消，再执行 138。'
SELECT (SELECT count(*) FROM iot.gateway_onboardings WHERE phase NOT IN ('READY', 'CANCELLED', 'EXPIRED')) AS "装到一半",
  (SELECT count(*) FROM iot.mqtt_credential_migrations WHERE phase NOT IN ('COMPLETE', 'EXPIRED')) AS "换凭据换到一半",
  (SELECT count(*) FROM iot.mqtt_admin_requests WHERE status IN ('PENDING_REVIEW', 'APPROVED', 'APPLYING')) AS "没处理完的凭据申请";

\echo
\echo '== 5. 在用盒子的接入凭据。正常：“三处到期一致”都是 t，审批方式是 DIRECT_LOGIN 或 DUAL，没有失败的撤销。'
\echo '   不一致：停，先查清（146 不会给它续）。PILOT_ADMIN：能上线，但不会自动续，记下来人工换。有失败的撤销：先再撤销一次。'
SELECT g.gateway_code AS "盒子", i.status || '/' || i.sync_status AS "身份", i.expires_at AS "到期", q.review_policy AS "审批方式",
  coalesce(a.expires_at = i.expires_at AND q.approved_expires_at = i.expires_at, false) AS "三处到期一致",
  (SELECT count(*) FROM iot.mqtt_admin_requests r WHERE r.gateway_id = g.gateway_id AND r.action = 'REVOKE'
    AND r.status = 'FAILED' AND r.expected_version >= i.credential_version) AS "失败的撤销"
FROM iot.gateways g JOIN iot.mqtt_identities i USING (gateway_id)
LEFT JOIN iot.mqtt_admin_requests q ON q.id = i.approval_id
LEFT JOIN iot.mqtt_device_admissions a ON a.request_id = i.approval_id AND a.gateway_id = g.gateway_id
WHERE g.auth_status = 'ACTIVE' AND i.source_policy = 'DEVICE' ORDER BY i.expires_at;

\echo
\echo '== 6. 停在 PENDING 的旧登记。不挡上线，记下来。'
\echo '   没有装机记录：要用就重新走“加盒子”，不用就在“接入排查”里隔离。'
\echo '   有装机记录：去盒子页接着装，或报废。取消过又从没连上过的，设备页不显示，不用管。'
SELECT g.gateway_code AS "盒子", g.created_at AS "登记时间", s.name AS "登记基地",
  EXISTS (SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id = g.gateway_id) AS "有装机记录",
  (SELECT o.phase FROM iot.gateway_onboardings o WHERE o.gateway_id = g.gateway_id ORDER BY o.created_at DESC, o.id DESC LIMIT 1) AS "最近一次停在"
FROM iot.gateways g JOIN iot.stations s USING (station_id) WHERE g.auth_status = 'PENDING' ORDER BY g.created_at;

\echo
\echo '== 7. 登记基地和现在所在基地不一样的盒子，或登记基地已停用的盒子。正常：没有结果。'
\echo '   有：能上线，但要告诉用户：停用原来的基地会被拦；“登记基地启用”是 f 的盒子本来就收不了数，先查清。'
SELECT g.gateway_code AS "盒子", s.name AS "登记基地", s.status = 'ACTIVE' AS "登记基地启用", h.name AS "现在所在基地"
FROM iot.gateways g JOIN iot.stations s USING (station_id)
CROSS JOIN LATERAL (SELECT farm.collection_pond_assignment(g.gateway_id, now()) AS at) x
LEFT JOIN iot.stations h ON h.station_id::text = x.at->>'station_id'
WHERE x.at->>'resolution_state' = 'RESOLVED' AND (h.station_id IS DISTINCT FROM g.station_id OR s.status <> 'ACTIVE');

\echo
\echo '== 8. 盒子已拆回或报废，探头却还登记装在上面。正常：没有结果。'
\echo '   有：不挡上线，上线后这些探头要人工取下或装到别的盒子。'
WITH period AS (
  SELECT p.* FROM farm.sensor_installation_periods p
  JOIN farm.collection_resources r ON r.kind = 'SENSOR' AND r.id = p.physical_asset_id AND r.timeline_version = p.version
), open_probe AS (
  SELECT organization_id, gateway_id, physical_asset_id, valid_from FROM period WHERE valid_until IS NULL
  UNION ALL
  -- 页面上正常加的探头只有登记计划，没有安装时间段：看最新一条计划
  SELECT * FROM (SELECT DISTINCT ON (t.physical_asset_id) t.organization_id, t.gateway_id, t.physical_asset_id, t.recorded_at
    FROM farm.sensor_config_pond_targets t ORDER BY t.physical_asset_id, t.config_revision DESC) plan
  WHERE NOT EXISTS (SELECT 1 FROM period p WHERE p.physical_asset_id = plan.physical_asset_id)
), last AS (
  SELECT DISTINCT ON (c.organization_id, c.payload->>'gateway_id') c.organization_id, c.payload->>'gateway_id' AS gateway_id, c.change_kind, c.payload->>'disposition' AS disposition
  FROM farm.collection_changes c
  WHERE c.operation <> 'VOID' AND c.change_kind IN ('DEPLOY', 'RETIRE')
    AND NOT EXISTS (SELECT 1 FROM farm.collection_changes n WHERE n.supersedes_change_id = c.change_id)
  ORDER BY c.organization_id, c.payload->>'gateway_id', c.occurred_at DESC, c.change_id DESC
)
SELECT g.gateway_code AS "盒子", last.disposition AS "盒子去向", a.name AS "探头", o.valid_from AS "从什么时候装着"
FROM open_probe o JOIN last ON last.gateway_id = o.gateway_id::text AND last.organization_id = o.organization_id AND last.change_kind = 'RETIRE'
JOIN iot.gateways g ON g.gateway_id = o.gateway_id JOIN farm.physical_sensor_assets a ON a.physical_asset_id = o.physical_asset_id
ORDER BY 1, 3;

\echo
\echo '== 9. 最新设置里开着、却没有登记的探头。正常：没有结果。'
\echo '   有：能上线，但页面会显示“待加探头”，读数可能归不到塘。记下盒子，上线后重新存一版设置或补登记。'
SELECT g.gateway_code AS "盒子", d.value->>'asset_id' AS "设备号", d.value->>'modbus_address' AS "地址", st.desired_revision AS "设置版本",
  EXISTS (SELECT 1 FROM iot.channel_public_latest l WHERE l.gateway_id = g.gateway_id) AS "盒子有读数"
FROM iot.gateways g JOIN iot.sensor_configuration_state st USING (gateway_id)
JOIN iot.sensor_configuration_versions v ON v.gateway_id = g.gateway_id AND v.revision = st.desired_revision
CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
WHERE g.auth_status <> 'REVOKED' AND d.value->'enabled' IS DISTINCT FROM 'false'::jsonb
  AND NOT EXISTS (SELECT 1 FROM farm.sensor_config_pond_targets t WHERE t.gateway_id = g.gateway_id
    AND t.technical_asset_id = d.value->>'asset_id' AND t.config_revision = v.revision)
  AND NOT EXISTS (SELECT 1 FROM farm.sensor_installation_periods p
    JOIN farm.collection_resources r ON r.kind = 'SENSOR' AND r.id = p.physical_asset_id AND r.timeline_version = p.version
    WHERE p.gateway_id = g.gateway_id AND p.technical_asset_id = d.value->>'asset_id' AND p.valid_until IS NULL)
ORDER BY 1, 2;

\echo
\echo '== 10. 换盒、拆回、报废、取下登记各有几条。只记数。换盒和取下都是 0 时，第 16 项一定是空的。'
SELECT change_kind AS "登记", operation AS "操作", count(*) AS "条数", max(received_at) AS "最近一条"
FROM farm.collection_changes WHERE change_kind IN ('TRANSFER', 'RETIRE', 'REMOVE') GROUP BY 1, 2 ORDER BY 1, 2;

\echo
\echo '== 11. 盒子设置里的探头型号：平台名单要按这张表加，一个都不能漏。'
\echo '   “公司里有这一版”或“各公司内容相同”是 f：停，先查清，不然存设置会报型号冲突。停用的探头也会核对。'
WITH used AS (
  SELECT s.organization_id, d.value->'template' AS body, d.value#>>'{template,template_id}' AS id, d.value#>>'{template,version}' AS version,
    d.value->'enabled' IS NOT DISTINCT FROM 'false'::jsonb AS off
  FROM iot.gateways g JOIN iot.stations s USING (station_id) JOIN iot.sensor_configuration_state st USING (gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id = g.gateway_id AND v.revision = st.desired_revision
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  WHERE g.auth_status <> 'REVOKED'
)
SELECT u.id AS "型号编号", u.version AS "版本", min(t.manufacturer || ' ' || t.model_name) AS "型号",
  (SELECT string_agg(o->>'channel_key', ',') FROM jsonb_array_elements((array_agg(u.body))[1]->'outputs') o) AS "测什么",
  count(*) FILTER (WHERE NOT u.off) AS "在用几只", count(*) FILTER (WHERE u.off) AS "停用几只", count(DISTINCT u.organization_id) AS "几家公司",
  bool_and(coalesce(t.canonical_template = u.body, false)) AS "公司里有这一版",
  (SELECT count(DISTINCT x.canonical_template) <= 1 FROM iot.sensor_template_versions x
    WHERE x.template_id = u.id AND x.version::text = u.version) AS "各公司内容相同"
FROM used u LEFT JOIN iot.sensor_template_versions t ON t.organization_id = u.organization_id
  AND t.template_id = u.id AND t.version::text = u.version
GROUP BY 1, 2 ORDER BY 1, 2;

\echo
\echo '== 12. 型号的“资料出处”里有没有公司名或盒子编号。正常：没有结果。'
\echo '   有：这一版不要加进平台名单（别的公司会看到），另建一版干净的再加。'
SELECT t.template_id AS "型号编号", t.version AS "版本", t.model_name AS "型号", t.canonical_template->>'source_ref' AS "资料出处"
FROM iot.sensor_template_versions t
WHERE EXISTS (SELECT 1 FROM iot.organizations o WHERE length(o.name) > 1 AND strpos(t.canonical_template->>'source_ref', o.name) > 0)
  OR EXISTS (SELECT 1 FROM iot.gateways g WHERE strpos(t.canonical_template->>'source_ref', g.gateway_code) > 0)
ORDER BY 1, 2;

\echo
\echo '== 13. 有后台授权、不是公司成员、也不是平台超管的账号。以后这些账号用不了“加盒子、加探头”。'
\echo '   正常：没有结果，或只有不做安装的账号。要继续做安装的：先加进公司。平台超管不受影响，不在表里。'
SELECT a.user_id AS "账号编号", s.organization_id AS "公司编号", string_agg(DISTINCT s.kind, ',') AS "授权范围"
FROM iam.admin_users a
JOIN (SELECT user_id, organization_id, '公司' AS kind FROM iam.user_organization_scopes
       WHERE valid_from <= now() AND (valid_until IS NULL OR valid_until > now())
      UNION ALL
      SELECT x.user_id, t.organization_id, '基地' FROM iam.user_station_scopes x JOIN iot.stations t USING (station_id)
       WHERE x.valid_from <= now() AND (x.valid_until IS NULL OR x.valid_until > now())) s USING (user_id)
WHERE a.status = 'ACTIVE' AND NOT EXISTS (SELECT 1 FROM iam.screen_accounts d WHERE d.admin_user_id = a.user_id)
  AND NOT EXISTS (SELECT 1 FROM farm.business_users b JOIN farm.company_memberships m ON m.user_id = b.user_id
    WHERE b.linked_admin_user_id = a.user_id AND b.status = 'ACTIVE' AND m.organization_id = s.organization_id AND m.status = 'ACTIVE')
  AND NOT EXISTS (SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING (role_id)
    WHERE ur.user_id = a.user_id AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
GROUP BY 1, 2 ORDER BY 2, 1;

\echo
\echo '== 14. 单独调过权限的人。正常：没有结果。'
\echo '   “探头换盒”：143 会给他补同样一条探头移动权限。“只能管盒子”：以后不能试读、不能改地址，要的话加“加探头”权限。'
SELECT '探头换盒' AS "哪一种", o.membership_id AS "成员或账号编号", o.organization_id AS "公司编号", o.allowed AS "开"
FROM farm.member_permission_overrides o WHERE o.permission_code = 'collection.transfer'
UNION ALL
SELECT '只能管盒子', f.user_id, f.organization_id, true FROM iam.function_permission_sets f
WHERE f.grants @> '[{"permission_code": "gateway:update", "allowed": true}]'
  AND NOT f.grants @> '[{"permission_code": "sensor:create", "allowed": true}]'
UNION ALL
-- 公司成员单独开了“网关与采集配置”，按职责和个人调整算下来又没有“加探头”。口径同 iam.farm_member_permission：
-- 任命着的公司超管什么都能做，不列；没有任命的 COMPANY_ADMIN 按场长算
SELECT '只能管盒子', o.membership_id, o.organization_id, true FROM farm.member_permission_overrides o
JOIN farm.company_memberships m ON m.organization_id = o.organization_id AND m.membership_id = o.membership_id
WHERE m.status = 'ACTIVE' AND o.permission_code = 'gateway:update' AND o.allowed
  AND NOT coalesce((SELECT c.allowed FROM farm.member_permission_overrides c WHERE c.organization_id = o.organization_id
    AND c.membership_id = o.membership_id AND c.permission_code = 'sensor:create'),
    farm.role_allows_backend(CASE WHEN m.role_code = 'COMPANY_ADMIN' THEN 'MANAGER' ELSE m.role_code END, 'sensor:create'))
  AND NOT EXISTS (SELECT 1 FROM farm.business_users b JOIN iam.company_permission_owners w ON w.user_id = b.linked_admin_user_id
    WHERE b.user_id = m.user_id AND w.organization_id = m.organization_id AND w.state = 'ACTIVE')
ORDER BY 1, 3, 2;

\echo
\echo '== 15. 各基地的气象来源。记下来，上线后再跑一次：行不能多出重复的，人手动选的测点不能少。'
\echo '   后一张表是结果写“换新 / 报废”的维修单，只记数，不挡上线。'
SELECT s.name AS "基地", w.provider AS "来源", cardinality(w.observed_point_ids) AS "测点数", md5(w.observed_point_ids::text) AS "测点指纹", w.version AS "版本"
FROM farm.alert_weather_sources w JOIN iot.stations s USING (station_id) ORDER BY 1;
SELECT resolution AS "维修单结果", count(*) AS "条数", max(closed_at) AS "最近一条" FROM farm.device_work_orders
WHERE resolution IN ('RETIRED', 'REPLACED') GROUP BY 1 ORDER BY 1;

\echo
\echo '== 16. 盒子设置和实际登记的差额（执行过 143 才有）。正常：没有结果。'
\echo '   有：上线后这台盒子会显示“设置没发”。逐台看：要拿掉、要加上的和现场对得上，就在页面上点同步；对不上先停，查登记。'
SELECT to_regprocedure('farm.collection_box_configuration_gap(uuid)') IS NOT NULL AS has_gap \gset
\if :has_gap
SELECT g.gateway_code AS "盒子", x.gap->>'sync_status' AS "同步状态", x.gap->'unproven' AS "有待核对的",
  (SELECT string_agg(a.name, '、') FROM jsonb_array_elements(x.gap->'remove') e JOIN farm.physical_sensor_assets a ON a.physical_asset_id::text = e->>'physical_asset_id') AS "要拿掉的",
  (SELECT string_agg(a.name, '、') FROM jsonb_array_elements(x.gap->'add') e JOIN farm.physical_sensor_assets a ON a.physical_asset_id::text = e->>'physical_asset_id') AS "要加上的"
FROM iot.gateways g CROSS JOIN LATERAL (SELECT farm.collection_box_configuration_gap(g.gateway_id) AS gap) x
WHERE x.gap->'remove' <> '[]' OR x.gap->'add' <> '[]' OR x.gap->'unproven' = 'true' ORDER BY 1;
\else
\echo '（还没执行 143，跳过）'
\endif

\echo
\echo '== 17. 没归到塘的读数。正常：没有结果。'
\echo '   “现在还在”的：143 不会补旧的，上线后给这台盒子再存一版设置就恢复。“已恢复”的不用管。已经没归塘的旧读数不会补。'
-- 每行 = 一台盒子上一只探头的一个通道的一段时间。没有登记过计划的盒子不查，它们走另一套规则。
WITH versions AS (
  SELECT v.gateway_id, v.revision, v.created_at, v.canonical_payload::jsonb AS config,
         row_number() OVER (PARTITION BY v.gateway_id ORDER BY v.revision) AS seq
  FROM iot.sensor_configuration_versions v
  -- 没有登记过计划的盒子走另一套规则，不会有这个问题
  WHERE EXISTS (SELECT 1 FROM farm.gateway_pond_targets t WHERE t.gateway_id = v.gateway_id)
), channels AS (
  -- 每一版设置里在用的每一路
  SELECT v.gateway_id, v.revision, v.seq, v.created_at,
         d.value->>'asset_id' AS asset_ref, c.value->>'channel_id' AS channel_id,
         c.value->>'channel_key' AS channel_key,
         (SELECT p.recorded_at FROM farm.sensor_config_pond_targets p
          WHERE p.gateway_id = v.gateway_id AND p.technical_asset_id = d.value->>'asset_id'
            AND p.config_revision = v.revision) AS declared_at,
         -- 以前登记过计划的才算，从没登记过的是另一回事
         (SELECT p.physical_asset_id FROM farm.sensor_config_pond_targets p
          WHERE p.gateway_id = v.gateway_id AND p.technical_asset_id = d.value->>'asset_id'
            AND p.config_revision < v.revision ORDER BY p.config_revision DESC LIMIT 1) AS planned_asset
  FROM versions v
  CROSS JOIN LATERAL jsonb_array_elements(v.config->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d.value->'channels') c
  WHERE coalesce((d.value->>'enabled')::boolean, true) AND coalesce((c.value->>'enabled')::boolean, true)
), gaps AS (
  -- 这一版没有登记计划，而且当时探头也没有安装登记
  SELECT ch.*, i.installed_at,
         ch.seq - row_number() OVER (PARTITION BY ch.gateway_id, ch.asset_ref, ch.channel_id ORDER BY ch.seq) AS run
  FROM channels ch
  CROSS JOIN LATERAL (
    SELECT min(p.valid_from) AS installed_at
    FROM farm.sensor_installation_periods p
    JOIN farm.collection_resources r ON r.kind = 'SENSOR' AND r.id = p.physical_asset_id AND r.timeline_version = p.version
    WHERE p.physical_asset_id = ch.planned_asset) i
  WHERE ch.declared_at IS NULL AND ch.planned_asset IS NOT NULL
    AND (i.installed_at IS NULL OR i.installed_at > ch.created_at)
), counted AS (
  SELECT g.*, s.readings, s.first_ms, s.last_ms
  FROM gaps g
  CROSS JOIN LATERAL (
    SELECT count(*) AS readings, min(x.observed_at_ms) AS first_ms, max(x.observed_at_ms) AS last_ms
    FROM iot.channel_ingest x
    WHERE x.gateway_id = g.gateway_id AND x.state = 'STORED'
      AND x.frozen->>'asset_id' = g.asset_ref AND x.frozen->>'config_revision' = g.revision::text
      AND x.frozen->>'channel_id' = g.channel_id
      AND (g.installed_at IS NULL OR x.observed_at_ms < extract(epoch FROM g.installed_at) * 1000)) s
), runs AS (
  SELECT gateway_id, asset_ref, channel_id, min(channel_key) AS channel_key,
         (array_agg(planned_asset ORDER BY seq))[1] AS physical_asset_id,
         min(revision) AS from_revision, max(revision) AS to_revision, max(seq) AS last_seq,
         min(created_at) AS started_at, min(installed_at) AS installed_at,
         sum(readings) AS readings, min(first_ms) AS first_ms, max(last_ms) AS last_ms
  FROM counted GROUP BY gateway_id, asset_ref, channel_id, run
), closed AS (
  SELECT r.*, least(r.installed_at, n.ended_at) AS ended_at
  FROM runs r
  LEFT JOIN LATERAL (
    SELECT coalesce(ch.declared_at, v.created_at) AS ended_at
    FROM versions v
    LEFT JOIN channels ch ON ch.gateway_id = v.gateway_id AND ch.revision = v.revision
      AND ch.asset_ref = r.asset_ref AND ch.channel_id = r.channel_id
    WHERE v.gateway_id = r.gateway_id AND v.seq = r.last_seq + 1) n ON true
)
SELECT
  CASE WHEN c.ended_at IS NULL THEN '现在还在'
       WHEN c.installed_at IS NULL AND latest.revision BETWEEN c.from_revision AND c.to_revision
         THEN '设置已恢复，盒子还没用上'
       ELSE '已恢复' END AS "状态",
  g.gateway_code AS "盒子编号",
  coalesce(nullif(g.display_name, ''), g.gateway_code) AS "盒子名",
  a.name AS "探头",
  c.channel_key AS "通道",
  c.channel_id AS "通道编号",
  c.from_revision AS "从哪一版设置开始",
  c.to_revision AS "到哪一版设置",
  c.started_at AS "开始时间",
  c.ended_at AS "结束时间",
  c.readings AS "没归塘的读数条数",
  to_timestamp(c.first_ms / 1000.0) AS "第一条没归塘的读数",
  to_timestamp(c.last_ms / 1000.0) AS "最后一条没归塘的读数",
  u.name AS "盒子现在在哪",
  EXISTS (SELECT 1 FROM farm.collection_changes t
          WHERE t.change_kind = 'TRANSFER' AND t.received_at <= c.started_at
            AND t.resources @> jsonb_build_array(jsonb_build_object('kind', 'GATEWAY', 'id', c.gateway_id::text))
         ) AS "之前这台盒子做过换盒"
FROM closed c
JOIN iot.gateways g ON g.gateway_id = c.gateway_id
JOIN farm.physical_sensor_assets a ON a.physical_asset_id = c.physical_asset_id
LEFT JOIN LATERAL (
  SELECT (x.frozen->>'config_revision')::bigint AS revision
  FROM iot.channel_ingest x
  WHERE x.gateway_id = c.gateway_id AND x.state = 'STORED' AND x.stored_at IS NOT NULL
    AND x.frozen->>'channel_id' = c.channel_id
  ORDER BY x.observed_at_ms DESC LIMIT 1) latest ON true
LEFT JOIN LATERAL (SELECT farm.collection_pond_assignment(c.gateway_id, now()) AS value) box ON true
LEFT JOIN farm.production_units u
  ON box.value->>'resolution_state' = 'RESOLVED' AND u.unit_id::text = box.value->>'unit_id'
ORDER BY (c.ended_at IS NULL) DESC, c.started_at DESC, g.gateway_code, a.name, c.channel_key;

\echo
\echo '== 18. 取消后重装、平台还没认新轮次的盒子。正常：没有结果。'
\echo '   执行 147 之前有：停。没通电的先别通电；“最近联系”还在更新的先查清，147 之后它会被拒绝。'
\echo '   回退 147 之前有：回退脚本会拒绝。等它装完，或取消安装并等收尾做完。'
-- 和 rollback/147_box_reinstall_control_down.sql 里的是同一条查询，要一起改
SELECT g.gateway_code AS "盒子", o.phase AS "装到哪一步", o.control_epoch AS "登记轮次", s.control_epoch AS "平台现在认的轮次",
  s.last_hello_at AS "最近联系"
FROM iot.gateway_onboardings o JOIN iot.gateways g USING (gateway_id)
LEFT JOIN iot.sensor_control_state s USING (gateway_id)
WHERE o.phase NOT IN ('CANCELLED', 'EXPIRED') AND o.control_epoch > coalesce(s.control_epoch, 1)
ORDER BY 1;

ROLLBACK;
