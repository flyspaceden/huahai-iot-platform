-- 同基地气象共享；仅明确气象指标，复用同一归属/配置证据验证，不开放其他塘水质。
BEGIN;
SET LOCAL lock_timeout='10s';
GRANT SELECT ON farm.alert_weather_sources TO huahai_farm_iot_read_owner;
CREATE FUNCTION farm._alert_rule_observations(selected_unit uuid,since_observed_at timestamptz,until_observed_at timestamptz,
 page_size integer,weather_points uuid[]) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;target uuid;
BEGIN
 IF selected_unit IS NULL OR since_observed_at IS NULL OR until_observed_at IS NULL OR until_observed_at<since_observed_at OR until_observed_at-since_observed_at>interval '7 days' OR page_size IS NULL
 OR page_size NOT BETWEEN 1 AND 2000 OR NOT farm.can_read_unit(selected_unit) THEN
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
  AND e.stored_at IS NOT NULL AND to_timestamp(e.observed_at_ms/1000.0)>=since_observed_at
  AND to_timestamp(e.observed_at_ms/1000.0)<=until_observed_at
  AND (CASE WHEN weather_points IS NULL THEN e.frozen->>'metric_code' LIKE '412%'
   ELSE e.frozen->>'metric_code'=ANY(ARRAY['41101','41102','41103','41104','41105','41115','41116','41117','41120'])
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

ALTER FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) FROM PUBLIC,huahai_farm_runtime;
ALTER FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) SET jit=off;
CREATE OR REPLACE FUNCTION farm.alert_rule_observations(selected_unit uuid,since_observed_at timestamptz,
 until_observed_at timestamptz,page_size integer DEFAULT 2000) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT farm._alert_rule_observations(selected_unit,since_observed_at,until_observed_at,page_size,NULL::uuid[])
$$;
ALTER FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) TO huahai_farm_runtime;
CREATE FUNCTION farm.alert_weather_observations(selected_station uuid,selected_unit uuid,
 since_observed_at timestamptz,until_observed_at timestamptz,page_size integer DEFAULT 2000) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE points uuid[]; binding_version bigint;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(SELECT 1 FROM farm.production_units u
  WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit AND u.station_id=selected_station) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT observed_point_ids,version INTO points,binding_version FROM farm.alert_weather_sources
  WHERE organization_id=farm.company() AND station_id=selected_station;
 IF coalesce(cardinality(points),0)=0 THEN RETURN jsonb_build_object('items','[]'::jsonb,'has_more',false); END IF;
 RETURN farm._alert_rule_observations(selected_unit,since_observed_at,until_observed_at,page_size,points)
  || jsonb_build_object('source_version',binding_version);
END $$;
ALTER FUNCTION farm.alert_weather_observations(uuid,uuid,timestamptz,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_weather_observations(uuid,uuid,timestamptz,timestamptz,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_weather_observations(uuid,uuid,timestamptz,timestamptz,integer) TO huahai_farm_runtime;
CREATE FUNCTION farm.alert_weather_point_options(selected_station uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target_unit uuid; facts jsonb; result jsonb;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
  JOIN farm.company_memberships m ON m.organization_id=s.organization_id AND m.user_id=farm.actor()
  WHERE s.station_id=selected_station AND s.organization_id=farm.company() AND s.status='ACTIVE'
   AND o.status='ACTIVE' AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY'
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=s.organization_id
     AND u.station_id=s.station_id AND farm.can_read_unit(u.unit_id)))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT unit_id INTO target_unit FROM farm.production_units WHERE organization_id=farm.company()
  AND station_id=selected_station AND farm.can_read_unit(unit_id) ORDER BY unit_id LIMIT 1;
 IF target_unit IS NULL THEN RETURN '[]'::jsonb; END IF;
 facts:=farm._alert_rule_observations(target_unit,now()-interval '7 days',now(),2000,ARRAY[]::uuid[]);
 IF (facts->>'has_more')::boolean THEN RAISE EXCEPTION 'HUAI_REASON:WEATHER_POINT_OPTIONS_TRUNCATED'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',x.point_id,'name',coalesce(p.name,'气象测点'),
  'metric_codes',x.metric_codes) ORDER BY x.point_id),'[]'::jsonb) INTO result
 FROM (SELECT (item->>'point_id')::uuid AS point_id,jsonb_agg(DISTINCT (item->>'metric_code')::integer) AS metric_codes
  FROM jsonb_array_elements(facts->'items') item WHERE item->>'current_source'='true'
  GROUP BY item->>'point_id') x
 LEFT JOIN iot.measurement_points p ON p.point_id=x.point_id;
 RETURN result;
END $$;
ALTER FUNCTION farm.alert_weather_point_options(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_weather_point_options(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_weather_point_options(uuid) TO huahai_farm_runtime;
ALTER FUNCTION farm.alert_weather_observations(uuid,uuid,timestamptz,timestamptz,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.alert_weather_observations(uuid,uuid,timestamptz,timestamptz,integer) SET jit=off;
COMMIT;
