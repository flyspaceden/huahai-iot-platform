-- 分页之前按规则选择的测点和通道筛选，保留旧调用合同。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE FUNCTION farm._alert_observation_page(selected_unit uuid,since_observed_at timestamptz,until_observed_at timestamptz,
 page_size integer,weather_points uuid[],metric_codes integer[],after_stored_at timestamptz,after_event_id uuid,selectors jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;target uuid;
BEGIN
 IF selected_unit IS NULL OR since_observed_at IS NULL OR until_observed_at IS NULL OR until_observed_at<since_observed_at OR until_observed_at-since_observed_at>interval '7 days' OR page_size IS NULL
 OR page_size NOT BETWEEN 1 AND 2000 OR NOT farm.can_read_unit(selected_unit)
 OR (selectors IS NOT NULL AND (jsonb_typeof(selectors)<>'array' OR
  CASE WHEN jsonb_typeof(selectors)='array' THEN jsonb_array_length(selectors) NOT BETWEEN 1 AND 128 ELSE true END))
 OR (after_stored_at IS NULL)<>(after_event_id IS NULL)
 OR (metric_codes IS NOT NULL AND (cardinality(metric_codes) NOT BETWEEN 1 AND 64
  OR array_position(metric_codes,NULL) IS NOT NULL
  OR current_setting('transaction_isolation') NOT IN ('repeatable read','serializable'))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT station_id INTO target FROM farm.production_units
 WHERE organization_id=farm.company() AND unit_id=selected_unit;
 -- 公司谓词先物化；严格租户解析器不能被SQL优化器提前到跨公司数据上。
 WITH eligible AS MATERIALIZED (
  SELECT e.*,g.node_id AS current_node,g.station_id AS current_technical_station,
   g.auth_status,v.node_id AS archived_node,v.station_id AS archived_station,
   v.payload_hash AS archived_payload_hash,v.revision,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_versions v
   ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE technical.organization_id=farm.company() AND e.state='STORED'
  AND e.stored_at IS NOT NULL
  AND (after_stored_at IS NULL OR (e.stored_at,e.event_id)>(after_stored_at,after_event_id))
  AND (metric_codes IS NULL OR e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM unnest(metric_codes) x)))
  AND (selectors IS NULL OR EXISTS (
   SELECT 1 FROM jsonb_array_elements(selectors) AS selection(criteria)
   WHERE selection.criteria->>0=e.frozen->>'metric_code'
    AND (selection.criteria->>1='' OR selection.criteria->>1=e.frozen->>'point_id')
    AND (selection.criteria->>2='' OR selection.criteria->>2=e.frozen->>'channel_id')
  ))
  AND e.observed_at_ms BETWEEN floor(extract(epoch FROM since_observed_at)*1000)::bigint-1
   AND ceil(extract(epoch FROM until_observed_at)*1000)::bigint+1
  AND to_timestamp(e.observed_at_ms/1000.0)>=since_observed_at
  AND to_timestamp(e.observed_at_ms/1000.0)<=until_observed_at
  AND (CASE WHEN weather_points IS NULL THEN e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM unnest(iot.runtime_metric_source_codes('WATER')) x))
   ELSE e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
    AND (cardinality(weather_points)=0 OR e.frozen->>'point_id'=ANY(ARRAY(SELECT x::text FROM unnest(weather_points) x))) END)
  AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
  AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
  AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
  AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
  AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
  AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.archived_payload_hash::text,e.d->>'asset_id',e.c->>'channel_id',
   (e.c->>'binding_revision')::bigint,to_timestamp(e.observed_at_ms/1000.0),
   (e.o->>'metric_code')::integer) ELSE jsonb_build_object('managed',false) END AS attribution
  FROM eligible e
 ), matched AS (
  SELECT DISTINCT ON(e.event_id) e.*,
   (auth_status='ACTIVE' AND current_node=archived_node AND current_technical_station=archived_station
    AND reported_revision=revision AND reported_hash=archived_payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true'
    AND CASE WHEN managed THEN attribution->>'is_current'='true' ELSE weather_points IS NOT NULL OR EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
      AND b.unit_id=selected_unit AND b.point_id::text=d->>'point_id'
      AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())) END) AS is_current
  FROM attributed e WHERE
   (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=target::text
    AND (weather_points IS NOT NULL OR attribution->>'unit_id'=selected_unit::text))
   OR (NOT managed AND archived_station=target AND (weather_points IS NOT NULL OR EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
     AND b.unit_id=selected_unit AND b.station_id=target AND b.point_id::text=d->>'point_id'
     AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
     AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))))
  ORDER BY e.event_id
 ), chosen AS (
  SELECT * FROM matched WHERE weather_points IS NULL OR cardinality(weather_points)>0
   OR event_id IN(SELECT event_id FROM iot.channel_public_latest)
  ORDER BY stored_at,event_id LIMIT page_size+1
 ), payload AS (
  SELECT jsonb_build_object('event_id',event_id,'stored_at',stored_at,
   'unit_id',selected_unit,'station_id',target,
   'input_source',CASE WHEN weather_points IS NULL THEN 'WATER' ELSE 'WEATHER_OBSERVED' END,'gateway_id',gateway_id,
   'point_id',d->>'point_id','asset_id',d->>'asset_id','channel_id',c->>'channel_id',
   'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
   'metric_binding',CASE WHEN frozen ? 'metric_version_id' THEN jsonb_build_object(
    'metric_code',frozen->'metric_code','metric_version_id',frozen->'metric_version_id',
    'metric_version',frozen->'metric_version','catalog_hash',frozen->'catalog_hash',
    'metric_semantic_hash',frozen->'metric_semantic_hash','metric_name',frozen->'metric_name',
    'metric_unit',frozen->'metric_unit','metric_source_family',frozen->'metric_source_family',
    'rule_sources',frozen->'rule_sources') ELSE NULL END,
   'observed_at',to_timestamp(observed_at_ms/1000.0),'received_at',received_at,
   'value_text',frozen->>'value','quality',frozen->>'quality',
   'source_type',frozen->>'source_type','calibration_state',frozen->>'calibration_state',
   'current_source',coalesce(is_current,false),'collection_provenance',
   CASE WHEN managed THEN attribution ELSE NULL END) AS item,stored_at,event_id
  FROM chosen
 ) SELECT jsonb_build_object('items',coalesce((SELECT jsonb_agg(item ORDER BY stored_at,event_id)
  FROM (SELECT * FROM payload ORDER BY stored_at,event_id LIMIT page_size) rows),'[]'::jsonb),
  'has_more',(SELECT count(*)>page_size FROM payload)) INTO result;
 RETURN result;
