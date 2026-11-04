-- 历史试算只读取服务器已保存的同基地气象版本；不接收任意测点清单。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.alert_simulations DROP CONSTRAINT alert_simulations_mode_check;
ALTER TABLE farm.alert_simulations ADD CONSTRAINT alert_simulations_mode_check
 CHECK(mode IN('CURRENT_HYPOTHESIS','AS_WAS'));
GRANT SELECT ON farm.alert_weather_source_versions TO huahai_farm_iot_read_owner;
CREATE FUNCTION farm.alert_weather_history_observations(selected_station uuid,selected_unit uuid,selected_version bigint,
 since_observed_at timestamptz,until_observed_at timestamptz,page_size integer DEFAULT 2000) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE points uuid[];binding_version bigint;result jsonb;safe_items jsonb;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(SELECT 1 FROM farm.production_units u
  WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit AND u.station_id=selected_station) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 IF selected_version IS NULL OR selected_version<1 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT observed_point_ids,version INTO points,binding_version FROM farm.alert_weather_source_versions
  WHERE organization_id=farm.company() AND station_id=selected_station AND version=selected_version;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF coalesce(cardinality(points),0)=0 THEN RETURN jsonb_build_object('items','[]'::jsonb,'has_more',false,'source_version',binding_version); END IF;
 result:=farm._alert_rule_observations(selected_unit,since_observed_at,until_observed_at,page_size,points);
 SELECT coalesce(jsonb_agg(item||jsonb_build_object('collection_provenance',
  CASE WHEN jsonb_typeof(item->'collection_provenance')='object' THEN jsonb_build_object(
   'managed',item#>'{collection_provenance,managed}',
   'resolution_state',item#>'{collection_provenance,resolution_state}',
   'business_station_id',selected_station,
   'is_current',item#>'{collection_provenance,is_current}') ELSE NULL END)),'[]'::jsonb)
 INTO safe_items FROM jsonb_array_elements(result->'items') item;
 RETURN jsonb_set(result,'{items}',safe_items)||jsonb_build_object('source_version',binding_version);
END $$;
ALTER FUNCTION farm.alert_weather_history_observations(uuid,uuid,bigint,timestamptz,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_weather_history_observations(uuid,uuid,bigint,timestamptz,timestamptz,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_weather_history_observations(uuid,uuid,bigint,timestamptz,timestamptz,integer) TO huahai_farm_runtime;
ALTER FUNCTION farm.alert_weather_history_observations(uuid,uuid,bigint,timestamptz,timestamptz,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.alert_weather_history_observations(uuid,uuid,bigint,timestamptz,timestamptz,integer) SET jit=off;
COMMIT;
