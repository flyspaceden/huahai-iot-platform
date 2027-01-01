-- 160 的回退：拍照时间回到只有整点。先把后端、网页、下发服务退回旧版，再执行。可重复执行。
-- 两种情况拒绝：还有计划填了非整点时间（先在后台改回整点）；有“马上拍一次”的记录（先导出留底再清空）。
-- 已经拍下的非整点轮次和照片都留着，照常能看。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
DECLARE found boolean;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_attribute WHERE attrelid = 'farm.camera_schedules'::regclass
             AND attname = 'capture_minutes' AND NOT attisdropped) THEN
    EXECUTE 'SELECT EXISTS (SELECT 1 FROM farm.camera_schedules s, unnest(s.capture_minutes) m WHERE m % 60 <> 0)' INTO found;
    IF found THEN RAISE EXCEPTION 'CAMERA_SCHEDULE_HAS_MINUTES：先把拍照时间改回整点' USING ERRCODE = '55000'; END IF;
  END IF;
  IF to_regclass('farm.camera_capture_requests') IS NOT NULL THEN
    EXECUTE 'SELECT EXISTS (SELECT 1 FROM farm.camera_capture_requests)' INTO found;
    IF found THEN RAISE EXCEPTION 'CAMERA_CAPTURE_REQUESTS_EXIST：先导出“马上拍一次”的记录再清空' USING ERRCODE = '55000'; END IF;
  END IF;
END $$;
DROP FUNCTION IF EXISTS service_rpc.camera_plan_waiting(text);
DROP FUNCTION IF EXISTS farm.camera_capture_now(uuid, uuid);
DROP FUNCTION IF EXISTS farm.camera_box_times(uuid);

-- 121 原文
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

-- 已有的非整点轮次留着，所以只管以后新建的
ALTER TABLE farm.camera_rounds DROP CONSTRAINT IF EXISTS camera_rounds_minute_check;
ALTER TABLE farm.camera_rounds DROP CONSTRAINT IF EXISTS camera_rounds_hour_check;
ALTER TABLE farm.camera_rounds ADD CONSTRAINT camera_rounds_hour_check CHECK (
  date_trunc('hour', scheduled_at AT TIME ZONE 'Asia/Shanghai') = scheduled_at AT TIME ZONE 'Asia/Shanghai') NOT VALID;
DROP TABLE IF EXISTS farm.camera_plan_fetches;
DROP TABLE IF EXISTS farm.camera_capture_requests;
DROP TRIGGER IF EXISTS camera_schedules_minutes ON farm.camera_schedules;
DROP FUNCTION IF EXISTS farm.camera_schedules_minutes();
ALTER TABLE farm.camera_schedules DROP COLUMN IF EXISTS capture_minutes, DROP COLUMN IF EXISTS ai_minutes;
ALTER TABLE farm.camera_schedules DROP CONSTRAINT IF EXISTS camera_schedules_capture_hours_check;
ALTER TABLE farm.camera_schedules ADD CONSTRAINT camera_schedules_capture_hours_check CHECK (
  cardinality(capture_hours) BETWEEN 1 AND 24
  AND capture_hours <@ '{0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23}'::smallint[]);
COMMIT;