END $$;
ALTER FUNCTION farm._alert_observation_page(uuid,timestamptz,timestamptz,integer,uuid[],integer[],timestamptz,uuid,jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._alert_observation_page(uuid,timestamptz,timestamptz,integer,uuid[],integer[],timestamptz,uuid,jsonb) FROM PUBLIC,huahai_farm_runtime;
ALTER FUNCTION farm._alert_observation_page(uuid,timestamptz,timestamptz,integer,uuid[],integer[],timestamptz,uuid,jsonb) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm._alert_observation_page(uuid,timestamptz,timestamptz,integer,uuid[],integer[],timestamptz,uuid,jsonb) SET jit=off;
CREATE OR REPLACE FUNCTION farm._alert_observation_page(selected_unit uuid,since_observed_at timestamptz,until_observed_at timestamptz,
 page_size integer,weather_points uuid[],metric_codes integer[],after_stored_at timestamptz,after_event_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
BEGIN
 RETURN farm._alert_observation_page(selected_unit,since_observed_at,until_observed_at,page_size,
  weather_points,metric_codes,after_stored_at,after_event_id,NULL);
END $$;
ALTER FUNCTION farm._alert_observation_page(uuid,timestamptz,timestamptz,integer,uuid[],integer[],timestamptz,uuid) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm._alert_observation_page(uuid,timestamptz,timestamptz,integer,uuid[],integer[],timestamptz,uuid) SET jit=off;
CREATE FUNCTION farm.alert_water_live_page(selected_unit uuid,since_observed_at timestamptz,
 until_observed_at timestamptz,page_size integer,metric_codes integer[],after_stored_at timestamptz,after_event_id uuid,selectors jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
BEGIN
 IF metric_codes IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN farm._alert_observation_page(selected_unit,since_observed_at,until_observed_at,page_size,
  NULL,metric_codes,after_stored_at,after_event_id,selectors);
END $$;
ALTER FUNCTION farm.alert_water_live_page(uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_water_live_page(uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) FROM PUBLIC,huahai_farm_runtime;
ALTER FUNCTION farm.alert_water_live_page(uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.alert_water_live_page(uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) SET jit=off;
GRANT EXECUTE ON FUNCTION farm.alert_water_live_page(uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) TO huahai_farm_runtime;
CREATE FUNCTION farm.alert_weather_live_page(selected_station uuid,selected_unit uuid,
 since_observed_at timestamptz,until_observed_at timestamptz,page_size integer,metric_codes integer[],after_stored_at timestamptz,after_event_id uuid,selectors jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE points uuid[];binding_version bigint;result jsonb;safe_items jsonb;
BEGIN
 IF metric_codes IS NULL OR NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(SELECT 1 FROM farm.production_units u
  WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit AND u.station_id=selected_station) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT observed_point_ids,version INTO points,binding_version FROM farm.alert_weather_sources
  WHERE organization_id=farm.company() AND station_id=selected_station;
 IF coalesce(cardinality(points),0)=0 THEN RETURN jsonb_build_object('items','[]'::jsonb,'has_more',false); END IF;
 result:=farm._alert_observation_page(selected_unit,since_observed_at,until_observed_at,page_size,points,
  metric_codes,after_stored_at,after_event_id,selectors);
 SELECT coalesce(jsonb_agg(item||jsonb_build_object('collection_provenance',
  CASE WHEN jsonb_typeof(item->'collection_provenance')='object' THEN jsonb_build_object(
   'managed',item#>'{collection_provenance,managed}',
   'resolution_state',item#>'{collection_provenance,resolution_state}',
   'organization_id',item#>'{collection_provenance,organization_id}',
   'effective_from',item#>'{collection_provenance,effective_from}',
   'effective_until',item#>'{collection_provenance,effective_until}',
   'business_station_id',selected_station,
   'is_current',item#>'{collection_provenance,is_current}') ELSE NULL END) ORDER BY ordinal),'[]'::jsonb)
 INTO safe_items FROM jsonb_array_elements(result->'items') WITH ORDINALITY AS entries(item,ordinal);
 RETURN jsonb_set(result,'{items}',safe_items)||jsonb_build_object('source_version',binding_version);
END $$;
ALTER FUNCTION farm.alert_weather_live_page(uuid,uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_weather_live_page(uuid,uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) FROM PUBLIC,huahai_farm_runtime;
ALTER FUNCTION farm.alert_weather_live_page(uuid,uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.alert_weather_live_page(uuid,uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) SET jit=off;
GRANT EXECUTE ON FUNCTION farm.alert_weather_live_page(uuid,uuid,timestamptz,timestamptz,integer,integer[],timestamptz,uuid,jsonb) TO huahai_farm_runtime;
COMMIT;
