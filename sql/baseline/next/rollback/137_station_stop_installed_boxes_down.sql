-- 回退 137：停用基地恢复成按已激活的盒子和旧版探头登记判断，再删掉计数函数。不动数据，可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  [
$old$  IF target_status <> 'ACTIVE' AND farm.station_installed_gateways(before_item.station_id) > 0 THEN$old$,
$new$  IF target_status <> 'ACTIVE' AND EXISTS (
    SELECT 1 FROM iot.gateways WHERE station_id = before_item.station_id AND auth_status = 'ACTIVE'
  ) THEN$new$],
  [
$old$    WHERE sensor.status = 'ACTIVE'
      AND farm.collection_pond_assignment(gateway.gateway_id, clock_timestamp())->>'station_id'
        = before_item.station_id::text$old$,
$new$    WHERE gateway.station_id = before_item.station_id AND sensor.status = 'ACTIVE'$new$]];
 edit text[]; definition text; old_count int; new_count int;
 target constant regprocedure := 'admin_rpc.transition_station(text,bigint,text,jsonb)'::regprocedure;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[1], ''))) / length(edit[1]);
  new_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换回
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '回退 137 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', target, old_count, new_count; END IF;
  EXECUTE replace(definition, edit[1], edit[2]);
 END LOOP;
END $patch$;

DROP FUNCTION IF EXISTS farm.station_installed_gateways(uuid);
COMMIT;
