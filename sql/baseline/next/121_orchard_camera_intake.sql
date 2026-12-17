-- 121：果园摄像头第 1 期——收图表、收图账号、收图函数
--   （设计稿 docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md §5.3、§5.9；第 1 期计划 Task 2 与“约定 A”的 121 部分、“约定 C”）。
--
--   新表（farm 模式，属主 huahai_owner，REVOKE PUBLIC，开启并强制行级安全）：
--   farm.camera_rounds          一台盒子一个整点一轮，UNIQUE(gateway_id, scheduled_at)；expected_views 是 scheduled_at 那一刻
--                               应到的视角，和谁先建、什么时候建无关；只追加。运行账号只有 SELECT。
--   farm.camera_round_failures  盒子上报的“没拍到”；同一轮、同一相机、同一预置位、同一原因只记一行；只追加。运行账号只有 SELECT。
--   farm.camera_photos          一张照片一行，只追加。运行账号只有 SELECT。
--   farm.camera_uploads         上传单；通行证只存 sha256；同一 (相机, 拍摄时间, sha256) 只有一张没作废的。不授给任何角色。
--   farm.camera_upload_nonces   用过的随机数，留 1 小时。不授给任何角色（没有 organization_id，开启行级安全但不建策略）。
--   前四张的策略是 company_boundary = organization_id = farm.company()。
--
--   角色 huahai_camera_intake（NOLOGIN NOINHERIT NOBYPASSRLS）：只有 farm 的 USAGE 和 5 个收图函数的 EXECUTE，没有表权限。
--   登录账号 huahai_camera_intake_login 由部署脚本建，迁移不建可登录账号。
--
--   收图函数（SECURITY DEFINER，属主 huahai_owner，出错 HUAI_REASON:<码>，整个调用回滚）：
--     camera_intake_plan / camera_intake_begin / camera_intake_target / camera_intake_complete / camera_intake_reject。
--   参数 p_node 是设备接口路径里的盒子编号 = iot.gateways.node_id（和 service_rpc.sensor_control_require_identity 一致），
--   不是 gateway_code。
--   farm.camera_round_ensure(uuid, timestamptz)：没有就建轮次，有就返回原来的，那一刻一个视角都没有时不建、返回空。
--   给 huahai_farm_runtime，只能建本公司盒子的。
--   视角按时间取：清单用现在的版本，轮次用 scheduled_at 的版本，照片用拍摄那一刻的版本（那时还没有版本就用最早的一版）。
--   清单只列有启用视角的相机（还没建视角、视角已停用的不列），免得盒子照拍、每张都被拒；一台都没有时 cameras 是空数组。
--   换相机（拆旧装新、同一编号）后，旧相机没传完的照片不会记到新相机名下：拍摄时间早于现在这台相机的 activated_at
--   按 UNKNOWN_CAMERA 拒绝；“没拍到”的上报里轮次时间早于 activated_at 的不记。
--   下划线开头的 5 个是内部函数，不授给任何人。
--
--   并发：
--     · 领上传单、取清单、建轮次按盒子串行（事务级咨询锁 camera-intake:<gateway_id>），同一张照片不会领出两张上传单；
--       唯一约束再兜一层。
--     · 通行证用一条带条件的 UPDATE 核销，两个 PUT 同时到只有一个成功。
--     · 登记完成、作废先锁上传行；已完成的再次登记返回原照片，再作废不起作用。
--     · 作废要带通行证：旧的 PUT 超时后来作废，不会误伤盒子重新领的单。
--
-- 依赖 120。不依赖也不改动 130–132（生产上会在它们之后执行）。不改现有表结构和函数；不在历史投影函数指纹契约内。
-- 可重复执行。
-- 回退：sql/baseline/next/rollback/121_orchard_camera_intake_down.sql（有照片或上传单、或登录账号还在时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查
DO $$
BEGIN
  IF to_regclass('farm.cameras') IS NULL OR to_regclass('farm.camera_views') IS NULL
     OR to_regclass('farm.camera_schedules') IS NULL THEN
    RAISE EXCEPTION '121 被拒绝：120 尚未执行（farm.cameras / camera_views / camera_schedules 不存在），先执行 120'
      USING ERRCODE = '55000';
  END IF;
  IF to_regclass('farm.runtime_task_actors') IS NULL THEN
    RAISE EXCEPTION '121 被拒绝：缺少 farm.runtime_task_actors' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 角色（写法照 110）────────────────────────────────────────────────────────────
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_camera_intake') THEN
    CREATE ROLE huahai_camera_intake NOLOGIN NOINHERIT NOBYPASSRLS;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_camera_intake' AND
      (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit)) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_INTAKE_ROLE_UNSAFE';
  END IF;
