-- 149：后台调果园球机——指令表、预览图表、下发和收结果的库函数
--   （设计稿 docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_DESIGN_20261220.md §5.2–5.5；计划约定 A、C、D）。
--
--   新表（farm 模式，属主 huahai_owner，REVOKE PUBLIC，开启并强制行级安全，策略 company_boundary）：
--   farm.camera_ptz_commands  一条指令一行，只增不删，本身就是审计记录（谁、什么时候、哪台球机、做了什么、结果）。
--                             一台盒子同时只有一条进行中的（PENDING/RESERVED/SENT，部分唯一索引）；有效期最长 2 分钟。
--                             运行账号：SELECT、INSERT、UPDATE(status)。插入只能是干净的 PENDING；改状态只能把
--                             到点的进行中指令改成 EXPIRED（触发器 camera_ptz_commands_guard 管）。
--                             下发账号属主 huahai_config_dispatch_owner：SELECT 和发送、结果相关列的 UPDATE，策略 ptz_dispatch。
--   farm.camera_ptz_previews  一张预览图一行，同时是它的上传单；一条指令最多一张。运行账号只有 SELECT；收图账号没有表权限。
--                             不进照片表、照片墙、AI、存证；存满 7 天由 camera_preview_purge 删行和资产行（文件由收图服务删）。
--   改已有表（都只是加，不动原有的行和列）：
--   farm.camera_views         加 5 个可空列 ptz_pan_deg、ptz_tilt_deg、ptz_zoom、ptz_before、ptz_command_id。
--                             只有存预置位成功后 farm._camera_ptz_saved 插新版本时写（触发器 camera_views_ptz_guard 管），
--                             视角表照旧只追加。
--   farm.media_assets         upload_purpose 的 CHECK 加 'CAMERA_PREVIEW'（原有值逐字保留）。
--   farm.cameras              下发账号属主可读 camera_id、organization_id、gateway_id、slot_no、status 五列（相机编号、核对盒子）。
--   iot.sensor_control_state / iot.sensor_control_hello_events  huahai_farm_iot_read_owner 补读几列（132 已给 last_hello_at），
--                             用来判断盒子在不在线、程序支不支持调球机；hello 表加索引 (gateway_id, received_at DESC)。
--
--   新函数（SECURITY DEFINER，search_path pg_catalog，出错 HUAI_REASON:<码>）：
--     farm.camera_ptz_box_state                 属主 huahai_farm_iot_read_owner，给 huahai_farm_runtime
--     service_rpc.camera_ptz_claim / _mark / _for_result / _record
--                                               属主 huahai_config_dispatch_owner，给 huahai_config_dispatch；
--                                               照 147 之后库里的 sensor_diagnostic_*：能力键 camera_ptz_v1、命令序号空一个、
--                                               一台盒子自己的问题（迟到、换了启动轮次、内容不对）只丢那一条：记
--                                               service_rpc.log_control_drop 后返回空或 false，不报错（下发服务只把
--                                               DEVICE_NOT_ADMITTED 当丢弃，别的报错会整个退出）
--     farm._camera_ptz_saved                    属主 huahai_owner，只给 huahai_config_dispatch_owner；重复回报只加一个版本
--     farm.camera_preview_begin / _target / _complete / _reject / _purge
--                                               属主 huahai_owner，给 huahai_camera_intake；入口照 121 的 camera_intake_*
--   指令里只有相机编号、预置位号、动作、方向、步子，不带相机地址和密码。
--
-- 依赖 120、121、132、147（148 不涉及：本迁移不改任何已有函数）。不改 farm.history_projection_contract 登记的对象，
-- 执行前后 farm._history_contract_ok() / farm._history_contract_hash() 不变。可重复执行。
-- 回退：sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql（两张新表有数据、或还有 CAMERA_PREVIEW 资产时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m149_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 前置检查
DO $$
BEGIN
  -- 新表强制行级安全，存预置位、清理预览图这些属主 huahai_owner 的函数要看全所有公司的行
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_owner' AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '149 被拒绝：huahai_owner 必须是超级用户或带 BYPASSRLS' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.cameras') IS NULL OR to_regclass('farm.camera_views') IS NULL THEN
    RAISE EXCEPTION '149 被拒绝：120 尚未执行（farm.cameras / camera_views 不存在）' USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.camera_uploads') IS NULL OR to_regprocedure('farm._camera_intake_enter(text,text)') IS NULL
     OR to_regprocedure('farm._camera_intake_time(text)') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_camera_intake') THEN
    RAISE EXCEPTION '149 被拒绝：121 尚未执行（收图表、收图函数或 huahai_camera_intake 不存在）' USING ERRCODE = '55000';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_policy
                 WHERE polrelid = 'iot.sensor_control_state'::regclass AND polname = 'farm_device_link_read') THEN
    RAISE EXCEPTION '149 被拒绝：132 尚未执行（iot.sensor_control_state 缺 farm_device_link_read 策略）' USING ERRCODE = '55000';
  END IF;
  IF to_regprocedure('service_rpc.log_control_drop(text,text)') IS NULL THEN
    RAISE EXCEPTION '149 被拒绝：147 尚未执行（service_rpc.log_control_drop 不存在）' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 视角表加列、文件用途 ────────────────────────────────────────────────────────────
