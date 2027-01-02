-- 161 的回退：去掉“日出”“日落”两个自动时刻。先把后端、网页退回旧版，再执行。可重复执行。
-- 有盒子只开了日出日落、没有手动时间时拒绝：先在后台给它选上手动时间。已经拍下的轮次和照片都留着。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.camera_schedules WHERE cardinality(capture_minutes) = 0) THEN
    RAISE EXCEPTION 'CAMERA_SCHEDULE_ONLY_SUN：先给只开了日出日落的盒子选上手动时间' USING ERRCODE = '55000';
  END IF;
END $$;

-- 160 原文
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

DROP FUNCTION IF EXISTS farm.camera_day_minutes(uuid, date);
DROP FUNCTION IF EXISTS farm.camera_sun_times(uuid, date);
DROP FUNCTION IF EXISTS farm._camera_day_minutes(uuid, uuid, date);
DROP FUNCTION IF EXISTS farm._camera_sun(double precision, double precision, date);
ALTER TABLE farm.camera_schedules DROP COLUMN IF EXISTS at_sunrise, DROP COLUMN IF EXISTS at_sunset;
COMMIT;