END $$;
GRANT USAGE ON SCHEMA farm TO huahai_camera_intake;

-- ── 轮次 ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_rounds (
    round_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    scheduled_at timestamptz NOT NULL,
    ai_round boolean NOT NULL,
    expected_views jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_rounds_pkey PRIMARY KEY (round_id),
    CONSTRAINT camera_rounds_organization_key UNIQUE (organization_id, round_id),
    CONSTRAINT camera_rounds_slot_key UNIQUE (gateway_id, scheduled_at),
    CONSTRAINT camera_rounds_hour_check CHECK (
      date_trunc('hour', scheduled_at AT TIME ZONE 'Asia/Shanghai') = scheduled_at AT TIME ZONE 'Asia/Shanghai'),
    CONSTRAINT camera_rounds_expected_check CHECK (jsonb_typeof(expected_views) = 'array')
);

CREATE TABLE IF NOT EXISTS farm.camera_round_failures (
    failure_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    round_id uuid NOT NULL,
    camera_id uuid,
    preset_no smallint,
    reason text NOT NULL,
    reported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_round_failures_pkey PRIMARY KEY (failure_id),
    CONSTRAINT camera_round_failures_round_fkey FOREIGN KEY (organization_id, round_id)
      REFERENCES farm.camera_rounds(organization_id, round_id),
    CONSTRAINT camera_round_failures_camera_fkey FOREIGN KEY (organization_id, camera_id)
      REFERENCES farm.cameras(organization_id, camera_id),
    CONSTRAINT camera_round_failures_preset_check CHECK (preset_no BETWEEN 1 AND 300),
    CONSTRAINT camera_round_failures_reason_check
      CHECK (reason IN ('UNREACHABLE', 'AUTH_FAILED', 'TIMEOUT', 'CARD_FULL'))
);
CREATE UNIQUE INDEX IF NOT EXISTS camera_round_failures_once_uq ON farm.camera_round_failures (
    round_id, coalesce(camera_id, '00000000-0000-0000-0000-000000000000'::uuid),
    coalesce(preset_no, (-1)::smallint), reason);

-- ── 上传单和随机数 ────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_uploads (
    upload_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    camera_id uuid NOT NULL,
    view_id uuid NOT NULL REFERENCES farm.camera_views(view_id),
    round_id uuid,
    kind text NOT NULL,
    captured_at timestamptz NOT NULL,
    sha256 text NOT NULL,
    byte_size bigint NOT NULL,
    asset_id uuid NOT NULL,
    thumb_asset_id uuid NOT NULL DEFAULT gen_random_uuid(),   -- 先定下编号，传完才建资产行
    grant_hash text NOT NULL,
    grant_expires_at timestamptz NOT NULL,
    used_at timestamptz,
    state text NOT NULL DEFAULT 'PENDING',
    reject_reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_uploads_pkey PRIMARY KEY (upload_id),
    CONSTRAINT camera_uploads_asset_key UNIQUE (asset_id),
    CONSTRAINT camera_uploads_thumb_key UNIQUE (thumb_asset_id),
    CONSTRAINT camera_uploads_camera_fkey FOREIGN KEY (organization_id, camera_id)
      REFERENCES farm.cameras(organization_id, camera_id),
    CONSTRAINT camera_uploads_round_fkey FOREIGN KEY (organization_id, round_id)
      REFERENCES farm.camera_rounds(organization_id, round_id),
    CONSTRAINT camera_uploads_asset_fkey FOREIGN KEY (organization_id, asset_id)
      REFERENCES farm.media_assets(organization_id, asset_id),
    CONSTRAINT camera_uploads_kind_check CHECK (kind IN ('DAY_ROUND', 'INTRUSION')),
    CONSTRAINT camera_uploads_kind_round_check CHECK ((kind = 'DAY_ROUND') = (round_id IS NOT NULL)),
    CONSTRAINT camera_uploads_sha256_check CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_uploads_size_check CHECK (byte_size BETWEEN 1 AND 3000000),
    CONSTRAINT camera_uploads_grant_check CHECK (grant_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_uploads_state_check CHECK (state IN ('PENDING', 'DONE', 'FAILED'))
);
CREATE UNIQUE INDEX IF NOT EXISTS camera_uploads_once_uq
    ON farm.camera_uploads (camera_id, captured_at, sha256) WHERE state <> 'FAILED';

CREATE TABLE IF NOT EXISTS farm.camera_upload_nonces (
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    nonce text NOT NULL,
    seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_upload_nonces_pkey PRIMARY KEY (gateway_id, nonce)
);

-- ── 照片 ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_photos (
    photo_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL,
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    camera_id uuid NOT NULL,
    view_id uuid NOT NULL REFERENCES farm.camera_views(view_id),
    unit_id uuid NOT NULL,
    round_id uuid,
    kind text NOT NULL,
    captured_at timestamptz NOT NULL,                          -- 盒子时间
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),-- 平台时间
    asset_id uuid NOT NULL,
    thumb_asset_id uuid,
    sha256 text NOT NULL,
    width integer NOT NULL,
    height integer NOT NULL,
    CONSTRAINT camera_photos_pkey PRIMARY KEY (photo_id),
    CONSTRAINT camera_photos_asset_key UNIQUE (asset_id),
    CONSTRAINT camera_photos_thumb_key UNIQUE (thumb_asset_id),
    CONSTRAINT camera_photos_camera_fkey FOREIGN KEY (organization_id, camera_id)
      REFERENCES farm.cameras(organization_id, camera_id),
    CONSTRAINT camera_photos_unit_fkey FOREIGN KEY (organization_id, unit_id)
      REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT camera_photos_round_fkey FOREIGN KEY (organization_id, round_id)
      REFERENCES farm.camera_rounds(organization_id, round_id),
    CONSTRAINT camera_photos_asset_fkey FOREIGN KEY (organization_id, asset_id)
      REFERENCES farm.media_assets(organization_id, asset_id),
    CONSTRAINT camera_photos_thumb_fkey FOREIGN KEY (organization_id, thumb_asset_id)
      REFERENCES farm.media_assets(organization_id, asset_id),
    CONSTRAINT camera_photos_kind_check CHECK (kind IN ('DAY_ROUND', 'INTRUSION')),
    CONSTRAINT camera_photos_sha256_check CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT camera_photos_pixels_check CHECK (width > 0 AND height > 0)
);
CREATE INDEX IF NOT EXISTS camera_photos_camera_idx ON farm.camera_photos (camera_id, captured_at DESC);
CREATE INDEX IF NOT EXISTS camera_photos_round_idx ON farm.camera_photos (round_id);

