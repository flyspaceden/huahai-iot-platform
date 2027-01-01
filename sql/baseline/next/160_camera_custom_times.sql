-- 160：拍照时间精确到分钟，加“马上拍一次”（设计稿 docs/plans/ORCHARD_CAMERA_CUSTOM_TIMES_DESIGN_20270101.md）。
--
--   farm.camera_schedules  加 capture_minutes、ai_minutes（当天第几分钟，8:15 = 495），以它们为准；最多 48 个，
--                          任两个至少隔 10 分钟（跨零点也算）。capture_hours、ai_hours 变成由它们算出来的整点部分，
--                          给没升级的盒子程序和旧版后端用；旧版后端只写整点时反过来补分钟（触发器 camera_schedules_minutes）。
--                          原有计划逐行换算，时间不变。
--   farm.camera_rounds            约束从“整点”放宽到“整分钟”。
--   farm.camera_capture_requests  谁、什么时候点了“马上拍一次”，只增不改。只有属主的函数能写，运行账号没有表权限。
--   farm.camera_plan_fetches      盒子最近一次来取拍照清单的时间，一台一行。没有给任何账号授权。
--   改三个 121 的函数（原文只改注明的几处）：
--     farm._camera_round_create   轮次从“整点”放宽到“整分钟”；AI 轮次按 ai_minutes 判
--     farm.camera_intake_begin    两处同样从整点放宽到整分钟
--     farm.camera_intake_plan     清单多 capture_minutes；10 分钟内点过“马上拍一次”的多 capture_now；记来取的时间
--   新函数：
--     farm.camera_capture_now(uuid,uuid)      给 huahai_farm_runtime：建一轮并记下是谁点的，返回那一轮的时刻
--     farm.camera_box_times(uuid)             给 huahai_farm_runtime：盒子在不在线、程序支不支持到分钟
--     service_rpc.camera_plan_waiting(text)   给 huahai_config_dispatch：有没有刚改、盒子还没来取的拍照安排
--
-- 依赖 121、149、150。不动 farm.history_projection_contract 登记的对象。可重复执行。
-- 先执行本迁移，再上新后端、下发服务和网页；旧后端在新库上照常能用。
-- 回退：sql/baseline/next/rollback/160_camera_custom_times_down.sql（有非整点时间、或有“马上拍一次”记录时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m160_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_owner' AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '160 被拒绝：huahai_owner 必须是超级用户或带 BYPASSRLS' USING ERRCODE = '55000';
  END IF;
  IF to_regprocedure('farm._camera_round_create(uuid,uuid,timestamptz,boolean)') IS NULL
     OR to_regprocedure('farm.camera_ptz_box_state(uuid)') IS NULL THEN
    RAISE EXCEPTION '160 被拒绝：121、149 尚未执行' USING ERRCODE = '55000';
  END IF;
END $$;

-- ── 计划：到分钟 ──────────────────────────────────────────────────────────────────
ALTER TABLE farm.camera_schedules
  ADD COLUMN IF NOT EXISTS capture_minutes smallint[],
  ADD COLUMN IF NOT EXISTS ai_minutes smallint[];
ALTER TABLE farm.camera_schedules DROP CONSTRAINT IF EXISTS camera_schedules_capture_hours_check;
ALTER TABLE farm.camera_schedules ADD CONSTRAINT camera_schedules_capture_hours_check CHECK (
  cardinality(capture_hours) <= 24
  AND capture_hours <@ '{0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23}'::smallint[]);

CREATE OR REPLACE FUNCTION farm.camera_schedules_minutes() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO 'pg_catalog' AS $$
DECLARE
  from_hours boolean;
