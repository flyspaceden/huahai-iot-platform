-- 145：气象站单独一台盒子，直接装在基地上。
--   farm.production_units 多一种 unit_type='STATION'（基地自身，每个基地最多一个，要用时才建），只用来放盒子。
--   它不是塘也不是地块：农事角色默认看不到（限制性策略 station_unit_hidden）。只有设备和基地页打开本事务的开关
--   farm.base_units=on 才读得到；开关开着也不能建、不能改。保险公司的授权和读取一律排除它。
--   新函数：
--     farm.ensure_station_unit(基地)：取这个基地的 STATION 单元，没有就建。属主 huahai_owner；
--       只授 huahai_farm_runtime（把盒子挪到基地，范围由程序先查）和 huahai_admin_data_rpc_owner。
--     admin_rpc.gateway_station_unit(基地, 动作)：后台用，查权限并确认管整个基地，再取或建。不授登录角色。
--     admin_rpc.gateway_onboarding_place_station(基地)：后台加盒子选了“基地气象站”时取它的编号。
--     admin_rpc.gateway_onboarding_create_for_station(...)：在基地上登记一台新盒子。
--     farm.base_box_refuses(单元, 探头清单)：基地上的盒子只接气象站，清单里有别的就是真。口径同 140：只看平台型号
--       名单（139）的“用在哪”，认不出的不算气象。登记那边（程序）和下面的触发器都用它。
--     farm.base_box_weather_only()：存设置时，基地上的盒子多出来的探头不是气象就拒绝。改、删已有的不管。
--   改 6 个函数（就地替换）：pond_admin_unit、pond_gateway_relations、pond_point_options 放行它
--     （只认全公司和整个基地的范围，分组和单塘不算）；insurer_grant_unit_rows、insurer_can_read_unit、
--     insurer_grant_options 排除它。
--   不碰 _history_contract_ok() 登记的函数。先执行本文件、后换代码：旧代码看不到这种单元，其余不变。
-- 依赖 137、138、143。可重复执行。回退：sql/baseline/next/rollback/145_station_level_box_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE TEMP TABLE _m145_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

-- 1. 单元类型、每个基地最多一个、默认隐藏
ALTER TABLE farm.production_units DROP CONSTRAINT IF EXISTS production_units_unit_type_check;
ALTER TABLE farm.production_units ADD CONSTRAINT production_units_unit_type_check
  CHECK (unit_type IN ('POND','COOP','FIELD','OTHER','STATION'));
CREATE UNIQUE INDEX IF NOT EXISTS production_units_one_per_station ON farm.production_units(station_id)
  WHERE unit_type = 'STATION';
DROP POLICY IF EXISTS station_unit_hidden ON farm.production_units;
CREATE POLICY station_unit_hidden ON farm.production_units AS RESTRICTIVE TO huahai_farm_runtime
  USING (unit_type <> 'STATION' OR current_setting('farm.base_units', true) = 'on')
  WITH CHECK (unit_type <> 'STATION');

-- 2. 取或建
CREATE OR REPLACE FUNCTION farm.ensure_station_unit(target uuid) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE org uuid; team uuid; unit uuid;
BEGIN
  SELECT s.organization_id INTO org FROM iot.stations s WHERE s.station_id = target AND s.status = 'ACTIVE';
  IF org IS NULL OR farm.company() IS NOT NULL AND farm.company() <> org THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  -- 和程序自动建“默认分组”同一把锁
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-default-group:' || target::text, 0));
  SELECT u.unit_id INTO unit FROM farm.production_units u WHERE u.station_id = target AND u.unit_type = 'STATION';
  IF unit IS NOT NULL THEN RETURN unit; END IF;
  SELECT g.group_id INTO team FROM farm.management_groups g
    WHERE g.organization_id = org AND g.station_id = target AND g.status = 'ACTIVE'
    ORDER BY g.created_at, g.group_id LIMIT 1;
  IF team IS NULL THEN
    INSERT INTO farm.management_groups(organization_id, station_id, name, created_by)
      VALUES (org, target, '默认分组', farm.actor()) RETURNING group_id INTO team;
  END IF;
  -- 同时建：等锁的那个事务快照旧，看不到别人刚建的，这里会报可重试的冲突，重来一次就读到了
  INSERT INTO farm.production_units(organization_id, station_id, group_id, unit_type, name, created_by)
    VALUES (org, target, team, 'STATION', '基地气象站', farm.actor())
    ON CONFLICT (station_id) WHERE unit_type = 'STATION' DO NOTHING RETURNING unit_id INTO unit;
  IF unit IS NULL THEN
    SELECT u.unit_id INTO unit FROM farm.production_units u WHERE u.station_id = target AND u.unit_type = 'STATION';
  END IF;
  RETURN unit;
