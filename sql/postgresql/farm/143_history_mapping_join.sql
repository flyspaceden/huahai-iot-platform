-- 141之后：历史分支复用入口塘权限，逐行精确连接映射；不改变实时分支或任何原始记录。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $migration$
DECLARE definition text;previous_body text;replacement text;marker text;fragment text;
BEGIN
 SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,previous_body
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=to_regprocedure('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)')
  AND p.prosecdef AND p.provolatile='s' AND l.lanname='plpgsql'
  AND r.rolname='huahai_farm_iot_read_owner';
 IF definition IS NULL OR md5(previous_body)<>'cbeb23c487d164dd8f245a8efce31208'
  OR NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
   WHERE p.oid=to_regprocedure('farm.legacy_pond_target(uuid,text,text)')
    AND md5(p.prosrc)='6e403cba5462d9cd943a64b183363989' AND p.prosecdef AND p.provolatile='s'
    AND r.rolname='huahai_farm_iot_read_owner') THEN
  RAISE EXCEPTION '143 历史读取及映射证明基线不匹配，未修改'; END IF;

 marker:=$old$   farm.legacy_pond_target(selected_unit,'CHANNEL_EVENT',e.event_id::text) AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',now()) AS logical_now
  FROM eligible e CROSS JOIN LATERAL ($old$;
 fragment:=$new$   CASE WHEN imported_manifest.manifest_id IS NOT NULL THEN jsonb_build_object(
    'manifest_id',imported_manifest.manifest_id,'original_identity',imported_item.original_identity,
    'expected_identity_hash',imported_item.original_identity_hash,'cutoff_at',imported_manifest.cutoff_at)
   END AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   NULL::jsonb AS logical_now
  FROM eligible e
  -- 入口仍执行can_read_unit；每条映射仍同时限定公司、基地、塘、类型和原事件。
  LEFT JOIN LATERAL (
   SELECT i.* FROM farm.legacy_pond_import_items i
   WHERE i.organization_id=farm.company() AND i.station_id=target
    AND i.unit_id=selected_unit AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text
   -- 固定事件键，避免候选行数低估后对每条样本重扫整塘映射。
   OFFSET 0
  ) imported_item ON true
  LEFT JOIN farm.legacy_pond_imports imported_manifest
   ON imported_manifest.manifest_id=imported_item.manifest_id
    AND imported_manifest.organization_id=imported_item.organization_id
    AND imported_manifest.station_id=imported_item.station_id AND imported_manifest.unit_id=imported_item.unit_id
  CROSS JOIN LATERAL ($new$;
 IF (length(previous_body)-length(replace(previous_body,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '143 历史证明入口匹配数量异常，未修改'; END IF;
 replacement:=replace(previous_body,marker,fragment);
 -- eligible仅在NOT latest_only时产生行，logical_now只被实时条件使用；实时专用分支保持原样。
 IF (length(definition)-length(replace(definition,previous_body,'')))/length(previous_body)<>1 THEN
  RAISE EXCEPTION '143 函数体匹配数量异常，未修改'; END IF;
 EXECUTE replace(definition,previous_body,replacement);
END $migration$;
COMMIT;