BEGIN
  IF TG_OP = 'INSERT' THEN
    from_hours := NEW.capture_minutes IS NULL;
  ELSE
    from_hours := NEW.capture_minutes IS NULL OR (
      NEW.capture_minutes IS NOT DISTINCT FROM OLD.capture_minutes AND NEW.ai_minutes IS NOT DISTINCT FROM OLD.ai_minutes
      AND (NEW.capture_hours IS DISTINCT FROM OLD.capture_hours OR NEW.ai_hours IS DISTINCT FROM OLD.ai_hours));
  END IF;
  IF from_hours THEN   -- 旧版后端只写整点：整点照它的，已有的非整点留着
    NEW.capture_minutes := ARRAY(SELECT h * 60 FROM unnest(NEW.capture_hours) h
                                 UNION ALL SELECT m FROM unnest(NEW.capture_minutes) m WHERE m % 60 <> 0);
    NEW.ai_minutes := ARRAY(SELECT h * 60 FROM unnest(NEW.ai_hours) h
                            UNION ALL SELECT m FROM unnest(NEW.ai_minutes) m WHERE m % 60 <> 0);
  END IF;
  NEW.ai_minutes := coalesce(NEW.ai_minutes, '{}');
  IF array_position(NEW.capture_minutes, NULL) IS NOT NULL OR array_position(NEW.ai_minutes, NULL) IS NOT NULL
     OR EXISTS (SELECT 1 FROM unnest(NEW.capture_minutes) m WHERE m NOT BETWEEN 0 AND 1439)
     OR cardinality(NEW.capture_minutes) NOT BETWEEN 1 AND 48
     OR NOT NEW.ai_minutes <@ NEW.capture_minutes THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_TIMES_INVALID' USING ERRCODE = '23514';
  END IF;
  NEW.capture_minutes := ARRAY(SELECT DISTINCT m FROM unnest(NEW.capture_minutes) m ORDER BY m);
  NEW.ai_minutes := ARRAY(SELECT DISTINCT m FROM unnest(NEW.ai_minutes) m ORDER BY m);
  IF EXISTS (SELECT 1 FROM (SELECT m, lead(m, 1, NEW.capture_minutes[1] + 1440) OVER (ORDER BY m) AS later
                            FROM unnest(NEW.capture_minutes) m) x WHERE x.later - x.m < 10) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_TIMES_INVALID' USING ERRCODE = '23514';
  END IF;
  NEW.capture_hours := ARRAY(SELECT m / 60 FROM unnest(NEW.capture_minutes) m WHERE m % 60 = 0 ORDER BY m);
  NEW.ai_hours := ARRAY(SELECT m / 60 FROM unnest(NEW.ai_minutes) m WHERE m % 60 = 0 ORDER BY m);
  RETURN NEW;
END $$;
ALTER FUNCTION farm.camera_schedules_minutes() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_schedules_minutes() FROM PUBLIC;
DROP TRIGGER IF EXISTS camera_schedules_minutes ON farm.camera_schedules;
CREATE TRIGGER camera_schedules_minutes BEFORE INSERT OR UPDATE ON farm.camera_schedules
  FOR EACH ROW EXECUTE FUNCTION farm.camera_schedules_minutes();
-- 只补还没有分钟的行；updated_at 不动，例行任务照旧认原来的改动时间
UPDATE farm.camera_schedules SET capture_minutes = NULL WHERE capture_minutes IS NULL;
ALTER TABLE farm.camera_schedules ALTER COLUMN capture_minutes SET NOT NULL, ALTER COLUMN ai_minutes SET NOT NULL;
GRANT UPDATE (capture_minutes, ai_minutes) ON farm.camera_schedules TO huahai_farm_runtime;

-- 轮次表原来限定整点，放宽到整分钟
ALTER TABLE farm.camera_rounds DROP CONSTRAINT IF EXISTS camera_rounds_hour_check;
ALTER TABLE farm.camera_rounds DROP CONSTRAINT IF EXISTS camera_rounds_minute_check;
ALTER TABLE farm.camera_rounds ADD CONSTRAINT camera_rounds_minute_check CHECK (
  date_trunc('minute', scheduled_at AT TIME ZONE 'Asia/Shanghai') = scheduled_at AT TIME ZONE 'Asia/Shanghai');

-- ── 马上拍一次、盒子来取的时间 ──────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.camera_capture_requests (
    request_id uuid NOT NULL DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    scheduled_at timestamptz NOT NULL,
    requested_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT camera_capture_requests_pkey PRIMARY KEY (request_id)
);
CREATE INDEX IF NOT EXISTS camera_capture_requests_gateway_idx
  ON farm.camera_capture_requests (gateway_id, created_at DESC);