END $$;
ALTER FUNCTION farm.ensure_station_unit(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.ensure_station_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.ensure_station_unit(uuid) TO huahai_farm_runtime, huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.gateway_station_unit(station uuid, action_value text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE item jsonb;
BEGIN
  PERFORM iam.require_capability(action_value);
  IF station IS NULL OR iam.capability_allows_whole_station(station) IS NOT TRUE THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  -- 其余的检查都在 require_pond；没通过就整个撤销，建出来的单元也不会留下
  item := admin_rpc.require_pond(farm.ensure_station_unit(station), action_value);
  IF item->>'status' <> 'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN item;
END $$;
ALTER FUNCTION admin_rpc.gateway_station_unit(uuid, text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_station_unit(uuid, text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION admin_rpc.gateway_onboarding_place_station(station uuid) RETURNS jsonb
    LANGUAGE sql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT jsonb_build_object('unit_id', admin_rpc.gateway_station_unit(station, 'gateway.create')->'unit_id',
    'station_id', station)
$$;
ALTER FUNCTION admin_rpc.gateway_onboarding_place_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_onboarding_place_station(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_onboarding_place_station(uuid) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.gateway_onboarding_create_for_station(station uuid, name_value text,
    position_value text, serial_value text, key_hash_value text, trace uuid) RETURNS jsonb
    LANGUAGE sql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT admin_rpc.gateway_onboarding_create_for_pond(station,
    (admin_rpc.gateway_station_unit(station, 'gateway.create')->>'unit_id')::uuid,
    name_value, position_value, serial_value, key_hash_value, trace)
$$;
ALTER FUNCTION admin_rpc.gateway_onboarding_create_for_station(uuid, text, text, text, text, uuid)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_onboarding_create_for_station(uuid, text, text, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_onboarding_create_for_station(uuid, text, text, text, text, uuid)
  TO huahai_admin_login;

-- 3. 基地上的盒子只接气象站
CREATE OR REPLACE FUNCTION farm.base_box_refuses(target uuid, devices jsonb) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS (SELECT 1 FROM farm.production_units u WHERE u.unit_id = target AND u.unit_type = 'STATION')
    AND EXISTS (SELECT 1 FROM jsonb_array_elements(devices) d WHERE NOT EXISTS (
      SELECT 1 FROM iot.sensor_template_platform p WHERE p.use_kind = 'WEATHER'
        AND p.template_id = d.value #>> '{template,template_id}' AND p.version::text = d.value #>> '{template,version}'
        AND p.canonical_template = d.value -> 'template'))
$$;
ALTER FUNCTION farm.base_box_refuses(uuid, jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.base_box_refuses(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.base_box_refuses(uuid, jsonb) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.base_box_weather_only() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE previous jsonb; added jsonb;
BEGIN
  -- 没有基地气象站的公司到此为止，和以前一样
  IF NOT EXISTS (SELECT 1 FROM farm.production_units u JOIN iot.stations s ON s.organization_id = u.organization_id
      WHERE s.station_id = NEW.station_id AND u.unit_type = 'STATION') THEN RETURN NEW; END IF;
  SELECT v.canonical_payload::jsonb -> 'devices' INTO previous FROM iot.sensor_configuration_versions v
    WHERE v.gateway_id = NEW.gateway_id AND v.revision < NEW.revision ORDER BY v.revision DESC LIMIT 1;
  SELECT jsonb_agg(d.value) INTO added FROM jsonb_array_elements(NEW.canonical_payload::jsonb -> 'devices') d
    WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(previous, '[]')) o
      WHERE o.value ->> 'asset_id' = d.value ->> 'asset_id' AND o.value -> 'template' = d.value -> 'template');
  IF added IS NOT NULL AND farm.base_box_refuses(
      (farm.collection_pond_assignment(NEW.gateway_id, clock_timestamp()) ->> 'unit_id')::uuid, added) THEN
    RAISE EXCEPTION 'HUAI_REASON:BASE_BOX_WEATHER_ONLY'; END IF;
  RETURN NEW;
END $$;
ALTER FUNCTION farm.base_box_weather_only() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.base_box_weather_only() FROM PUBLIC;
CREATE OR REPLACE TRIGGER base_box_weather_only BEFORE INSERT ON iot.sensor_configuration_versions
  FOR EACH ROW EXECUTE FUNCTION farm.base_box_weather_only();

-- 4. 就地替换
DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['farm.pond_admin_unit(uuid,uuid)',
$old$WHERE u.unit_id=selected_unit AND u.unit_type IN ('POND','FIELD') AND s.status$old$,
$new$WHERE u.unit_id=selected_unit AND u.unit_type IN ('POND','FIELD','STATION') AND s.status$new$],
  ['farm.pond_admin_unit(uuid,uuid)',
$old$AND (s.unit_id=item.unit_id OR s.station_id=item.station_id OR s.group_id=item.group_id)$old$,
$new$AND (s.station_id=item.station_id OR item.unit_type<>'STATION' AND (s.unit_id=item.unit_id OR s.group_id=item.group_id))$new$],
  ['farm.pond_gateway_relations(uuid,timestamptz)',
$old$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD');$old$,
$new$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD','STATION');$new$],
  ['farm.pond_point_options(uuid,timestamptz)',
$old$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD');$old$,
$new$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD','STATION');$new$],
  ['farm.insurer_grant_unit_rows(uuid)',
$old$ON u.organization_id = g.organization_id AND u.status = 'ACTIVE'
$old$,
$new$ON u.organization_id = g.organization_id AND u.status = 'ACTIVE' AND u.unit_type <> 'STATION'
$new$],
  ['farm.insurer_can_read_unit(uuid)',
$old$WHERE u.unit_id = target AND u.status = 'ACTIVE'
$old$,
$new$WHERE u.unit_id = target AND u.status = 'ACTIVE' AND u.unit_type <> 'STATION'
$new$],
  ['admin_rpc.insurer_grant_options(uuid)',
$old$AND u.organization_id = org.organization_id AND u.status = 'ACTIVE'),$old$,
$new$AND u.organization_id = org.organization_id AND u.status = 'ACTIVE' AND u.unit_type <> 'STATION'),$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '145 被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '145 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', target, old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

DO $post$ BEGIN
  IF (SELECT ok_before FROM _m145_contract) IS DISTINCT FROM farm._history_contract_ok() THEN
    RAISE EXCEPTION '145 被拒绝：历史合同在迁移前后不一致'; END IF;
END $post$;
COMMIT;
