-- 131：一台盒子多路 485。总线清单按盒子型号来，旧盒子沿用自己原来的总线名。
--   （计划 docs/plans/ED2_GATEWAY_DUAL_RS485_PLAN_20261214.md Task 4）
--   iot.gateway_bus_ids(uuid)   一台盒子该有哪几路，唯一依据：按能力行的型号查 iot.gateway_hardware_models，
--     没有能力行或型号不在名单里（ED1-V1）按 ["rs485-1"]；最新一版配置的路数相同，就沿用那一版的名字和顺序。
--   sensor_configuration_bus_list_guard   新配置的总线名必须和上面一致、不能重名，否则 CONFIG_BUS_LIST_INVALID。
--     触发器函数是 SECURITY DEFINER：不管谁插入都能调 gateway_bus_ids，不用多授权。
--   改 6 个已有函数：三个配置快照加 bus_ids；首次接入的初始总线、程序包登记的大小上限改按型号。
--     取当前库的函数体，核对标记恰好出现 1 次后替换；对不上就中止，什么都不改。属主、search_path、授权不变。
-- 先执行 130，再执行本迁移，最后上新代码（新代码要读快照里的 bus_ids）。不改已有数据。可重复执行。
-- 回退：sql/baseline/next/rollback/131_gateway_multi_bus_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 下面两张表都强制行级安全，属主看不全就会把旧盒子的总线名认错
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'huahai_owner' AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '131 被拒绝：huahai_owner 必须是超级用户或带 BYPASSRLS'; END IF;
END $$;

-- ── 1. 一台盒子该有哪几路 485 ──────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION iot.gateway_bus_ids(target uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT CASE WHEN jsonb_array_length(latest.names) = jsonb_array_length(model.names)
    THEN latest.names ELSE model.names END
  FROM (SELECT coalesce((SELECT h.bus_ids FROM iot.sensor_app_gateway_capabilities c
      JOIN iot.gateway_hardware_models h ON h.hardware = c.hardware
      WHERE c.gateway_id = target), '["rs485-1"]'::jsonb) AS names) model
  LEFT JOIN (SELECT (SELECT jsonb_agg(b.value->'bus_id' ORDER BY b.ordinality)
        FROM jsonb_array_elements(v.canonical_payload::jsonb->'buses') WITH ORDINALITY b) AS names
      FROM iot.sensor_configuration_versions v
      WHERE v.gateway_id = target ORDER BY v.revision DESC LIMIT 1) latest ON true
$$;
ALTER FUNCTION iot.gateway_bus_ids(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.gateway_bus_ids(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.gateway_bus_ids(uuid) TO huahai_admin_data_rpc_owner;

-- ── 2. 存配置时核对总线名 ──────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION iot.sensor_configuration_bus_list_guard() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE buses jsonb := NEW.canonical_payload::jsonb->'buses';
BEGIN
  -- 排好序逐个比：少一路、多一路、改名、重名都对不上
  IF jsonb_typeof(buses) IS DISTINCT FROM 'array'
    OR ARRAY(SELECT b->>'bus_id' FROM jsonb_array_elements(buses) b ORDER BY 1) IS DISTINCT FROM
       ARRAY(SELECT n FROM jsonb_array_elements_text(iot.gateway_bus_ids(NEW.gateway_id)) n ORDER BY 1) THEN
    RAISE EXCEPTION 'HUAI_REASON:CONFIG_BUS_LIST_INVALID'; END IF;
  RETURN NEW;
END $$;
ALTER FUNCTION iot.sensor_configuration_bus_list_guard() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.sensor_configuration_bus_list_guard() FROM PUBLIC;
CREATE OR REPLACE TRIGGER sensor_configuration_bus_list_guard BEFORE INSERT ON iot.sensor_configuration_versions
  FOR EACH ROW EXECUTE FUNCTION iot.sensor_configuration_bus_list_guard();

-- ── 3. 三个配置快照、首次接入、程序包登记 ──────────────────────────────────────────
DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.sensor_configuration_get_pre_collection_066(uuid)',
$old$'payload_hash',v.payload_hash,'binding_current',$old$,
$new$'payload_hash',v.payload_hash,'bus_ids',iot.gateway_bus_ids(g.gateway_id),'binding_current',$new$],
  ['admin_rpc.sensor_configuration_get_pond_core_097(uuid)',
$old$'payload_hash',v.payload_hash,'binding_current',$old$,
$new$'payload_hash',v.payload_hash,'bus_ids',iot.gateway_bus_ids(g.gateway_id),'binding_current',$new$],
  ['admin_rpc.sensor_initial_get_core(uuid)',
$old$'payload_hash',v.payload_hash,'binding_current',$old$,
$new$'payload_hash',v.payload_hash,'bus_ids',iot.gateway_bus_ids(g.gateway_id),'binding_current',$new$],
  ['admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
$old$CASE WHEN initial_allowed THEN '[{"bus_id":"rs485-1","baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}]'::jsonb
$old$,
$new$CASE WHEN initial_allowed THEN (SELECT jsonb_agg(jsonb_build_object('bus_id',i.value,'baudrate',9600,'data_bits',8,'parity','N','stop_bits',1)
   ORDER BY i.ordinality) FROM jsonb_array_elements(iot.gateway_bus_ids(target)) WITH ORDINALITY i)
$new$],
  ['admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)',
$old$initial_bus jsonb:='[{"bus_id":"rs485-1","baudrate":9600,"data_bits":8,"parity":"N","stop_bits":1}]';
$old$,
$new$initial_bus jsonb;
$new$],
  ['admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)',
$old$ prior:=(snapshot->>'payload')::jsonb;
 IF jsonb_typeof(body)<>'object'$old$,
$new$ prior:=(snapshot->>'payload')::jsonb;
 initial_bus:=(SELECT jsonb_agg(jsonb_build_object('bus_id',i.value,'baudrate',9600,'data_bits',8,'parity','N','stop_bits',1)
  ORDER BY i.ordinality) FROM jsonb_array_elements(iot.gateway_bus_ids(j.gateway_id)) WITH ORDINALITY i);
 IF jsonb_typeof(body)<>'object'$new$],
  ['operator_rpc.sensor_app_release_register(text,text,text,text)',
$old$OR total_size<1 OR total_size>131072 THEN$old$,
$new$OR total_size<1 OR total_size>coalesce((SELECT h.max_package_bytes FROM iot.gateway_hardware_models h
        WHERE h.hardware=body->>'target_hardware'),131072) THEN$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '131 被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '131 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;
COMMIT;