CREATE TABLE IF NOT EXISTS farm.camera_plan_fetches (
    gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
    fetched_at timestamptz NOT NULL,
    CONSTRAINT camera_plan_fetches_pkey PRIMARY KEY (gateway_id)
);
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['camera_capture_requests', 'camera_plan_fetches'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('REVOKE ALL ON TABLE farm.%I FROM PUBLIC', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;
DROP TRIGGER IF EXISTS immutable_history ON farm.camera_capture_requests;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.camera_capture_requests
  FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

-- ── 121 的三个函数：只改注明的几处 ──────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm._camera_round_create(
    p_gateway uuid, p_organization uuid, p_scheduled_at timestamptz, p_allow_empty boolean) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  result uuid;
  expected jsonb;
  round_minute smallint;
BEGIN
  IF p_scheduled_at IS NULL OR NOT isfinite(p_scheduled_at)
     OR date_trunc('minute', p_scheduled_at AT TIME ZONE 'Asia/Shanghai') <> p_scheduled_at AT TIME ZONE 'Asia/Shanghai' THEN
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
  round_minute := extract(hour FROM p_scheduled_at AT TIME ZONE 'Asia/Shanghai') * 60
                  + extract(minute FROM p_scheduled_at AT TIME ZONE 'Asia/Shanghai');
  INSERT INTO farm.camera_rounds(organization_id, gateway_id, scheduled_at, ai_round, expected_views)
  VALUES (
    p_organization, p_gateway, p_scheduled_at,
    round_minute = ANY (coalesce((SELECT c.ai_minutes FROM farm.camera_schedules c
                                WHERE c.gateway_id = p_gateway AND c.organization_id = p_organization),
                               '{660,900}'::smallint[])),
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
        OR date_trunc('minute', item_round AT TIME ZONE 'Asia/Shanghai') <> item_round AT TIME ZONE 'Asia/Shanghai'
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
      OR date_trunc('minute', item_round AT TIME ZONE 'Asia/Shanghai') <> item_round AT TIME ZONE 'Asia/Shanghai'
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

CREATE OR REPLACE FUNCTION farm.camera_intake_plan(p_node text, p_nonce text) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  box record;
  cameras text;
  schedule text;
  shoot_now bigint;
  canonical text;
BEGIN
  SELECT * INTO box FROM farm._camera_intake_enter(p_node, p_nonce);
  -- 先记来取的时间再读计划。正好和保存撞在同一瞬间时可能少催一次，盒子 10 分钟内自己会再来取
  INSERT INTO farm.camera_plan_fetches(gateway_id, fetched_at) VALUES (box.gateway_id, clock_timestamp())
  ON CONFLICT (gateway_id) DO UPDATE SET fetched_at = EXCLUDED.fetched_at;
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

  SELECT format('{"ai_hours":[%s],"capture_hours":[%s],"capture_minutes":[%s],"night_end":"%s","night_start":"%s"}',
                array_to_string(s.ai_hours, ','), array_to_string(s.capture_hours, ','),
                array_to_string(s.capture_minutes, ','),
                to_char(s.night_end, 'HH24:MI'), to_char(s.night_start, 'HH24:MI'))
  INTO schedule
  FROM farm.camera_schedules s
  WHERE s.gateway_id = box.gateway_id AND s.organization_id = box.organization_id;
  -- 没设过就用 120 里的默认值
  schedule := coalesce(schedule,
    '{"ai_hours":[11,15],"capture_hours":[7,9,11,13,15,17],"capture_minutes":[420,540,660,780,900,1020],'
    '"night_end":"06:00","night_start":"19:00"}');
  -- 10 分钟内点过“马上拍一次”：带上那一轮的时刻（Unix 秒）。旧程序不看这一项
  SELECT extract(epoch FROM r.scheduled_at)::bigint INTO shoot_now FROM farm.camera_capture_requests r
  WHERE r.gateway_id = box.gateway_id AND r.organization_id = box.organization_id
    AND r.created_at > clock_timestamp() - interval '10 minutes'
  ORDER BY r.created_at DESC LIMIT 1;
  IF shoot_now IS NOT NULL THEN
    schedule := replace(schedule, '"night_end"', format('"capture_now":%s,"night_end"', shoot_now));
  END IF;

  canonical := format('{"cameras":[%s],"schedule":%s,"timezone":"Asia/Shanghai"}', coalesce(cameras, ''), schedule);
  RETURN canonical::jsonb
    || jsonb_build_object('plan_version', encode(sha256(convert_to(canonical, 'UTF8')), 'hex'));
END
$$;

-- ── 新函数 ────────────────────────────────────────────────────────────────────────
-- 权限和地块范围由后端先查；这里只认本公司的盒子。同一台盒子 3 分钟内只收一次。
CREATE OR REPLACE FUNCTION farm.camera_capture_now(p_gateway uuid, p_actor uuid) RETURNS timestamptz
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
DECLARE
  slot timestamptz := date_trunc('minute', clock_timestamp());
BEGIN
  IF farm.company() IS NULL OR NOT EXISTS (
    SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
    WHERE g.gateway_id = p_gateway AND s.organization_id = farm.company()
  ) THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_GATEWAY_INVALID' USING ERRCODE = '23514';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('camera-intake:' || p_gateway::text, 0));
  IF EXISTS (SELECT 1 FROM farm.camera_capture_requests r
             WHERE r.gateway_id = p_gateway AND r.created_at > clock_timestamp() - interval '3 minutes') THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_CAPTURE_TOO_SOON' USING ERRCODE = '23514';
  END IF;
  -- 这一分钟已经有一轮（比如刚到点、盒子已拍完）：放到下一分钟，另算一轮
  IF EXISTS (SELECT 1 FROM farm.camera_rounds r WHERE r.gateway_id = p_gateway AND r.scheduled_at = slot) THEN
    slot := slot + interval '1 minute';
  END IF;
  IF farm._camera_round_create(p_gateway, farm.company(), slot, false) IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:CAMERA_CAPTURE_NO_VIEW' USING ERRCODE = '23514';
  END IF;
  INSERT INTO farm.camera_capture_requests(organization_id, gateway_id, scheduled_at, requested_by)
  VALUES (farm.company(), p_gateway, slot, p_actor);
  RETURN slot;
END $$;
ALTER FUNCTION farm.camera_capture_now(uuid, uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.camera_capture_now(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.camera_capture_now(uuid, uuid) TO huahai_farm_runtime;

-- {"online":..,"supported":..}；支不支持看最近一条 hello，离线时也答得出来（改计划不要求盒子在线）
CREATE OR REPLACE FUNCTION farm.camera_box_times(p_gateway uuid) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
BEGIN
  IF farm.company() IS NULL OR NOT EXISTS (
      SELECT 1 FROM iot.gateways g JOIN iot.stations s ON s.station_id = g.station_id
      WHERE g.gateway_id = p_gateway AND s.organization_id = farm.company()) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object(
    'online', EXISTS (SELECT 1 FROM iot.sensor_control_state c WHERE c.gateway_id = p_gateway
                      AND c.last_hello_at > clock_timestamp() - interval '90 seconds'),
    'supported', coalesce((SELECT h.capabilities -> 'camera_times_v1' = 'true'::jsonb
                           FROM iot.sensor_control_hello_events h WHERE h.gateway_id = p_gateway
                           ORDER BY h.received_at DESC LIMIT 1), false));
END $$;
ALTER FUNCTION farm.camera_box_times(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.camera_box_times(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.camera_box_times(uuid) TO huahai_farm_runtime;

-- 只答有没有；超过 10 分钟的不再催（盒子平时每 10 分钟自己会来取）
CREATE OR REPLACE FUNCTION service_rpc.camera_plan_waiting(p_node text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT EXISTS (
    SELECT 1 FROM iot.gateways g
    JOIN iot.stations t ON t.station_id = g.station_id
    LEFT JOIN farm.camera_plan_fetches f ON f.gateway_id = g.gateway_id
    CROSS JOIN LATERAL (
      SELECT s.updated_at AS at FROM farm.camera_schedules s
      WHERE s.gateway_id = g.gateway_id AND s.organization_id = t.organization_id
      UNION ALL
      SELECT r.created_at FROM farm.camera_capture_requests r
      WHERE r.gateway_id = g.gateway_id AND r.organization_id = t.organization_id) changed
    WHERE g.node_id = p_node AND changed.at > clock_timestamp() - interval '10 minutes'
      AND changed.at > coalesce(f.fetched_at, '-infinity'))
$$;
ALTER FUNCTION service_rpc.camera_plan_waiting(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION service_rpc.camera_plan_waiting(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION service_rpc.camera_plan_waiting(text) TO huahai_config_dispatch;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM _m160_contract c WHERE c.ok_before IS DISTINCT FROM farm._history_contract_ok()
             OR c.hash_before IS DISTINCT FROM farm._history_contract_hash()) THEN
    RAISE EXCEPTION '160 改动了历史投影契约' USING ERRCODE = '55000';
  END IF;
END $$;
COMMIT;
