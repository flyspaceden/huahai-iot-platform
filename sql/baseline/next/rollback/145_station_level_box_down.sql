-- 回退 145：6 个函数换回原文，删新函数、触发器、策略、索引，单元类型收回到四种。
-- 先回代码，再执行本文件。只退代码、不执行本文件也可以：旧代码看不到装在基地上的盒子，读数和气象照常。
-- 拒绝执行的情形：执行角色看不全数据；库里有过装在基地上的盒子（归属、测点、分组历史都指着那个单元，删不掉），
--   那之后只能往前修。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '145 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（单元表强制行级安全，看不全会误判）'; END IF;
END $$;
LOCK TABLE farm.production_units IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE units bigint;
BEGIN
  SELECT count(*) INTO units FROM farm.production_units WHERE unit_type = 'STATION';
  IF units > 0 THEN RAISE EXCEPTION '145 回退被拒绝：已有 % 个基地放过基地级盒子', units; END IF;
END $$;

CREATE TEMP TABLE _m145_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['farm.pond_admin_unit(uuid,uuid)',
$old$WHERE u.unit_id=selected_unit AND u.unit_type IN ('POND','FIELD','STATION') AND s.status$old$,
$new$WHERE u.unit_id=selected_unit AND u.unit_type IN ('POND','FIELD') AND s.status$new$],
  ['farm.pond_admin_unit(uuid,uuid)',
$old$AND (s.station_id=item.station_id OR item.unit_type<>'STATION' AND (s.unit_id=item.unit_id OR s.group_id=item.group_id))$old$,
$new$AND (s.unit_id=item.unit_id OR s.station_id=item.station_id OR s.group_id=item.group_id)$new$],
  ['farm.pond_gateway_relations(uuid,timestamptz)',
$old$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD','STATION');$old$,
$new$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD');$new$],
  ['farm.pond_point_options(uuid,timestamptz)',
$old$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD','STATION');$old$,
$new$WHERE unit_id=selected_unit AND unit_type IN ('POND','FIELD');$new$],
  ['farm.insurer_grant_unit_rows(uuid)',
$old$ON u.organization_id = g.organization_id AND u.status = 'ACTIVE' AND u.unit_type <> 'STATION'
$old$,
$new$ON u.organization_id = g.organization_id AND u.status = 'ACTIVE'
$new$],
  ['farm.insurer_can_read_unit(uuid)',
$old$WHERE u.unit_id = target AND u.status = 'ACTIVE' AND u.unit_type <> 'STATION'
$old$,
$new$WHERE u.unit_id = target AND u.status = 'ACTIVE'
$new$],
  ['admin_rpc.insurer_grant_options(uuid)',
$old$AND u.organization_id = org.organization_id AND u.status = 'ACTIVE' AND u.unit_type <> 'STATION'),$old$,
$new$AND u.organization_id = org.organization_id AND u.status = 'ACTIVE'),$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '145 回退被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '145 回退被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', target, old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

DROP TRIGGER IF EXISTS base_box_weather_only ON iot.sensor_configuration_versions;
DROP FUNCTION IF EXISTS farm.base_box_weather_only();
DROP FUNCTION IF EXISTS farm.base_box_refuses(uuid, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.gateway_onboarding_create_for_station(uuid, text, text, text, text, uuid);
DROP FUNCTION IF EXISTS admin_rpc.gateway_onboarding_place_station(uuid);
DROP FUNCTION IF EXISTS admin_rpc.gateway_station_unit(uuid, text);
DROP FUNCTION IF EXISTS farm.ensure_station_unit(uuid);
DROP POLICY IF EXISTS station_unit_hidden ON farm.production_units;
DROP INDEX IF EXISTS farm.production_units_one_per_station;
ALTER TABLE farm.production_units DROP CONSTRAINT IF EXISTS production_units_unit_type_check;
ALTER TABLE farm.production_units ADD CONSTRAINT production_units_unit_type_check
  CHECK (unit_type IN ('POND','COOP','FIELD','OTHER'));

DO $post$ BEGIN
  IF (SELECT ok_before FROM _m145_contract) IS DISTINCT FROM farm._history_contract_ok() THEN
    RAISE EXCEPTION '145 回退被拒绝：历史合同在迁移前后不一致'; END IF;
END $post$;
COMMIT;
