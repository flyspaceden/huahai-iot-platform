-- 回退 131：6 个函数换回原文，删触发器和 iot.gateway_bus_ids。
-- 顺序：先回代码（后台），再回本文件，最后才回 130。
-- 有任何一版配置带两路以上 485 就拒绝，什么都不改；那之后只能往前修。只有一路的配置不管叫什么名字都不挡。
-- 可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '131 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（配置表强制行级安全，看不全会误判）'; END IF;
END $$;
LOCK TABLE iot.sensor_configuration_versions IN SHARE ROW EXCLUSIVE MODE;
DO $$
DECLARE multi bigint;
BEGIN
  SELECT count(*) INTO multi FROM iot.sensor_configuration_versions
    WHERE jsonb_array_length(canonical_payload::jsonb->'buses') > 1;
  IF multi > 0 THEN RAISE EXCEPTION '131 回退被拒绝：已有 % 版配置带两路以上 485', multi; END IF;
END $$;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.sensor_configuration_get_pre_collection_066(uuid)',
$old$'payload_hash',v.payload_hash,'bus_ids',iot.gateway_bus_ids(g.gateway_id),'binding_current',$old$,
$new$'payload_hash',v.payload_hash,'binding_current',$new$],
  ['admin_rpc.sensor_configuration_get_pond_core_097(uuid)',
$old$'payload_hash',v.payload_hash,'bus_ids',iot.gateway_bus_ids(g.gateway_id),'binding_current',$old$,
$new$'payload_hash',v.payload_hash,'binding_current',$new$],
  ['admin_rpc.sensor_initial_get_core(uuid)',
$old$'payload_hash',v.payload_hash,'bus_ids',iot.gateway_bus_ids(g.gateway_id),'binding_current',$old$,
$new$'payload_hash',v.payload_hash,'binding_current',$new$],
  ['admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
$old$CASE WHEN initial_allowed THEN (SELECT jsonb_agg(jsonb_build_object('bus_id',i.value,'baudrate',9600,'data_bits',8,'parity','N','stop_bits',1)
   ORDER BY i.ordinality) FROM jsonb_array_elements(iot.gateway_bus_ids(target)) WITH ORDINALITY i)
$old$,
$new$CASE WHEN initial_allowed THEN '[{"bus_id":"rs485-1","baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}]'::jsonb
$new$],
  ['admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)',
$old$initial_bus jsonb;
$old$,
$new$initial_bus jsonb:='[{"bus_id":"rs485-1","baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}]';
$new$],
  ['admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)',
$old$ prior:=(snapshot->>'payload')::jsonb;
 initial_bus:=(SELECT jsonb_agg(jsonb_build_object('bus_id',i.value,'baudrate',9600,'data_bits',8,'parity','N','stop_bits',1)
  ORDER BY i.ordinality) FROM jsonb_array_elements(iot.gateway_bus_ids(j.gateway_id)) WITH ORDINALITY i);
 IF jsonb_typeof(body)<>'object'$old$,
$new$ prior:=(snapshot->>'payload')::jsonb;
 IF jsonb_typeof(body)<>'object'$new$],
  ['operator_rpc.sensor_app_release_register(text,text,text,text)',
$old$OR total_size<1 OR total_size>coalesce((SELECT h.max_package_bytes FROM iot.gateway_hardware_models h
        WHERE h.hardware=body->>'target_hardware'),131072) THEN$old$,
$new$OR total_size<1 OR total_size>131072 THEN$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '131 回退被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '131 回退被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

DROP TRIGGER IF EXISTS sensor_configuration_bus_list_guard ON iot.sensor_configuration_versions;
DROP FUNCTION IF EXISTS iot.sensor_configuration_bus_list_guard();
DROP FUNCTION IF EXISTS iot.gateway_bus_ids(uuid);
COMMIT;