ALTER TABLE farm.camera_views
  ADD COLUMN IF NOT EXISTS ptz_pan_deg numeric,
  ADD COLUMN IF NOT EXISTS ptz_tilt_deg numeric,
  ADD COLUMN IF NOT EXISTS ptz_zoom numeric,
  ADD COLUMN IF NOT EXISTS ptz_before jsonb,
  ADD COLUMN IF NOT EXISTS ptz_command_id uuid;

ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check CHECK (
  upload_purpose IS NULL OR upload_purpose = ANY (ARRAY['POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT',
    'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION', 'AI_REPORT_INSURER', 'AI_REPORT_COMPANY', 'KOI_MONTHLY_REPORT',
    'CAMERA_PHOTO', 'CAMERA_THUMB', 'SAMPLE_TREE_PHOTO', 'CAMERA_PREVIEW']::text[]));

-- ── 指令表 ────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_ptz_commands (
    request_id uuid NOT NULL,                      -- = 请求体的 client_command_id
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    camera_id uuid NOT NULL,
    unit_id uuid NOT NULL,                         -- 下单时这个视角现行版本的地块
    preset_no smallint NOT NULL,
    action text NOT NULL,
    direction text,
    step text,
    requested_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    status text NOT NULL DEFAULT 'PENDING',
    control_epoch bigint,
    control_nonce text,
    boot_id text,
    control_seq bigint,
    payload_hash character(64),
    error_code text,
    pan_deg numeric,                               -- 盒子回报的执行后位置；END 和失败时可空
    tilt_deg numeric,
    zoom numeric,
    before_pan_deg numeric,                        -- 只有 SAVE 用：调整前（约定 D）
    before_tilt_deg numeric,
    before_zoom numeric,
    view_id uuid REFERENCES farm.camera_views(view_id),   -- 只有 SAVE 成功后有：新加的视角版本
    observed_at_ms bigint,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    completed_at timestamptz,
    CONSTRAINT camera_ptz_commands_pkey PRIMARY KEY (request_id),
    CONSTRAINT camera_ptz_commands_camera_fkey FOREIGN KEY (organization_id, camera_id)
      REFERENCES farm.cameras(organization_id, camera_id),
    CONSTRAINT camera_ptz_commands_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT camera_ptz_commands_preset_check CHECK (preset_no BETWEEN 1 AND 300),
    CONSTRAINT camera_ptz_commands_action_check CHECK (action IN ('GOTO', 'STEP', 'SAVE', 'END')),
    CONSTRAINT camera_ptz_commands_direction_check
      CHECK (direction IN ('LEFT', 'RIGHT', 'UP', 'DOWN', 'ZOOM_IN', 'ZOOM_OUT')),
    CONSTRAINT camera_ptz_commands_step_check CHECK (step IN ('SMALL', 'LARGE')),
    CONSTRAINT camera_ptz_commands_step_only_check
      CHECK ((action = 'STEP') = (direction IS NOT NULL) AND (action = 'STEP') = (step IS NOT NULL)),
    CONSTRAINT camera_ptz_commands_status_check
      CHECK (status IN ('PENDING', 'RESERVED', 'SENT', 'OK', 'FAILED', 'EXPIRED')),
    CONSTRAINT camera_ptz_commands_hash_check CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_ptz_commands_error_check CHECK (error_code ~ '^[A-Z0-9_]{1,64}$'),
    -- NaN、无穷大也挡在外面（numeric 的 NaN 比任何数都大）
    CONSTRAINT camera_ptz_commands_position_check CHECK (
      pan_deg BETWEEN -100000 AND 100000 AND tilt_deg BETWEEN -100000 AND 100000 AND zoom BETWEEN -100000 AND 100000
      AND before_pan_deg BETWEEN -100000 AND 100000 AND before_tilt_deg BETWEEN -100000 AND 100000
      AND before_zoom BETWEEN -100000 AND 100000),
    CONSTRAINT camera_ptz_commands_save_only_check CHECK (action = 'SAVE' OR (view_id IS NULL
      AND before_pan_deg IS NULL AND before_tilt_deg IS NULL AND before_zoom IS NULL)),
    CONSTRAINT camera_ptz_commands_expiry_check
      CHECK (expires_at > created_at AND expires_at <= created_at + interval '2 minutes')
);
CREATE UNIQUE INDEX IF NOT EXISTS camera_ptz_commands_one_active_per_gateway
  ON farm.camera_ptz_commands (gateway_id) WHERE status IN ('PENDING', 'RESERVED', 'SENT');
CREATE INDEX IF NOT EXISTS camera_ptz_commands_pending_idx
  ON farm.camera_ptz_commands (created_at, request_id) WHERE status = 'PENDING';
-- 谁占着这台球机、存预置位前那次 GOTO
CREATE INDEX IF NOT EXISTS camera_ptz_commands_camera_idx
  ON farm.camera_ptz_commands (organization_id, camera_id, created_at DESC);

