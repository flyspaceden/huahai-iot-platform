-- 未分塘旧预警仅保留冻结历史，不迁移活动状态、规则、通知或恢复事实。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.legacy_pond_import_items DROP CONSTRAINT legacy_pond_import_items_kind_check;
ALTER TABLE farm.legacy_pond_import_items ADD CONSTRAINT legacy_pond_import_items_kind_check
 CHECK(kind IN('CHANNEL_EVENT','INSPECTION','ADVICE','GATEWAY','POINT','LEGACY_OBSERVATION','LEGACY_ALERT'));

CREATE FUNCTION farm.legacy_alert_identity(identifier uuid,cutoff timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot SET TimeZone='UTC' AS $$
DECLARE a iot.alerts%ROWTYPE;organization uuid;
BEGIN
 SELECT * INTO a FROM iot.alerts WHERE alert_id=identifier;
 SELECT organization_id INTO organization FROM iot.stations WHERE station_id=a.station_id;
 IF a.alert_id IS NULL OR cutoff IS NULL OR a.created_at>cutoff OR a.triggered_at>cutoff OR a.updated_at>cutoff
  OR a.status NOT IN('OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED')
  OR (farm.company() IS NOT NULL AND organization IS DISTINCT FROM farm.company())
  OR EXISTS(SELECT 1 FROM farm.legacy_pond_import_items i WHERE i.kind='LEGACY_ALERT' AND i.resource_id=identifier::text)
  OR farm.collection_evidence_target(a.evidence)->>'managed' IS DISTINCT FROM 'false'
  OR EXISTS(SELECT 1 FROM jsonb_path_query(a.evidence,'$.**.unit_id') value WHERE value<>'null'::jsonb)
  OR EXISTS(SELECT 1 FROM jsonb_path_query(a.evidence,'$.**.point_id') point WHERE EXISTS(
   SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=organization AND b.point_id::text=point#>>'{}'
    AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at)) OR EXISTS(
   SELECT 1 FROM farm.pond_measurement_points p WHERE p.organization_id=organization AND p.point_id::text=point#>>'{}'
    AND p.recorded_at<=a.triggered_at))
  OR EXISTS(SELECT 1 FROM jsonb_path_query(a.evidence,'$.**.batch_id') batch WHERE EXISTS(
   SELECT 1 FROM farm.batch_profiles p WHERE p.batch_id::text=batch#>>'{}')) THEN RETURN NULL; END IF;
 -- Canonical原行作为字符串保留jsonb数值精度，避免Python JSON往返舍入。
 RETURN jsonb_build_object('schema_version',1,'kind','LEGACY_ALERT','station_id',a.station_id,
  'record_canonical',to_jsonb(a)::text);
END $$;
ALTER FUNCTION farm.legacy_alert_identity(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.legacy_alert_identity(uuid,timestamptz) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

CREATE FUNCTION farm.screen_pond_legacy_alerts(selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE item record;record_value jsonb;items jsonb:='[]';needs_review boolean:=false;total integer;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT count(*) INTO total FROM farm.legacy_pond_import_items i WHERE i.organization_id=farm.company()
  AND i.unit_id=selected_unit AND i.kind='LEGACY_ALERT';
 IF total>5000 THEN RETURN jsonb_build_object('items','[]'::jsonb,'module_status','UNAVAILABLE'); END IF;
 FOR item IN SELECT i.resource_id,i.original_identity,i.original_identity_hash,i.station_id,i.unit_id,
  m.manifest_id,m.manifest_hash,m.cutoff_at,m.recorded_at FROM farm.legacy_pond_import_items i
  JOIN farm.legacy_pond_imports m USING(manifest_id)
  WHERE i.organization_id=farm.company() AND i.unit_id=selected_unit AND i.kind='LEGACY_ALERT'
  ORDER BY i.resource_id LOOP
  IF item.original_identity->>'kind' IS DISTINCT FROM 'LEGACY_ALERT'
   OR item.original_identity->>'schema_version' IS DISTINCT FROM '1'
   OR item.original_identity->>'station_id' IS DISTINCT FROM item.station_id::text
   OR encode(public.digest(item.original_identity::text,'sha256'),'hex') IS DISTINCT FROM item.original_identity_hash THEN
   needs_review:=true;CONTINUE; END IF;
  BEGIN
   record_value:=(item.original_identity->>'record_canonical')::jsonb;
   IF record_value->>'alert_id' IS DISTINCT FROM item.resource_id
    OR record_value->>'station_id' IS DISTINCT FROM item.station_id::text
    OR record_value->>'status' NOT IN('OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED')
    OR record_value->>'severity' NOT IN('INFO','WARNING','LOW','MEDIUM','HIGH','CRITICAL')
    OR (record_value->>'triggered_at')::timestamptz>item.cutoff_at
    OR (record_value->>'created_at')::timestamptz>item.cutoff_at THEN needs_review:=true;CONTINUE; END IF;
  EXCEPTION WHEN invalid_text_representation OR invalid_datetime_format OR datetime_field_overflow THEN
   needs_review:=true;CONTINUE;
  END;
  items:=items||jsonb_build_array(jsonb_build_object('alert_id',item.resource_id,'organization_id',farm.company(),
   'station_id',item.station_id,'unit_id',item.unit_id,'alert_type',record_value->'alert_type',
   'title',record_value->'title','message',record_value->'message','metric_code',record_value->'metric_code',
   'severity',record_value->'severity','original_status',record_value->'status','triggered_at',record_value->'triggered_at',
   'original_acknowledged_at',record_value->'acknowledged_at','original_resolved_at',record_value->'resolved_at',
   'original_suppressed_at',record_value->'suppressed_at','source_type',record_value->'source_type',
   'manifest_id',item.manifest_id,'manifest_hash',item.manifest_hash,'cutoff_at',item.cutoff_at,'archived_at',item.recorded_at,
   'attribution_basis','LEGACY_CONFIRMED','historical_only',true,'read_only',true,'control_eligible',false,
   'notification_eligible',false,'evaluation_state','PENDING_NEW_OBSERVATION'));
 END LOOP;
 SELECT coalesce(jsonb_agg(value ORDER BY value->>'triggered_at' DESC,value->>'alert_id'),'[]') INTO items FROM jsonb_array_elements(items);
 RETURN jsonb_build_object('items',items,'module_status',CASE WHEN needs_review THEN 'NEEDS_REVIEW'
  WHEN jsonb_array_length(items)>0 THEN 'OK' ELSE 'NO_DATA' END);
END $$;
ALTER FUNCTION farm.screen_pond_legacy_alerts(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_legacy_alerts(uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION farm.screen_pond_legacy_alerts(uuid) TO huahai_farm_runtime;
-- 新首页仅排除已明确归档的旧活动投影；不改旧预警事实或新塘事件。
ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) RENAME TO overview_iot_pre_legacy_alert_102;
REVOKE ALL ON FUNCTION farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[]) FROM PUBLIC,huahai_farm_runtime;
CREATE FUNCTION farm.overview_iot(selected_units uuid[],selected_stations uuid[],selected_metrics integer[]) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE previous jsonb;alerts jsonb;
BEGIN
 previous:=farm.overview_iot_pre_legacy_alert_102(selected_units,selected_stations,selected_metrics);
 SELECT coalesce(jsonb_agg(item),'[]') INTO alerts FROM jsonb_array_elements(previous->'alerts') item
 WHERE NOT EXISTS(SELECT 1 FROM farm.legacy_pond_import_items i WHERE i.organization_id=farm.company()
  AND i.kind='LEGACY_ALERT' AND i.resource_id=item->>'alert_id');
 RETURN jsonb_set(previous,'{alerts}',alerts);
END $$;
ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) TO huahai_farm_runtime;
COMMIT;
