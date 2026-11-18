-- 144之后：只按窗口中已核实的事件键查历史映射，不扫描整塘导入清单。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $migration$
DECLARE definition text;previous_body text;replacement text;marker text;fragment text;
BEGIN
 SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,previous_body
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=to_regprocedure('farm.screen_pond_history_channels(uuid,bigint,bigint)')
  AND p.prosecdef AND p.provolatile='s' AND l.lanname='plpgsql'
  AND r.rolname='huahai_farm_iot_read_owner'
  AND cardinality(p.proconfig)=3
  AND p.proconfig @> ARRAY['search_path=pg_catalog, farm, iot','plan_cache_mode=force_generic_plan','jit=off'];
 IF definition IS NULL OR md5(previous_body)<>'2f4f9d04daf052d4cacfed9d8d32c99b' THEN
  RAISE EXCEPTION '148 历史目录与144基线不匹配，未修改'; END IF;
 marker:=$old$), event_keys AS MATERIALIZED (
 SELECT DISTINCT event_id::text resource_id FROM scoped
), mapping AS MATERIALIZED (
 SELECT i.resource_id,i.original_identity,i.original_identity_hash,m.cutoff_at
 FROM farm.legacy_pond_import_items i
 JOIN farm.legacy_pond_imports m ON m.manifest_id=i.manifest_id AND m.organization_id=i.organization_id
 AND m.station_id=i.station_id AND m.unit_id=i.unit_id
 WHERE i.organization_id=farm.company() AND i.station_id=target AND i.unit_id=selected_unit AND i.kind='CHANNEL_EVENT'
 AND (i.resource_id IN(SELECT resource_id FROM event_keys)) IS TRUE
$old$;
 fragment:='';
 IF (length(previous_body)-length(replace(previous_body,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '148 历史映射入口匹配数量异常，未修改'; END IF;
 replacement:=replace(previous_body,marker,fragment);
 marker:=' FROM scoped e LEFT JOIN mapping i ON i.resource_id=e.event_id::text';
 fragment:=$new$ FROM scoped e LEFT JOIN LATERAL (
 SELECT i.resource_id,i.original_identity,i.original_identity_hash,m.cutoff_at
 FROM farm.legacy_pond_import_items i
 JOIN farm.legacy_pond_imports m ON m.manifest_id=i.manifest_id AND m.organization_id=i.organization_id
 AND m.station_id=i.station_id AND m.unit_id=i.unit_id
 WHERE i.organization_id=farm.company() AND i.station_id=target AND i.unit_id=selected_unit
 AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text OFFSET 0
 ) i ON true$new$;
 IF (length(replacement)-length(replace(replacement,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '148 历史映射回接匹配数量异常，未修改'; END IF;
 replacement:=replace(replacement,marker,fragment);
 IF (length(definition)-length(replace(definition,previous_body,'')))/length(previous_body)<>1 THEN
  RAISE EXCEPTION '148 函数体匹配数量异常，未修改'; END IF;
 EXECUTE replace(definition,previous_body,replacement);
END $migration$;
COMMIT;