-- 插入只能是干净的待发指令，相机必须是这台盒子上在用的球机，created_at 一律取插入那一刻（不能把窗口挪到以后）。
-- 下发账号属主和表属主以外的人改状态，只能改成 EXPIRED：PENDING/RESERVED 到 expires_at 就能改；
-- SENT 要等过了 expires_at + 10 秒（回报还有 10 秒宽限，存预置位可能已经真存了）。Task 2 的到点清扫照这个条件写。
-- SECURITY INVOKER：current_user 是真正执行的角色（下发函数里是它们的属主）
CREATE OR REPLACE FUNCTION farm.camera_ptz_commands_guard() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO 'pg_catalog' AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PENDING' OR NEW.control_epoch IS NOT NULL OR NEW.control_nonce IS NOT NULL
       OR NEW.boot_id IS NOT NULL OR NEW.control_seq IS NOT NULL OR NEW.payload_hash IS NOT NULL
       OR NEW.error_code IS NOT NULL OR NEW.pan_deg IS NOT NULL OR NEW.tilt_deg IS NOT NULL OR NEW.zoom IS NOT NULL
       OR NEW.before_pan_deg IS NOT NULL OR NEW.before_tilt_deg IS NOT NULL OR NEW.before_zoom IS NOT NULL
       OR NEW.view_id IS NOT NULL OR NEW.observed_at_ms IS NOT NULL OR NEW.completed_at IS NOT NULL THEN
      RAISE EXCEPTION 'HUAI_REASON:CAMERA_PTZ_STATUS_INVALID' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM farm.cameras c
                   WHERE c.organization_id = NEW.organization_id AND c.camera_id = NEW.camera_id
                     AND c.gateway_id = NEW.gateway_id AND c.status = 'ACTIVE' AND c.kind = 'PTZ') THEN
      RAISE EXCEPTION 'HUAI_REASON:CAMERA_PTZ_CAMERA_INVALID' USING ERRCODE = '23514';
    END IF;
    NEW.created_at := clock_timestamp();
  ELSIF NEW.status IS DISTINCT FROM OLD.status
     AND current_user NOT IN ('huahai_config_dispatch_owner', 'huahai_owner')
     AND NOT (NEW.status = 'EXPIRED' AND (
              (OLD.status IN ('PENDING', 'RESERVED') AND OLD.expires_at <= clock_timestamp())
              OR (OLD.status = 'SENT' AND OLD.expires_at + interval '10 seconds' <= clock_timestamp()))) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_PTZ_STATUS_INVALID' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
ALTER FUNCTION farm.camera_ptz_commands_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_ptz_commands_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS camera_ptz_commands_guard ON farm.camera_ptz_commands;
CREATE TRIGGER camera_ptz_commands_guard BEFORE INSERT OR UPDATE ON farm.camera_ptz_commands
  FOR EACH ROW EXECUTE FUNCTION farm.camera_ptz_commands_guard();

