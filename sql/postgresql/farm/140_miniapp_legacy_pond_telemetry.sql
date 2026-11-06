-- 小程序沿用屏幕精确历史归属；只替换公开RPC，不扩大私有读取权限。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ DECLARE expected record; BEGIN
 FOR expected IN SELECT * FROM (VALUES
  ('farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer)',
   '8ac866d76132edee89ee0bb48e4b259b'),
  ('farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)',
   '92cbf9f1d26a115b0a39759cb02bb7f0'),
  ('farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text)',
   '3387591d913b479b6db972193ff0f20e')
 ) AS baseline(signature,source_hash) LOOP
  IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
   WHERE p.oid=to_regprocedure(expected.signature) AND md5(p.prosrc)=expected.source_hash
    AND p.prosecdef AND r.rolname='huahai_farm_iot_read_owner'
    AND has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE')
    AND 'search_path=pg_catalog, farm, iot'=ANY(p.proconfig)
    AND NOT EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
     WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))
  THEN RAISE EXCEPTION '140 塘口读数接口或094精确来源基线不匹配，已停止更新'; END IF;
 END LOOP;
END $$;

CREATE OR REPLACE FUNCTION farm.iot_unit_telemetry(selected_unit uuid,selected_metric integer,
 since_ms bigint,until_ms bigint,latest_only boolean,selected_gateway uuid DEFAULT NULL,
 selected_channel text DEFAULT NULL,selected_buckets integer DEFAULT 200)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;readings jsonb;result jsonb;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT station_id INTO target FROM farm.production_units
 WHERE unit_id=selected_unit AND organization_id=farm.company();
 IF latest_only IS NULL OR selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

 readings:=farm.screen_pond_telemetry(selected_unit,selected_metric,since_ms,until_ms,latest_only,
  selected_gateway,selected_channel,NULL,NULL,NULL,selected_buckets,NULL,false);
 SELECT coalesce(jsonb_agg(item || jsonb_build_object(
  -- 003的显式测点绑定原本显示当前名称；历史清单仍保持086的历史名称和未知测点名。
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
  -- 只从已核对的原配置版本取地址；缺少或重复的设备证据保持未知。
  SELECT CASE WHEN count(*)=1 THEN jsonb_agg(device->'modbus_address')->0 END AS address
  FROM iot.sensor_configuration_versions config
  CROSS JOIN LATERAL jsonb_array_elements(config.canonical_payload::jsonb->'devices') device
  WHERE config.gateway_id::text=item->>'gateway_id' AND config.revision::text=item->>'config_revision'
   AND device->>'asset_id'=item->>'asset_id' AND device->>'point_id'=item->>'point_id'
 ) archived ON NOT (item ? 'modbus_address');
 RETURN result;
END $$;
-- CREATE OR REPLACE保留原owner/ACL；不向runtime授权内部行函数。
COMMIT;
