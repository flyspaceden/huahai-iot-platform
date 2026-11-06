-- 完整七字段历史来源在分桶前精确匹配；旧8arg读数/3arg目录保持不变。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $guard$
DECLARE bridge text;catalog text;definition text;marker text;
BEGIN
 SELECT p.prosrc INTO bridge FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
 WHERE p.oid=to_regprocedure('farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer)')
  AND p.prosecdef AND r.rolname='huahai_farm_iot_read_owner'
  AND 'search_path=pg_catalog, farm, iot'=ANY(p.proconfig);
 IF bridge IS NULL OR md5(bridge)<>'9edca426e56546084bef96f9b1d364bc' THEN
  RAISE EXCEPTION '142 小程序140序列化基线不匹配，未修改'; END IF;
 SELECT p.prosrc,pg_get_functiondef(p.oid) INTO catalog,definition FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
 WHERE p.oid=to_regprocedure('farm.screen_pond_history_channels(uuid,bigint,bigint)')
  AND p.prosecdef AND r.rolname='huahai_farm_iot_read_owner'
  AND 'search_path=pg_catalog, farm, iot'=ANY(p.proconfig);
 IF catalog IS NULL OR md5(catalog)<>'8cf48a6c808b1a09a6d7ed3b1750a3c7' THEN
  RAISE EXCEPTION '142 历史来源目录基线不匹配'; END IF;
 marker:='farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,false)';
 IF (length(catalog)-length(replace(catalog,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '142 历史来源目录入口不匹配'; END IF;
 definition:=replace(definition,
  'farm.screen_pond_history_channels(selected_unit uuid, since_ms bigint, until_ms bigint)',
  'farm.screen_pond_history_channels(selected_unit uuid, since_ms bigint, until_ms bigint, selected_gateway uuid, selected_channel text)');
 IF position('selected_gateway uuid, selected_channel text)' IN definition)=0 THEN
  RAISE EXCEPTION '142 历史来源目录签名不匹配'; END IF;
 EXECUTE replace(definition,marker,
  'farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,false,selected_gateway,selected_channel)');
END $guard$;
ALTER FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint,uuid,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint,uuid,text) TO huahai_farm_runtime;

CREATE FUNCTION farm.iot_unit_source_telemetry(selected_unit uuid,selected_source jsonb,
 since_ms bigint,until_ms bigint,selected_buckets integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $source$
DECLARE target uuid;gateway_value uuid;point_value uuid;physical_value uuid;metric_value integer;
DECLARE readings jsonb;result jsonb;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_source IS NULL OR jsonb_typeof(selected_source)<>'object' THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF NOT selected_source ?& ARRAY['gateway_id','channel_id','point_id','metric_code','physical_asset_id','asset_id','unit']
  OR (SELECT count(*) FROM jsonb_object_keys(selected_source))<>7
  OR jsonb_typeof(selected_source->'gateway_id')<>'string'
  OR jsonb_typeof(selected_source->'channel_id')<>'string'
  OR selected_source->>'channel_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
  OR jsonb_typeof(selected_source->'metric_code')<>'number'
  OR selected_source->>'metric_code' !~ '^[1-9][0-9]{4}$'
  OR jsonb_typeof(selected_source->'point_id') NOT IN('string','null')
  OR jsonb_typeof(selected_source->'physical_asset_id') NOT IN('string','null')
  OR jsonb_typeof(selected_source->'asset_id') NOT IN('string','null')
  OR jsonb_typeof(selected_source->'unit') NOT IN('string','null')
  OR length(selected_source->>'asset_id')>128 OR length(selected_source->>'unit')>64
  OR selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR since_ms IS NULL OR until_ms IS NULL OR since_ms NOT BETWEEN 0 AND 4102444800000
  OR until_ms NOT BETWEEN 0 AND 4102444800000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF since_ms>=until_ms OR until_ms-since_ms>2678400000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 BEGIN
  gateway_value:=(selected_source->>'gateway_id')::uuid;
  point_value:=(selected_source->>'point_id')::uuid;
  physical_value:=(selected_source->>'physical_asset_id')::uuid;
  metric_value:=(selected_source->>'metric_code')::integer;
 EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END;
 SELECT station_id INTO target FROM farm.production_units
 WHERE unit_id=selected_unit AND organization_id=farm.company();
 WITH rows AS MATERIALIZED (
  SELECT r.* FROM farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,false,
   gateway_value,selected_source->>'channel_id',metric_value) r
  WHERE r.channel->>'gateway_id' IS NOT DISTINCT FROM gateway_value::text
   AND r.channel->>'channel_id' IS NOT DISTINCT FROM selected_source->>'channel_id'
   AND r.channel->>'point_id' IS NOT DISTINCT FROM point_value::text
   AND r.channel->>'metric_code' IS NOT DISTINCT FROM selected_source->>'metric_code'
   AND r.provenance->>'physical_asset_id' IS NOT DISTINCT FROM physical_value::text
   AND r.channel->>'asset_id' IS NOT DISTINCT FROM selected_source->>'asset_id'
   AND r.channel->>'unit' IS NOT DISTINCT FROM selected_source->>'unit'
 ), chosen AS (
  SELECT DISTINCT ON(floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms))) r.*
  FROM rows r ORDER BY floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms)),
   r.observed_at_ms DESC,r.event_id DESC
 ), projected AS (
  SELECT farm.collection_telemetry_item(target,to_jsonb(r)) ||
   jsonb_build_object('collection_provenance',r.provenance,'unit_id',selected_unit,
    'physical_asset_id',r.provenance->'physical_asset_id','read_only',true) item,r.observed_at_ms,r.event_id
  FROM chosen r
 ) SELECT coalesce(jsonb_agg(item ORDER BY observed_at_ms,event_id),'[]'::jsonb) INTO readings FROM projected;
 -- 与140保持同一补字段规则；名称/地址仅取已核对的当前绑定或原配置版本。
 SELECT coalesce(jsonb_agg(item || jsonb_build_object(
  'point_name',CASE WHEN item#>>'{collection_provenance,basis}'='EXPLICIT_POINT_BINDING'
   THEN to_jsonb(point.name) ELSE item->'point_name' END,
  'gateway_name',CASE WHEN item#>>'{collection_provenance,basis}'='EXPLICIT_POINT_BINDING'
   THEN to_jsonb(coalesce(to_jsonb(gateway)->>'display_name',gateway.gateway_code)) ELSE item->'gateway_name' END,
  'modbus_address',CASE WHEN item ? 'modbus_address' THEN item->'modbus_address' ELSE archived.address END,
  'original',CASE WHEN item#>>'{collection_provenance,basis}'='LEGACY_CONFIRMED'
   THEN (item->'original')||jsonb_build_object('control_eligible',false) ELSE item->'original' END
 ) ORDER BY ordinal),'[]'::jsonb) INTO result
 FROM jsonb_array_elements(readings) WITH ORDINALITY AS reading(item,ordinal)
 LEFT JOIN iot.measurement_points point ON point.point_id::text=item->>'point_id' AND point.station_id=target
 LEFT JOIN iot.gateways gateway ON gateway.gateway_id::text=item->>'gateway_id' AND gateway.station_id=target
 LEFT JOIN LATERAL (
  SELECT CASE WHEN count(*)=1 THEN jsonb_agg(device->'modbus_address')->0 END AS address
  FROM iot.sensor_configuration_versions config
  CROSS JOIN LATERAL jsonb_array_elements(config.canonical_payload::jsonb->'devices') device
  WHERE config.gateway_id::text=item->>'gateway_id' AND config.revision::text=item->>'config_revision'
   AND device->>'asset_id'=item->>'asset_id' AND device->>'point_id'=item->>'point_id'
 ) archived ON NOT (item ? 'modbus_address');
 RETURN result;
END $source$;
ALTER FUNCTION farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer) TO huahai_farm_runtime;
ALTER FUNCTION farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer) SET jit=off;
COMMIT;