-- ── 预览图表 ──────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_ptz_previews (
    preview_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    request_id uuid NOT NULL REFERENCES farm.camera_ptz_commands(request_id),
    captured_at timestamptz NOT NULL,
    sha256 text NOT NULL,
    byte_size bigint NOT NULL,
    asset_id uuid NOT NULL,
    grant_hash text NOT NULL,
    grant_expires_at timestamptz NOT NULL,
    used_at timestamptz,
    state text NOT NULL DEFAULT 'PENDING',
    width integer,
    height integer,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_ptz_previews_pkey PRIMARY KEY (preview_id),
    CONSTRAINT camera_ptz_previews_request_key UNIQUE (request_id),
    CONSTRAINT camera_ptz_previews_asset_key UNIQUE (asset_id),
    CONSTRAINT camera_ptz_previews_asset_fkey FOREIGN KEY (organization_id, asset_id)
      REFERENCES farm.media_assets(organization_id, asset_id),
    CONSTRAINT camera_ptz_previews_sha256_check CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_ptz_previews_size_check CHECK (byte_size BETWEEN 1 AND 3000000),
    CONSTRAINT camera_ptz_previews_grant_check CHECK (grant_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_ptz_previews_state_check CHECK (state IN ('PENDING', 'DONE', 'FAILED')),
    CONSTRAINT camera_ptz_previews_dimensions_check CHECK (width >= 1 AND height >= 1)
);
CREATE INDEX IF NOT EXISTS camera_ptz_previews_captured_idx ON farm.camera_ptz_previews (captured_at);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['camera_ptz_commands', 'camera_ptz_previews'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE farm.%I FROM PUBLIC', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
    EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING (organization_id = farm.company()) '
                   'WITH CHECK (organization_id = farm.company())', t);
    EXECUTE format('GRANT SELECT ON TABLE farm.%I TO huahai_farm_runtime', t);
  END LOOP;
END $$;
GRANT INSERT, UPDATE (status) ON farm.camera_ptz_commands TO huahai_farm_runtime;
GRANT SELECT, UPDATE (status, control_epoch, control_nonce, boot_id, control_seq, payload_hash, error_code,
                      pan_deg, tilt_deg, zoom, observed_at_ms, completed_at)
  ON farm.camera_ptz_commands TO huahai_config_dispatch_owner;
DROP POLICY IF EXISTS ptz_dispatch ON farm.camera_ptz_commands;
CREATE POLICY ptz_dispatch ON farm.camera_ptz_commands FOR ALL TO huahai_config_dispatch_owner USING (true);

-- 下发时要相机编号、核对相机还在这台盒子上：只给这五列，和一条只读策略（farm.cameras 强制行级安全，有授权没策略会静默读不到）
GRANT SELECT (camera_id, organization_id, gateway_id, slot_no, status) ON farm.cameras TO huahai_config_dispatch_owner;
DROP POLICY IF EXISTS ptz_dispatch_read ON farm.cameras;
CREATE POLICY ptz_dispatch_read ON farm.cameras FOR SELECT TO huahai_config_dispatch_owner USING (true);

-- 盒子在不在线、支不支持调球机（132 已给 gateway_id、last_hello_at 和 sensor_control_state 的策略）
GRANT SELECT (control_epoch, current_boot_nonce, boot_id) ON iot.sensor_control_state TO huahai_farm_iot_read_owner;
GRANT SELECT (gateway_id, control_epoch, boot_nonce, boot_id, capabilities, received_at)
  ON iot.sensor_control_hello_events TO huahai_farm_iot_read_owner;
-- hello 表只增不清（线上十几万行），每次读摄像头区块、每条指令都要查当前启动轮次的 hello：
-- 按盒子、新的在前建索引，只看这台盒子最新的几行。表还在长，十几万行建索引一两秒，期间 hello 写入会等一下。
-- 历史合同只核对函数、触发器和登记表的权限，不核对索引，这张表也不在登记里。
CREATE INDEX IF NOT EXISTS sensor_control_hello_events_gateway_received_idx
  ON iot.sensor_control_hello_events (gateway_id, received_at DESC);
DROP POLICY IF EXISTS farm_ptz_capability_read ON iot.sensor_control_hello_events;
CREATE POLICY farm_ptz_capability_read ON iot.sensor_control_hello_events
  FOR SELECT TO huahai_farm_iot_read_owner USING (true);

-- ── 视角表：方向调整的几列只能由存预置位写 ────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.camera_views_ptz_guard() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO 'pg_catalog' AS $$
BEGIN
  IF NEW.ptz_command_id IS NULL THEN
    IF NEW.ptz_pan_deg IS NULL AND NEW.ptz_tilt_deg IS NULL AND NEW.ptz_zoom IS NULL AND NEW.ptz_before IS NULL THEN
      RETURN NEW;
    END IF;
  ELSIF current_user = 'huahai_owner' AND EXISTS (
      SELECT 1 FROM farm.camera_ptz_commands c
      WHERE c.request_id = NEW.ptz_command_id AND c.organization_id = NEW.organization_id
        AND c.camera_id = NEW.camera_id AND c.preset_no = NEW.preset_no
        AND c.action = 'SAVE' AND c.status = 'OK' AND c.view_id IS NULL) THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'HUAI_REASON:CAMERA_VIEW_PTZ_INVALID' USING ERRCODE = '23514';
END $$;
ALTER FUNCTION farm.camera_views_ptz_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_views_ptz_guard() FROM PUBLIC;
DROP TRIGGER IF EXISTS camera_views_ptz_guard ON farm.camera_views;
CREATE TRIGGER camera_views_ptz_guard BEFORE INSERT ON farm.camera_views
  FOR EACH ROW EXECUTE FUNCTION farm.camera_views_ptz_guard();

-- ── 盒子状态（给后台“调整”按钮先判断）────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.camera_ptz_box_state(p_gateway uuid) RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE st record;
BEGIN
  IF farm.company() IS NULL OR NOT EXISTS (
      SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
      WHERE g.gateway_id = p_gateway AND s.organization_id = farm.company()) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT c.control_epoch, c.current_boot_nonce, c.boot_id, c.last_hello_at INTO st
  FROM iot.sensor_control_state c WHERE c.gateway_id = p_gateway;
  IF NOT FOUND OR st.last_hello_at <= clock_timestamp() - interval '90 seconds' THEN RETURN 'OFFLINE'; END IF;
  -- 和下发的条件一样：当前启动轮次最新一条 hello 声明了这项能力。
  -- 只看这台盒子最新的 20 条（走索引；hello 写事件和改启动轮次在同一事务，当前轮次的总在最前面），
  -- 同一时刻的几条（同一事务里）有一条声明了就算
  IF (SELECT h.capabilities -> 'camera_ptz_v1' FROM (
        SELECT e.control_epoch, e.boot_nonce, e.boot_id, e.capabilities, e.received_at
        FROM iot.sensor_control_hello_events e WHERE e.gateway_id = p_gateway
        ORDER BY e.received_at DESC LIMIT 20) h
      WHERE h.control_epoch = st.control_epoch AND h.boot_nonce = st.current_boot_nonce AND h.boot_id = st.boot_id
      ORDER BY h.received_at DESC, h.capabilities -> 'camera_ptz_v1' = 'true'::jsonb DESC NULLS LAST
      LIMIT 1) = 'true'::jsonb THEN
    RETURN 'READY';
  END IF;
  RETURN 'UNSUPPORTED';
END $$;
ALTER FUNCTION farm.camera_ptz_box_state(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.camera_ptz_box_state(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.camera_ptz_box_state(uuid) TO huahai_farm_runtime;

-- ── 存预置位后加视角版本（约定 D）────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm._camera_ptz_saved(p_request uuid) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  cmd farm.camera_ptz_commands%ROWTYPE;
  cur farm.camera_views%ROWTYPE;
  before_row record;
  had_before boolean;
  new_view uuid;
BEGIN
  SELECT * INTO cmd FROM farm.camera_ptz_commands c WHERE c.request_id = p_request FOR UPDATE;
  IF NOT FOUND OR cmd.action <> 'SAVE' OR cmd.status <> 'OK' THEN RETURN NULL; END IF;
  IF cmd.view_id IS NOT NULL THEN RETURN cmd.view_id; END IF;   -- 重复回报只加一次版本
  SELECT * INTO cur FROM farm.camera_views v
  WHERE v.organization_id = cmd.organization_id AND v.camera_id = cmd.camera_id AND v.preset_no = cmd.preset_no
  ORDER BY v.created_at DESC, v.view_id DESC LIMIT 1;
  IF NOT FOUND THEN   -- 视角不会删，正常到不了这里；记一笔，不报错（报错会让下发服务退出）
    RAISE LOG 'HUAI_CONTROL_DROP reason=SAVE_VIEW_MISSING gateway_id=%', cmd.gateway_id;
    RETURN NULL;
  END IF;
  -- 调整前：先取这台相机这个预置位上一次存下的位置（同一次调整里存第二次，调整前就是第一次存的）；
  -- 从没存过的，取同一个人这条 SAVE 之前 30 分钟内最近一条成功的 GOTO
  SELECT v.ptz_pan_deg AS pan_deg, v.ptz_tilt_deg AS tilt_deg, v.ptz_zoom AS zoom INTO before_row
  FROM farm.camera_views v
  WHERE v.organization_id = cmd.organization_id AND v.camera_id = cmd.camera_id AND v.preset_no = cmd.preset_no
    AND v.ptz_command_id IS NOT NULL
  ORDER BY v.created_at DESC, v.view_id DESC LIMIT 1;
  had_before := FOUND;
  IF NOT had_before THEN
    SELECT g.pan_deg, g.tilt_deg, g.zoom INTO before_row FROM farm.camera_ptz_commands g
    WHERE g.organization_id = cmd.organization_id AND g.camera_id = cmd.camera_id AND g.preset_no = cmd.preset_no
      AND g.requested_by = cmd.requested_by AND g.action = 'GOTO' AND g.status = 'OK'
      AND g.completed_at <= cmd.created_at AND g.completed_at > cmd.created_at - interval '30 minutes'
    ORDER BY g.completed_at DESC LIMIT 1;
    had_before := FOUND;
  END IF;
  INSERT INTO farm.camera_views(organization_id, camera_id, preset_no, unit_id, purpose, sample_tree_id, name, active,
                                created_by, ptz_pan_deg, ptz_tilt_deg, ptz_zoom, ptz_before, ptz_command_id)
  VALUES (cur.organization_id, cur.camera_id, cur.preset_no, cur.unit_id, cur.purpose, cur.sample_tree_id, cur.name,
          cur.active, cmd.requested_by, cmd.pan_deg, cmd.tilt_deg, cmd.zoom,
          CASE WHEN had_before THEN jsonb_build_object(
            'pan_deg', before_row.pan_deg, 'tilt_deg', before_row.tilt_deg, 'zoom', before_row.zoom) END,
          cmd.request_id)
  RETURNING view_id INTO new_view;
  UPDATE farm.camera_ptz_commands c SET view_id = new_view, before_pan_deg = before_row.pan_deg,
    before_tilt_deg = before_row.tilt_deg, before_zoom = before_row.zoom
  WHERE c.request_id = cmd.request_id;
  RETURN new_view;
END $$;
ALTER FUNCTION farm._camera_ptz_saved(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm._camera_ptz_saved(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._camera_ptz_saved(uuid) TO huahai_config_dispatch_owner;

-- ── 下发（照 147 之后的 sensor_diagnostic_*）──────────────────────────────────────────
CREATE OR REPLACE FUNCTION service_rpc.camera_ptz_claim() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  job farm.camera_ptz_commands%ROWTYPE;
  state_row iot.sensor_control_state%ROWTYPE;
  node text;
  slot smallint;
BEGIN
  SELECT c.* INTO job FROM farm.camera_ptz_commands c
    JOIN iot.sensor_control_state s ON s.gateway_id = c.gateway_id
    WHERE c.status = 'PENDING' AND c.expires_at > clock_timestamp()
      AND s.current_boot_nonce IS NOT NULL
      AND s.last_hello_at > clock_timestamp() - interval '90 seconds'
      AND (SELECT h.capabilities -> 'camera_ptz_v1' FROM (   -- 和 camera_ptz_box_state 同一个写法
            SELECT e.control_epoch, e.boot_nonce, e.boot_id, e.capabilities, e.received_at
            FROM iot.sensor_control_hello_events e WHERE e.gateway_id = c.gateway_id
            ORDER BY e.received_at DESC LIMIT 20) h
          WHERE h.control_epoch = s.control_epoch AND h.boot_nonce = s.current_boot_nonce AND h.boot_id = s.boot_id
          ORDER BY h.received_at DESC, h.capabilities -> 'camera_ptz_v1' = 'true'::jsonb DESC NULLS LAST
          LIMIT 1) = 'true'::jsonb
    ORDER BY c.created_at, c.request_id LIMIT 1 FOR UPDATE OF c SKIP LOCKED;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT g.node_id INTO node FROM iot.gateways g WHERE g.gateway_id = job.gateway_id;
  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(node, 'IDENTITY_NOT_ACTIVE');
      UPDATE farm.camera_ptz_commands SET status = 'FAILED', error_code = 'DEVICE_NOT_ADMITTED',
        completed_at = clock_timestamp() WHERE request_id = job.request_id;
      RETURN NULL;
    END IF;
    RAISE;
  END;
  SELECT c.slot_no INTO slot FROM farm.cameras c
  WHERE c.organization_id = job.organization_id AND c.camera_id = job.camera_id
    AND c.gateway_id = job.gateway_id AND c.status = 'ACTIVE';
  IF slot IS NULL THEN   -- 下单后相机被拆了或换到别的盒子
    PERFORM service_rpc.log_control_drop(node, 'CAMERA_REMOVED');
    UPDATE farm.camera_ptz_commands SET status = 'FAILED', error_code = 'UNKNOWN_CAMERA',
      completed_at = clock_timestamp() WHERE request_id = job.request_id;
    RETURN NULL;
  END IF;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id = job.gateway_id FOR UPDATE;
  IF state_row.next_seq >= 9223372036854775806 THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_PTZ_SEQUENCE_EXHAUSTED';
  END IF;
  -- 已装的盒子程序要求比“上一条加一”还大，空一个号新旧程序都认
  state_row.next_seq := state_row.next_seq + 1;
  UPDATE farm.camera_ptz_commands SET status = 'RESERVED', control_epoch = state_row.control_epoch,
    control_nonce = state_row.current_boot_nonce, boot_id = state_row.boot_id, control_seq = state_row.next_seq
    WHERE request_id = job.request_id;
  UPDATE iot.sensor_control_state SET next_seq = state_row.next_seq + 1, updated_at = now()
    WHERE gateway_id = job.gateway_id;
  RETURN jsonb_build_object('request_id', job.request_id, 'node', node, 'camera_no', slot,
    'preset_no', job.preset_no, 'action', job.action, 'direction', job.direction, 'step', job.step,
    'epoch', state_row.control_epoch, 'nonce', state_row.current_boot_nonce,
    'boot_id', state_row.boot_id, 'seq', state_row.next_seq,
    'expires_at_ms', floor(extract(epoch FROM job.expires_at) * 1000)::bigint);
END $$;

CREATE OR REPLACE FUNCTION service_rpc.camera_ptz_mark(request uuid, expected_seq bigint, digest text,
    new_status text, failure text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE job farm.camera_ptz_commands%ROWTYPE;
BEGIN
  SELECT * INTO job FROM farm.camera_ptz_commands WHERE request_id = request FOR UPDATE;
  IF NOT FOUND OR job.status NOT IN ('RESERVED', 'SENT') OR job.control_seq IS DISTINCT FROM expected_seq
     OR new_status NOT IN ('SENT', 'FAILED')
     OR (new_status = 'SENT' AND (job.status <> 'RESERVED' OR digest !~ '^[0-9a-f]{64}$'))
     OR (new_status = 'FAILED' AND digest IS NOT NULL AND digest !~ '^[0-9a-f]{64}$')
     OR (job.status = 'SENT' AND (new_status <> 'FAILED' OR digest IS DISTINCT FROM job.payload_hash))
     OR (new_status = 'SENT' AND failure IS NOT NULL)
     OR (new_status = 'FAILED' AND (failure IS NULL OR failure !~ '^[A-Z0-9_]{1,64}$')) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_PTZ_MARK_INVALID';
  END IF;
  UPDATE farm.camera_ptz_commands SET status = new_status, payload_hash = digest, error_code = failure,
    completed_at = CASE WHEN new_status = 'FAILED' THEN clock_timestamp() END
    WHERE request_id = request;
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION service_rpc.camera_ptz_for_result(request uuid, p_node text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE job farm.camera_ptz_commands%ROWTYPE; slot smallint;
BEGIN
  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node, 'IDENTITY_NOT_ACTIVE'); RETURN NULL; END IF;
    RAISE;
  END;
  SELECT c.* INTO job FROM farm.camera_ptz_commands c JOIN iot.gateways g ON g.gateway_id = c.gateway_id
    WHERE c.request_id = request AND g.node_id = p_node AND c.status = 'SENT';
  IF NOT FOUND THEN
    PERFORM service_rpc.log_control_drop(p_node, 'RESULT_NOT_WAITING'); RETURN NULL; END IF;  -- 没有这一条，或者已经到点、已经收过
  SELECT c.slot_no INTO slot FROM farm.cameras c
  WHERE c.organization_id = job.organization_id AND c.camera_id = job.camera_id;
  RETURN jsonb_build_object('request_id', job.request_id, 'node', p_node, 'camera_no', slot,
    'preset_no', job.preset_no, 'action', job.action, 'direction', job.direction, 'step', job.step,
    'epoch', job.control_epoch, 'nonce', job.control_nonce, 'boot_id', job.boot_id,
    'seq', job.control_seq, 'payload_hash', job.payload_hash,
    'expires_at_ms', floor(extract(epoch FROM job.expires_at) * 1000)::bigint);
END $$;

CREATE OR REPLACE FUNCTION service_rpc.camera_ptz_record(request uuid, p_node text, p_epoch bigint, p_nonce text,
    p_boot text, p_seq bigint, digest text, result_status text, failure text, p_pan numeric, p_tilt numeric,
    p_zoom numeric, observed_ms bigint) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  job farm.camera_ptz_commands%ROWTYPE;
  state_row iot.sensor_control_state%ROWTYPE;
  job_node text;
BEGIN
  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node, 'IDENTITY_NOT_ACTIVE'); RETURN false; END IF;
    RAISE;
  END;
  SELECT * INTO job FROM farm.camera_ptz_commands WHERE request_id = request FOR UPDATE;
  SELECT g.node_id INTO job_node FROM iot.gateways g WHERE g.gateway_id = job.gateway_id;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id = job.gateway_id;
  IF job.request_id IS NULL OR job.status <> 'SENT' OR job_node IS DISTINCT FROM p_node
     OR job.control_epoch IS DISTINCT FROM p_epoch OR job.control_nonce IS DISTINCT FROM p_nonce
     OR job.boot_id IS DISTINCT FROM p_boot OR job.control_seq IS DISTINCT FROM p_seq
     OR job.payload_hash IS DISTINCT FROM digest
     OR state_row.control_epoch IS DISTINCT FROM p_epoch
     OR state_row.current_boot_nonce IS DISTINCT FROM p_nonce
     OR state_row.boot_id IS DISTINCT FROM p_boot
     OR job.expires_at + interval '10 seconds' <= clock_timestamp()
     OR observed_ms IS NULL OR observed_ms < floor(extract(epoch FROM job.created_at) * 1000)::bigint - 10000
     OR observed_ms > floor(extract(epoch FROM job.expires_at) * 1000)::bigint + 10000
     OR result_status IS NULL OR result_status NOT IN ('OK', 'FAILED')
     OR (result_status = 'OK' AND (failure IS NOT NULL
         OR (job.action <> 'END' AND (p_pan IS NULL OR p_tilt IS NULL OR p_zoom IS NULL))))
     OR (result_status = 'FAILED' AND (failure IS NULL OR failure !~ '^[A-Z0-9_]{1,64}$'))
     OR p_pan NOT BETWEEN -100000 AND 100000 OR p_tilt NOT BETWEEN -100000 AND 100000
     OR p_zoom NOT BETWEEN -100000 AND 100000 THEN
    PERFORM service_rpc.log_control_drop(p_node, CASE
      WHEN job.request_id IS NULL OR job.status <> 'SENT' OR job.expires_at + interval '10 seconds' <= clock_timestamp()
        THEN 'RESULT_LATE'
      WHEN state_row.control_epoch IS DISTINCT FROM p_epoch OR state_row.boot_id IS DISTINCT FROM p_boot
        OR state_row.current_boot_nonce IS DISTINCT FROM p_nonce THEN 'BOX_RESTARTED'
      WHEN observed_ms < floor(extract(epoch FROM job.created_at) * 1000)::bigint - 10000
        OR observed_ms > floor(extract(epoch FROM job.expires_at) * 1000)::bigint + 10000 THEN 'BOX_CLOCK_WRONG'
      ELSE 'RESULT_INVALID' END);
    RETURN false;
  END IF;
  UPDATE farm.camera_ptz_commands SET status = result_status, error_code = failure,
    pan_deg = p_pan, tilt_deg = p_tilt, zoom = p_zoom, observed_at_ms = observed_ms, completed_at = clock_timestamp()
    WHERE request_id = request;
  IF result_status = 'OK' AND job.action = 'SAVE' THEN
    PERFORM farm._camera_ptz_saved(request);
  END IF;
  RETURN true;
END $$;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['camera_ptz_claim()', 'camera_ptz_mark(uuid,bigint,text,text,text)',
      'camera_ptz_for_result(uuid,text)',
      'camera_ptz_record(uuid,text,bigint,text,text,bigint,text,text,text,numeric,numeric,numeric,bigint)'] LOOP
    EXECUTE format('ALTER FUNCTION service_rpc.%s OWNER TO huahai_config_dispatch_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION service_rpc.%s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION service_rpc.%s TO huahai_config_dispatch', f);
  END LOOP;
END $$;

-- ── 预览图上传（约定 C，入口照 121 的 camera_intake_*）────────────────────────────────
CREATE OR REPLACE FUNCTION farm.camera_preview_begin(p_node text, p_nonce text, p_request uuid, p_captured_at text,
    p_byte_size bigint, p_sha256 text, p_grant_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  box record;
  cmd farm.camera_ptz_commands%ROWTYPE;
  existing farm.camera_ptz_previews%ROWTYPE;
  have_existing boolean;
  uploader uuid;
  captured timestamptz;
  now_at timestamptz := clock_timestamp();
  expires timestamptz := clock_timestamp() + interval '10 minutes';
  new_asset uuid;
  new_upload uuid;
BEGIN
  SELECT * INTO box FROM farm._camera_intake_enter(p_node, p_nonce);   -- 按盒子串行
  captured := farm._camera_intake_time(p_captured_at);
  IF p_request IS NULL OR captured IS NULL OR p_byte_size IS NULL
     OR p_byte_size < 1 OR p_sha256 IS NULL OR p_sha256 !~ '^[0-9a-f]{64}$' OR p_grant_hash IS NULL OR p_grant_hash !~ '^[0-9a-f]{64}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT * INTO cmd FROM farm.camera_ptz_commands c
  WHERE c.request_id = p_request AND c.gateway_id = box.gateway_id AND c.organization_id = box.organization_id
    AND c.action IN ('GOTO', 'STEP');
  IF NOT FOUND THEN RETURN jsonb_build_object('state', 'REJECTED', 'reason', 'UNKNOWN_COMMAND'); END IF;
  SELECT * INTO existing FROM farm.camera_ptz_previews p WHERE p.request_id = p_request FOR UPDATE;
  have_existing := FOUND;
  IF have_existing AND existing.state = 'DONE' THEN RETURN jsonb_build_object('state', 'DONE'); END IF;
  IF now_at > cmd.expires_at + interval '2 minutes' THEN
    RETURN jsonb_build_object('state', 'REJECTED', 'reason', 'LATE'); END IF;
  IF p_byte_size > 3000000 THEN
    RETURN jsonb_build_object('state', 'REJECTED', 'reason', 'TOO_LARGE'); END IF;
  IF captured NOT BETWEEN cmd.created_at - interval '10 seconds' AND cmd.expires_at + interval '10 seconds' THEN
    RETURN jsonb_build_object('state', 'REJECTED', 'reason', 'BAD_TIME'); END IF;

  IF have_existing THEN
    -- 没传完或作废过的再领：沿用这张单和资产行，换通行证和这次的大小、摘要
    UPDATE farm.camera_ptz_previews p SET captured_at = captured, sha256 = p_sha256, byte_size = p_byte_size,
      grant_hash = p_grant_hash, grant_expires_at = expires, used_at = NULL, state = 'PENDING'
    WHERE p.preview_id = existing.preview_id;
    UPDATE farm.media_assets a SET byte_size = p_byte_size, upload_state = 'PENDING', upload_expires_at = expires
    WHERE a.asset_id = existing.asset_id;
    new_upload := existing.preview_id;
  ELSE
    SELECT t.actor_id INTO uploader FROM farm.runtime_task_actors t WHERE t.organization_id = box.organization_id;
    IF uploader IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:NOT_READY'; END IF;
    INSERT INTO farm.media_assets(organization_id, uploaded_by, client_asset_id, content_type, byte_size,
                                  upload_state, upload_expires_at, upload_purpose)
    VALUES (box.organization_id, uploader, gen_random_uuid(), 'image/jpeg', p_byte_size,
            'PENDING', expires, 'CAMERA_PREVIEW')
    RETURNING asset_id INTO new_asset;
    INSERT INTO farm.camera_ptz_previews(organization_id, gateway_id, request_id, captured_at, sha256, byte_size,
                                         asset_id, grant_hash, grant_expires_at)
    VALUES (box.organization_id, box.gateway_id, p_request, captured, p_sha256, p_byte_size,
            new_asset, p_grant_hash, expires)
    RETURNING preview_id INTO new_upload;
  END IF;
  RETURN jsonb_build_object('state', 'UPLOAD', 'upload_id', new_upload);
EXCEPTION WHEN data_exception THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';   -- 不把原值带出去
END $$;

CREATE OR REPLACE FUNCTION farm.camera_preview_target(p_node text, p_upload_id uuid, p_grant_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE box record; result jsonb;
BEGIN
  SELECT * INTO box FROM farm._camera_intake_gateway(p_node);
  UPDATE farm.camera_ptz_previews p SET used_at = clock_timestamp()
  WHERE p.preview_id = p_upload_id AND p.gateway_id = box.gateway_id AND p.state = 'PENDING'
    AND p.grant_hash = p_grant_hash AND p.used_at IS NULL AND p.grant_expires_at > clock_timestamp()
  RETURNING jsonb_build_object('asset_id', p.asset_id, 'byte_size', p.byte_size, 'sha256', p.sha256) INTO result;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:GRANT_INVALID'; END IF;
  RETURN result;
END $$;

CREATE OR REPLACE FUNCTION farm.camera_preview_complete(p_node text, p_upload_id uuid, p_width integer,
    p_height integer) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE preview farm.camera_ptz_previews%ROWTYPE;
BEGIN
  IF p_width IS NULL OR p_height IS NULL OR p_width < 1 OR p_height < 1 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT p.* INTO preview FROM farm.camera_ptz_previews p JOIN iot.gateways g ON g.gateway_id = p.gateway_id
  WHERE p.preview_id = p_upload_id AND g.node_id = p_node FOR UPDATE OF p;
  IF NOT FOUND OR preview.state = 'FAILED' THEN RAISE EXCEPTION 'HUAI_REASON:GRANT_INVALID'; END IF;
  IF preview.state = 'PENDING' THEN
    UPDATE farm.media_assets a SET upload_state = 'VERIFIED', sha256 = preview.sha256, object_key = a.asset_id::text
    WHERE a.asset_id = preview.asset_id;
    UPDATE farm.camera_ptz_previews p SET state = 'DONE', width = p_width, height = p_height
    WHERE p.preview_id = preview.preview_id;
  END IF;
  RETURN jsonb_build_object('preview_id', preview.preview_id);
END $$;

CREATE OR REPLACE FUNCTION farm.camera_preview_reject(p_node text, p_upload_id uuid, p_grant_hash text,
    p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE asset uuid;
BEGIN
  UPDATE farm.camera_ptz_previews p SET state = 'FAILED'
  FROM iot.gateways g
  WHERE p.preview_id = p_upload_id AND p.state = 'PENDING' AND p.grant_hash = p_grant_hash
    AND g.gateway_id = p.gateway_id AND g.node_id = p_node
  RETURNING p.asset_id INTO asset;
  UPDATE farm.media_assets a SET upload_state = 'FAILED' WHERE a.asset_id = asset;
END $$;

-- 存满 7 天的预览图：删预览行和它的资产行（只删 CAMERA_PREVIEW），返回资产编号给收图服务删文件。
-- 一张一张删、各自一个保存点：资产行被别的表引用着的（接口已不让预览图进任务和记录，防的是漏网的）
-- 跳过并记一笔日志，不连累同一批的其余几张；跳过的不占 p_limit 的名额。
CREATE OR REPLACE FUNCTION farm.camera_preview_purge(p_limit integer) RETURNS uuid[]
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  gone uuid[] := '{}';
  doomed record;
BEGIN
  IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 1000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  FOR doomed IN
    SELECT p.preview_id, p.asset_id FROM farm.camera_ptz_previews p
    WHERE p.captured_at < clock_timestamp() - interval '7 days'
    ORDER BY p.captured_at FOR UPDATE SKIP LOCKED
  LOOP
    EXIT WHEN cardinality(gone) >= p_limit;
    BEGIN
      DELETE FROM farm.camera_ptz_previews p WHERE p.preview_id = doomed.preview_id;
      DELETE FROM farm.media_assets a WHERE a.asset_id = doomed.asset_id AND a.upload_purpose = 'CAMERA_PREVIEW';
      gone := gone || doomed.asset_id;
    EXCEPTION WHEN foreign_key_violation THEN
      RAISE LOG 'HUAI_CAMERA_PREVIEW_PURGE_SKIPPED preview_id=% reason=REFERENCED', doomed.preview_id;
    END;
  END LOOP;
  RETURN gone;
END $$;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['camera_preview_begin(text,text,uuid,text,bigint,text,text)',
      'camera_preview_target(text,uuid,text)', 'camera_preview_complete(text,uuid,integer,integer)',
      'camera_preview_reject(text,uuid,text,text)', 'camera_preview_purge(integer)'] LOOP
    EXECUTE format('ALTER FUNCTION farm.%s OWNER TO huahai_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION farm.%s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION farm.%s TO huahai_camera_intake', f);
  END LOOP;
END $$;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m149_contract) THEN
    RAISE EXCEPTION '149 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