-- ── 属主、只追加、行级安全、授权 ────────────────────────────────────────────────────
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['camera_rounds', 'camera_round_failures', 'camera_photos',
                           'camera_uploads', 'camera_upload_nonces'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE farm.%I FROM PUBLIC', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    IF t <> 'camera_upload_nonces' THEN
      EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
      EXECUTE format('CREATE POLICY company_boundary ON farm.%I '
                     'USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company())', t);
    END IF;
  END LOOP;
  FOREACH t IN ARRAY ARRAY['camera_rounds', 'camera_round_failures', 'camera_photos'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS immutable_history ON farm.%I', t);
    EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I '
                   'FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()', t);
    EXECUTE format('GRANT SELECT ON TABLE farm.%I TO huahai_farm_runtime', t);
  END LOOP;
END $$;

-- ── 内部函数 ─────────────────────────────────────────────────────────────────────
-- 盒子在用才返回：盒子、基地、公司都 ACTIVE，且至少有 1 台在用相机
CREATE OR REPLACE FUNCTION farm._camera_intake_gateway(p_node text, OUT gateway_id uuid, OUT organization_id uuid)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  SELECT g.gateway_id, s.organization_id INTO gateway_id, organization_id
  FROM iot.gateways g
  JOIN iot.stations s ON s.station_id = g.station_id
  JOIN iot.organizations o ON o.organization_id = s.organization_id
  WHERE g.node_id = p_node AND g.auth_status = 'ACTIVE' AND s.status = 'ACTIVE' AND o.status = 'ACTIVE'
    AND EXISTS (SELECT 1 FROM farm.cameras c
                WHERE c.gateway_id = g.gateway_id AND c.organization_id = s.organization_id AND c.status = 'ACTIVE');
  IF gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_NOT_IN_SERVICE'; END IF;
END
$$;

-- 签名请求的入口：核对盒子、按盒子串行、记随机数
CREATE OR REPLACE FUNCTION farm._camera_intake_enter(p_node text, p_nonce text,
                                                    OUT gateway_id uuid, OUT organization_id uuid)
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
#variable_conflict use_column
DECLARE
  box record;
BEGIN
  IF p_nonce IS NULL OR p_nonce !~ '^[A-Za-z0-9_-]{16,64}$' THEN RAISE EXCEPTION 'HUAI_REASON:BAD_NONCE'; END IF;
  SELECT * INTO box FROM farm._camera_intake_gateway(p_node);
  PERFORM pg_advisory_xact_lock(hashtextextended('camera-intake:' || box.gateway_id::text, 0));
  DELETE FROM farm.camera_upload_nonces n
  WHERE n.gateway_id = box.gateway_id AND n.seen_at < clock_timestamp() - interval '1 hour';
  INSERT INTO farm.camera_upload_nonces(gateway_id, nonce) VALUES (box.gateway_id, p_nonce) ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:NONCE_REPLAYED'; END IF;
  _camera_intake_enter.gateway_id := box.gateway_id;
  _camera_intake_enter.organization_id := box.organization_id;
END
$$;

-- 某一刻这台盒子应有的视角：当时在用的相机，每个预置位取当时最新的一版（同时间按 view_id），且那一版是启用的
CREATE OR REPLACE FUNCTION farm._camera_views_at(p_gateway uuid, p_organization uuid, p_at timestamptz)
RETURNS TABLE(camera_id uuid, slot_no smallint, preset_no smallint, view_id uuid, unit_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT v.camera_id, v.slot_no, v.preset_no, v.view_id, v.unit_id
  FROM (
    SELECT DISTINCT ON (w.camera_id, w.preset_no) w.camera_id, c.slot_no, w.preset_no, w.view_id, w.unit_id, w.active
    FROM farm.cameras c
    JOIN farm.camera_views w ON w.camera_id = c.camera_id AND w.organization_id = c.organization_id
    WHERE c.gateway_id = p_gateway AND c.organization_id = p_organization
      AND c.activated_at <= p_at AND (c.removed_at IS NULL OR c.removed_at > p_at)
      AND w.created_at <= p_at
    ORDER BY w.camera_id, w.preset_no, w.created_at DESC, w.view_id DESC
  ) v
  WHERE v.active
$$;

-- 请求里的时间：必须带时区偏移；空值原样返回
CREATE OR REPLACE FUNCTION farm._camera_intake_time(p_value text) RETURNS timestamptz
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF p_value !~ '^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:?\d\d)$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  RETURN p_value::timestamptz;
END
$$;

-- 没有就建轮次；不核对公司，只给收图函数和 camera_round_ensure 用。
-- 返回空的两种情形：p_allow_empty 为假且那一刻一个视角都没有；这台盒子这一轮已记在别的公司名下（盒子刚换过公司）
CREATE OR REPLACE FUNCTION farm._camera_round_create(
    p_gateway uuid, p_organization uuid, p_scheduled_at timestamptz, p_allow_empty boolean) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result uuid;
  expected jsonb;
  round_hour smallint;
BEGIN
  IF p_scheduled_at IS NULL OR NOT isfinite(p_scheduled_at)
     OR date_trunc('hour', p_scheduled_at AT TIME ZONE 'Asia/Shanghai') <> p_scheduled_at AT TIME ZONE 'Asia/Shanghai' THEN
    RAISE EXCEPTION 'HUAI_REASON:BAD_ROUND';
  END IF;
  SELECT r.round_id INTO result FROM farm.camera_rounds r
  WHERE r.gateway_id = p_gateway AND r.organization_id = p_organization AND r.scheduled_at = p_scheduled_at;
  IF result IS NOT NULL THEN RETURN result; END IF;

  SELECT jsonb_agg(jsonb_build_object('camera_id', v.camera_id, 'preset_no', v.preset_no,
                                      'view_id', v.view_id, 'unit_id', v.unit_id) ORDER BY v.slot_no, v.preset_no)
  INTO expected FROM farm._camera_views_at(p_gateway, p_organization, p_scheduled_at) v;
  IF expected IS NULL AND NOT p_allow_empty THEN RETURN NULL; END IF;

  PERFORM pg_advisory_xact_lock(hashtextextended('camera-intake:' || p_gateway::text, 0));
  round_hour := extract(hour FROM p_scheduled_at AT TIME ZONE 'Asia/Shanghai');
  INSERT INTO farm.camera_rounds(organization_id, gateway_id, scheduled_at, ai_round, expected_views)
  VALUES (
    p_organization, p_gateway, p_scheduled_at,
    round_hour = ANY (coalesce((SELECT c.ai_hours FROM farm.camera_schedules c
                                WHERE c.gateway_id = p_gateway AND c.organization_id = p_organization),
                               '{11,15}'::smallint[])),
    coalesce(expected, '[]'::jsonb))
  ON CONFLICT (gateway_id, scheduled_at) DO NOTHING
  RETURNING round_id INTO result;
  IF result IS NULL THEN
    SELECT r.round_id INTO result FROM farm.camera_rounds r
    WHERE r.gateway_id = p_gateway AND r.organization_id = p_organization AND r.scheduled_at = p_scheduled_at;
  END IF;
  RETURN result;
END
$$;

-- ── 给例行任务：本公司盒子的轮次 ────────────────────────────────────────────────────
-- 那一刻一个视角都没有时不建，返回空
CREATE OR REPLACE FUNCTION farm.camera_round_ensure(p_gateway uuid, p_scheduled_at timestamptz) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
    WHERE g.gateway_id = p_gateway AND s.organization_id = farm.company()
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_GATEWAY_INVALID' USING ERRCODE = '23514';
  END IF;
  RETURN farm._camera_round_create(p_gateway, farm.company(), p_scheduled_at, false);
END
$$;

-- ── 取相机清单 ───────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.camera_intake_plan(p_node text, p_nonce text) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  box record;
  cameras text;
  schedule text;
  canonical text;
BEGIN
  SELECT * INTO box FROM farm._camera_intake_enter(p_node, p_nonce);
  -- 没有启用视角的相机不进清单；枪机没有预置位，presets 是空数组
  -- 直接拼成规范 JSON（键按字母排、无空格；值只有枚举、数字、地址和时刻，没有要转义的字符），plan_version 就是它的 sha256
  SELECT string_agg(format('{"kind":"%s","lan_address":"%s","presets":[%s],"slot_no":%s}',
                           c.kind, host(c.lan_address), coalesce(v.presets, ''), c.slot_no), ',' ORDER BY c.slot_no)
  INTO cameras
  FROM farm.cameras c
  JOIN (SELECT w.camera_id, string_agg(w.preset_no::text, ',' ORDER BY w.preset_no) AS presets
        FROM farm._camera_views_at(box.gateway_id, box.organization_id, clock_timestamp()) w
        GROUP BY w.camera_id) v ON v.camera_id = c.camera_id
  WHERE c.gateway_id = box.gateway_id AND c.organization_id = box.organization_id AND c.status = 'ACTIVE';

  SELECT format('{"ai_hours":[%s],"capture_hours":[%s],"night_end":"%s","night_start":"%s"}',
                array_to_string(s.ai_hours, ','), array_to_string(s.capture_hours, ','),
                to_char(s.night_end, 'HH24:MI'), to_char(s.night_start, 'HH24:MI'))
  INTO schedule
  FROM farm.camera_schedules s
  WHERE s.gateway_id = box.gateway_id AND s.organization_id = box.organization_id;
  -- 没设过就用 120 里的默认值
  schedule := coalesce(schedule,
    '{"ai_hours":[11,15],"capture_hours":[7,9,11,13,15,17],"night_end":"06:00","night_start":"19:00"}');

  canonical := format('{"cameras":[%s],"schedule":%s,"timezone":"Asia/Shanghai"}', coalesce(cameras, ''), schedule);
  RETURN canonical::jsonb
    || jsonb_build_object('plan_version', encode(sha256(convert_to(canonical, 'UTF8')), 'hex'));
END
$$;

-- ── 领上传单 ─────────────────────────────────────────────────────────────────────
-- 返回的 items 与请求同序：{"state":"UPLOAD","upload_id","expires_at"} / {"state":"DONE","upload_id"} /
-- {"state":"REJECTED","reason"}；通行证明文由收图服务自己填。
-- failures_recorded = 已记下的条数（含以前报过的）；相机编号对不上、轮次时间不对或早于相机启用、
-- 那一刻一个视角都没有的不记、不计数。
CREATE OR REPLACE FUNCTION farm.camera_intake_begin(
    p_node text, p_nonce text, p_items jsonb, p_failures jsonb, p_grant_hashes text[]) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  box record;
  item record;
  existing record;
  uploader uuid;
  now_at timestamptz := clock_timestamp();
  expires timestamptz := now_at + interval '10 minutes';
  item_captured timestamptz;
  item_round timestamptz;
  item_camera uuid;
  item_view uuid;
  new_asset uuid;
  new_round uuid;
  new_upload uuid;
  refusal text;
  results jsonb := '[]'::jsonb;
  recorded integer := 0;
BEGIN
  SELECT * INTO box FROM farm._camera_intake_enter(p_node, p_nonce);
  IF jsonb_typeof(p_items) IS DISTINCT FROM 'array' OR jsonb_typeof(p_failures) IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  IF jsonb_array_length(p_items) > 20 OR jsonb_array_length(p_failures) > 20
     OR cardinality(p_grant_hashes) IS DISTINCT FROM jsonb_array_length(p_items)
     OR EXISTS (SELECT 1 FROM unnest(p_grant_hashes) h WHERE h IS NULL OR h !~ '^[0-9a-f]{64}$') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT t.actor_id INTO uploader FROM farm.runtime_task_actors t WHERE t.organization_id = box.organization_id;

  FOR item IN
    SELECT x.*, p_grant_hashes[x.n] AS grant_hash
    FROM ROWS FROM (jsonb_to_recordset(p_items) AS (camera_no integer, preset integer, kind text, round_at text,
                                                    captured_at text, byte_size bigint, sha256 text))
         WITH ORDINALITY AS x(camera_no, preset, kind, round_at, captured_at, byte_size, sha256, n)
    ORDER BY x.n
  LOOP
    item_captured := farm._camera_intake_time(item.captured_at);
    item_round := farm._camera_intake_time(item.round_at);
    IF item.camera_no IS NULL OR item.byte_size IS NULL OR item_captured IS NULL
       OR item.kind IS NULL OR item.kind NOT IN ('DAY_ROUND', 'INTRUSION')
       OR item.sha256 IS NULL OR item.sha256 !~ '^[0-9a-f]{64}$' THEN
      RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
    END IF;

    SELECT c.camera_id INTO item_camera FROM farm.cameras c
    WHERE c.gateway_id = box.gateway_id AND c.organization_id = box.organization_id
      AND c.slot_no = item.camera_no AND c.status = 'ACTIVE' AND c.activated_at <= item_captured;
    -- 视角记拍摄那一刻的版本；那时还没有任何版本就用最早的一版。选中的那一版停用了就是 UNKNOWN_VIEW。
    -- 枪机的视角预置位都是空、球机都不是空（120 的触发器保证），按预置位找不到也是 UNKNOWN_VIEW
    SELECT CASE WHEN v.active THEN v.view_id END INTO item_view FROM farm.camera_views v
    WHERE v.camera_id = item_camera AND v.organization_id = box.organization_id
      AND v.preset_no IS NOT DISTINCT FROM item.preset
    ORDER BY v.created_at <= item_captured DESC,
             CASE WHEN v.created_at <= item_captured THEN v.created_at END DESC,
             CASE WHEN v.created_at <= item_captured THEN v.view_id END DESC,
             v.created_at, v.view_id
    LIMIT 1;
    refusal := CASE
      WHEN item_camera IS NULL THEN 'UNKNOWN_CAMERA'
      WHEN item_view IS NULL THEN 'UNKNOWN_VIEW'
      WHEN item.byte_size NOT BETWEEN 1 AND 3000000 THEN 'TOO_LARGE'
      WHEN item_captured NOT BETWEEN now_at - interval '7 days' AND now_at + interval '5 minutes' THEN 'BAD_TIME'
      WHEN item.kind = 'INTRUSION' AND item_round IS NOT NULL THEN 'BAD_ROUND'
      WHEN item.kind = 'DAY_ROUND' AND (
        item_round IS NULL
        OR date_trunc('hour', item_round AT TIME ZONE 'Asia/Shanghai') <> item_round AT TIME ZONE 'Asia/Shanghai'
        OR item_captured NOT BETWEEN item_round - interval '5 minutes' AND item_round + interval '1 hour')
        THEN 'BAD_ROUND'
    END;
    IF refusal IS NOT NULL THEN
      results := results || jsonb_build_object('state', 'REJECTED', 'reason', refusal);
      CONTINUE;
    END IF;

    SELECT u.upload_id, u.state, u.asset_id INTO existing FROM farm.camera_uploads u
    WHERE u.camera_id = item_camera AND u.captured_at = item_captured AND u.sha256 = item.sha256
      AND u.state <> 'FAILED'
    FOR UPDATE;
    IF FOUND AND existing.state = 'DONE' THEN
      results := results || jsonb_build_object('state', 'DONE', 'upload_id', existing.upload_id);
      CONTINUE;
    ELSIF FOUND THEN
      UPDATE farm.camera_uploads u SET grant_hash = item.grant_hash, grant_expires_at = expires, used_at = NULL
      WHERE u.upload_id = existing.upload_id;
      UPDATE farm.media_assets a SET upload_expires_at = expires WHERE a.asset_id = existing.asset_id;
      new_upload := existing.upload_id;
    ELSE
      IF uploader IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:NOT_READY'; END IF;
      new_round := NULL;
      IF item.kind = 'DAY_ROUND' THEN
        new_round := farm._camera_round_create(box.gateway_id, box.organization_id, item_round, true);
        IF new_round IS NULL THEN
          results := results || jsonb_build_object('state', 'REJECTED', 'reason', 'BAD_ROUND');
          CONTINUE;
        END IF;
      END IF;
      INSERT INTO farm.media_assets(organization_id, uploaded_by, client_asset_id, content_type, byte_size,
                                    upload_state, upload_expires_at, upload_purpose)
      VALUES (box.organization_id, uploader, gen_random_uuid(), 'image/jpeg', item.byte_size,
              'PENDING', expires, 'CAMERA_PHOTO')
      RETURNING asset_id INTO new_asset;
      INSERT INTO farm.camera_uploads(organization_id, gateway_id, camera_id, view_id, round_id, kind, captured_at,
                                      sha256, byte_size, asset_id, grant_hash, grant_expires_at)
      VALUES (box.organization_id, box.gateway_id, item_camera, item_view, new_round, item.kind, item_captured,
              item.sha256, item.byte_size, new_asset, item.grant_hash, expires)
      RETURNING upload_id INTO new_upload;
    END IF;
    results := results || jsonb_build_object('state', 'UPLOAD', 'upload_id', new_upload, 'expires_at', expires);
  END LOOP;

  FOR item IN
    SELECT * FROM jsonb_to_recordset(p_failures) AS x(camera_no integer, preset integer, round_at text, reason text)
  LOOP
    item_round := farm._camera_intake_time(item.round_at);
    IF item_round IS NULL OR item.preset NOT BETWEEN 1 AND 300 OR item.reason IS NULL
       OR item.reason NOT IN ('UNREACHABLE', 'AUTH_FAILED', 'TIMEOUT', 'CARD_FULL') THEN
      RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
    END IF;
    SELECT c.camera_id INTO item_camera FROM farm.cameras c
    WHERE c.gateway_id = box.gateway_id AND c.organization_id = box.organization_id
      AND c.slot_no = item.camera_no AND c.status = 'ACTIVE' AND c.activated_at <= item_round;
    CONTINUE WHEN (item.camera_no IS NOT NULL AND item_camera IS NULL)
      OR date_trunc('hour', item_round AT TIME ZONE 'Asia/Shanghai') <> item_round AT TIME ZONE 'Asia/Shanghai'
      OR item_round NOT BETWEEN now_at - interval '7 days' AND now_at + interval '5 minutes';
    new_round := farm._camera_round_create(box.gateway_id, box.organization_id, item_round, false);
    CONTINUE WHEN new_round IS NULL;
    INSERT INTO farm.camera_round_failures(organization_id, round_id, camera_id, preset_no, reason)
    VALUES (box.organization_id, new_round, item_camera, item.preset, item.reason)
    ON CONFLICT DO NOTHING;
    recorded := recorded + 1;
  END LOOP;

  RETURN jsonb_build_object('items', results, 'failures_recorded', recorded);
EXCEPTION WHEN data_exception THEN
  -- 字段类型不对、数字越界、时间不存在等（22 类错误），不把原值带出去
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
END
$$;

-- ── 核销通行证 ───────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.camera_intake_target(p_node text, p_upload_id uuid, p_grant_hash text) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  box record;
  result jsonb;
BEGIN
  SELECT * INTO box FROM farm._camera_intake_gateway(p_node);
  UPDATE farm.camera_uploads u SET used_at = clock_timestamp()
  WHERE u.upload_id = p_upload_id AND u.gateway_id = box.gateway_id AND u.state = 'PENDING'
    AND u.grant_hash = p_grant_hash AND u.used_at IS NULL AND u.grant_expires_at > clock_timestamp()
  RETURNING jsonb_build_object('asset_id', u.asset_id, 'thumb_asset_id', u.thumb_asset_id,
                               'byte_size', u.byte_size, 'sha256', u.sha256) INTO result;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:GRANT_INVALID'; END IF;
  RETURN result;
END
$$;

-- ── 传完登记 ─────────────────────────────────────────────────────────────────────
-- 缩略图两个参数同时给或同时为空（没做成缩略图）。已登记过的返回原来那张。
CREATE OR REPLACE FUNCTION farm.camera_intake_complete(
    p_node text, p_upload_id uuid, p_width int, p_height int, p_thumb_sha256 text, p_thumb_bytes bigint)
RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  upload farm.camera_uploads%ROWTYPE;
  photo uuid;
  thumb uuid;
BEGIN
  IF p_width IS NULL OR p_height IS NULL OR p_width < 1 OR p_height < 1
     OR (p_thumb_sha256 IS NULL) <> (p_thumb_bytes IS NULL)
     OR p_thumb_sha256 !~ '^[0-9a-f]{64}$' OR p_thumb_bytes < 1 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT u.* INTO upload FROM farm.camera_uploads u JOIN iot.gateways g ON g.gateway_id = u.gateway_id
  WHERE u.upload_id = p_upload_id AND g.node_id = p_node FOR UPDATE OF u;
  IF NOT FOUND OR upload.state = 'FAILED' THEN RAISE EXCEPTION 'HUAI_REASON:GRANT_INVALID'; END IF;
  IF upload.state = 'DONE' THEN
    SELECT p.photo_id INTO STRICT photo FROM farm.camera_photos p WHERE p.asset_id = upload.asset_id;
    RETURN jsonb_build_object('photo_id', photo);
  END IF;

  UPDATE farm.media_assets a SET upload_state = 'VERIFIED', sha256 = upload.sha256, object_key = a.asset_id::text
  WHERE a.asset_id = upload.asset_id;
  IF p_thumb_sha256 IS NOT NULL THEN
    thumb := upload.thumb_asset_id;
    INSERT INTO farm.media_assets(asset_id, organization_id, uploaded_by, client_asset_id, object_key, sha256,
                                  content_type, byte_size, upload_state, upload_purpose)
    SELECT thumb, a.organization_id, a.uploaded_by, gen_random_uuid(), thumb::text, p_thumb_sha256,
           'image/jpeg', p_thumb_bytes, 'VERIFIED', 'CAMERA_THUMB'
    FROM farm.media_assets a WHERE a.asset_id = upload.asset_id;
  END IF;
  INSERT INTO farm.camera_photos(organization_id, gateway_id, camera_id, view_id, unit_id, round_id, kind,
                                 captured_at, asset_id, thumb_asset_id, sha256, width, height)
  SELECT upload.organization_id, upload.gateway_id, upload.camera_id, upload.view_id, v.unit_id, upload.round_id,
         upload.kind, upload.captured_at, upload.asset_id, thumb, upload.sha256, p_width, p_height
  FROM farm.camera_views v WHERE v.view_id = upload.view_id
  RETURNING photo_id INTO photo;
  UPDATE farm.camera_uploads u SET state = 'DONE' WHERE u.upload_id = upload.upload_id;
  RETURN jsonb_build_object('photo_id', photo);
END
$$;

-- ── 作废 ─────────────────────────────────────────────────────────────────────────
-- 只作废还没传完、且通行证还是这一张的；已完成、已作废、或盒子已重新领单换了通行证的不动，也不报错
CREATE OR REPLACE FUNCTION farm.camera_intake_reject(p_node text, p_upload_id uuid, p_grant_hash text, p_reason text)
RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  asset uuid;
BEGIN
  UPDATE farm.camera_uploads u SET state = 'FAILED', reject_reason = left(p_reason, 64)
  FROM iot.gateways g
  WHERE u.upload_id = p_upload_id AND u.state = 'PENDING' AND u.grant_hash = p_grant_hash
    AND g.gateway_id = u.gateway_id AND g.node_id = p_node
  RETURNING u.asset_id INTO asset;
  UPDATE farm.media_assets a SET upload_state = 'FAILED' WHERE a.asset_id = asset;
END
$$;

-- ── 函数属主和授权 ────────────────────────────────────────────────────────────────
DO $$
DECLARE
  f text;
BEGIN
  FOREACH f IN ARRAY ARRAY[
    '_camera_intake_gateway(text)', '_camera_intake_enter(text,text)', '_camera_views_at(uuid,uuid,timestamptz)',
    '_camera_intake_time(text)', '_camera_round_create(uuid,uuid,timestamptz,boolean)', 'camera_round_ensure(uuid,timestamptz)',
    'camera_intake_plan(text,text)', 'camera_intake_begin(text,text,jsonb,jsonb,text[])',
    'camera_intake_target(text,uuid,text)', 'camera_intake_complete(text,uuid,integer,integer,text,bigint)',
    'camera_intake_reject(text,uuid,text,text)'] LOOP
    EXECUTE format('ALTER FUNCTION farm.%s OWNER TO huahai_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION farm.%s FROM PUBLIC', f);
    IF f LIKE 'camera\_intake\_%' THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION farm.%s TO huahai_camera_intake', f);
    END IF;
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION farm.camera_round_ensure(uuid, timestamptz) TO huahai_farm_runtime;

COMMIT;
