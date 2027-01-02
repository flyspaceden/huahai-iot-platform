-- 161：拍照计划加“日出”“日落”两个自动时刻（2027-01-02）。手动选的时间不变，两者一起拍。
--
-- farm.camera_schedules 加 at_sunrise、at_sunset（默认关）。到点的时刻每天按基地经纬度算，四舍五入到 5 分钟；
-- 离手动时间不到 10 分钟时不另拍（盒子要求两次至少隔 10 分钟）。只开日出日落、一个手动时间都没有，也可以。
--
-- 新函数：
--   farm._camera_sun(纬度, 经度, 日期)          那天日出、日落是北京时间第几分钟（只算数，误差约 2 分钟）
--   farm._camera_day_minutes(盒子, 公司, 日期)  那天一共拍哪些时刻；没有计划行时返回空
--   farm.camera_sun_times(盒子, 日期)           给 huahai_farm_runtime：页面显示
--   farm.camera_day_minutes(盒子, 日期)         给 huahai_farm_runtime：盒子那天实际会拍哪些，例行任务建轮次用
-- 160 的两个函数只改注明的一处：计划触发器（允许没有手动时间）、camera_intake_plan（清单用当天全部时刻）。
--
-- 依赖 160。不动 farm.history_projection_contract 登记的对象。可重复执行。
-- 先执行本迁移，再上新后端和网页；旧后端在新库上照常能用。盒子程序要 2.5.2-ed2 起。
-- 回退：sql/baseline/next/rollback/161_camera_sun_times_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m161_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $$
BEGIN
  IF to_regprocedure('farm.camera_box_times(uuid)') IS NULL THEN
    RAISE EXCEPTION '161 被拒绝：160 尚未执行' USING ERRCODE = '55000';
  END IF;
END $$;

ALTER TABLE farm.camera_schedules
  ADD COLUMN IF NOT EXISTS at_sunrise boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS at_sunset boolean NOT NULL DEFAULT false;
GRANT UPDATE (at_sunrise, at_sunset) ON farm.camera_schedules TO huahai_farm_runtime;

-- NOAA 的近似公式；太阳上缘过地平线（天顶角 90.833°）。没有经纬度、极昼极夜时返回空
CREATE OR REPLACE FUNCTION farm._camera_sun(
    p_latitude double precision, p_longitude double precision, p_day date,
    OUT sunrise smallint, OUT sunset smallint)
    LANGUAGE plpgsql IMMUTABLE SET search_path TO 'pg_catalog' AS $$
DECLARE
  g double precision := 2 * pi() / 365 * (extract(doy FROM p_day) - 1);
  equation double precision;  -- 均时差，分钟
  tilt double precision;      -- 太阳赤纬，弧度
  x double precision;
  noon double precision;
BEGIN
  IF p_latitude IS NULL OR p_longitude IS NULL OR p_day IS NULL THEN RETURN; END IF;
  equation := 229.18 * (0.000075 + 0.001868 * cos(g) - 0.032077 * sin(g) - 0.014615 * cos(2 * g) - 0.040849 * sin(2 * g));
  tilt := 0.006918 - 0.399912 * cos(g) + 0.070257 * sin(g) - 0.006758 * cos(2 * g) + 0.000907 * sin(2 * g)
          - 0.002697 * cos(3 * g) + 0.00148 * sin(3 * g);
  x := cos(radians(90.833)) / (cos(radians(p_latitude)) * cos(tilt)) - tan(radians(p_latitude)) * tan(tilt);
  IF x NOT BETWEEN -1 AND 1 THEN RETURN; END IF;
  noon := 720 - 4 * p_longitude - equation + 480;  -- 正午，北京时间
  sunrise := ((round((noon - 4 * degrees(acos(x))) / 5) * 5)::int + 1440) % 1440;
  sunset := ((round((noon + 4 * degrees(acos(x))) / 5) * 5)::int + 1440) % 1440;
END $$;
ALTER FUNCTION farm._camera_sun(double precision, double precision, date) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm._camera_sun(double precision, double precision, date) FROM PUBLIC;

CREATE OR REPLACE FUNCTION farm._camera_day_minutes(p_gateway uuid, p_organization uuid, p_day date) RETURNS smallint[]
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT ARRAY(
    SELECT m FROM unnest(c.capture_minutes) m
    UNION
    SELECT sun.m FROM (VALUES (c.at_sunrise, s.sunrise), (c.at_sunset, s.sunset)) sun(wanted, m)
    WHERE sun.wanted AND sun.m IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM unnest(c.capture_minutes) own WHERE abs(own - sun.m) < 10 OR abs(own - sun.m) > 1430)
    ORDER BY 1)
  FROM farm.camera_schedules c
  JOIN iot.gateways g ON g.gateway_id = c.gateway_id
  JOIN iot.stations t ON t.station_id = g.station_id
  CROSS JOIN LATERAL farm._camera_sun(t.latitude::double precision, t.longitude::double precision, p_day) s
  WHERE c.gateway_id = p_gateway AND c.organization_id = p_organization
$$;
ALTER FUNCTION farm._camera_day_minutes(uuid, uuid, date) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm._camera_day_minutes(uuid, uuid, date) FROM PUBLIC;

-- 只认本公司的盒子，别家的返回空
CREATE OR REPLACE FUNCTION farm.camera_sun_times(
    p_gateway uuid, p_day date, OUT sunrise smallint, OUT sunset smallint)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT s.sunrise, s.sunset FROM iot.gateways g
  JOIN iot.stations t ON t.station_id = g.station_id
  CROSS JOIN LATERAL farm._camera_sun(t.latitude::double precision, t.longitude::double precision, p_day) s
  WHERE g.gateway_id = p_gateway AND t.organization_id = farm.company()
$$;
-- 盒子隔夜断网时照上次取到的清单拍，所以日期最晚算到它最近一次来取的那天
CREATE OR REPLACE FUNCTION farm.camera_day_minutes(p_gateway uuid, p_day date) RETURNS smallint[]
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog', 'pg_temp' AS $$
  SELECT farm._camera_day_minutes(p_gateway, farm.company(), least(p_day, (
    SELECT (f.fetched_at AT TIME ZONE 'Asia/Shanghai')::date FROM farm.camera_plan_fetches f WHERE f.gateway_id = p_gateway)))
$$;
DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['farm.camera_sun_times(uuid, date)', 'farm.camera_day_minutes(uuid, date)'] LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO huahai_farm_runtime', f);
  END LOOP;
END $$;

-- ── 160 的两个函数：只改注明的一处 ──────────────────────────────────────────────────
-- 改：开了日出或日落时，可以没有手动时间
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
     OR cardinality(NEW.capture_minutes) NOT BETWEEN 1 - (NEW.at_sunrise OR NEW.at_sunset)::int AND 48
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

-- 改：capture_minutes 用当天全部时刻（手动的加日出日落）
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
                array_to_string(farm._camera_day_minutes(s.gateway_id, s.organization_id,
                  (clock_timestamp() AT TIME ZONE 'Asia/Shanghai')::date), ','),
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

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM _m161_contract c WHERE c.ok_before IS DISTINCT FROM farm._history_contract_ok()
             OR c.hash_before IS DISTINCT FROM farm._history_contract_hash()) THEN
    RAISE EXCEPTION '161 改变了历史契约' USING ERRCODE = '55000';
  END IF;
END $$;
COMMIT;
