-- 大屏复用逐样本归属投影：先选具体来源，再取桶内末样本，不按当前设备位置挪历史。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE FUNCTION farm.screen_pond_channel_identity(selected_event uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT jsonb_build_object(
  'event_id',e.event_id::text,'organization_id',s.organization_id::text,
  'station_id',e.station_id::text,'gateway_id',e.gateway_id::text,
  'node_id',e.frozen->>'node_id','asset_id',e.frozen->>'asset_id',
  'point_id',e.frozen->>'point_id','channel_id',e.frozen->>'channel_id',
  'binding_revision',e.frozen->>'binding_revision','config_revision',v.revision::text,
  'config_hash',v.payload_hash::text,'metric_code',e.frozen->'metric_code',
  'unit',e.frozen->>'unit','observed_at_ms',e.observed_at_ms,'source_type',e.frozen->>'source_type')
 FROM iot.channel_ingest e JOIN iot.stations s ON s.station_id=e.station_id
 JOIN iot.sensor_configuration_versions v
  ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
 WHERE e.event_id=selected_event AND s.organization_id=farm.company()
$$;
ALTER FUNCTION farm.screen_pond_channel_identity(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_channel_identity(uuid) FROM PUBLIC,huahai_farm_runtime;

CREATE FUNCTION farm.screen_pond_actual_history_started(gateway uuid,asset text,point text,at_time timestamptz)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT EXISTS(SELECT 1 FROM farm.gateway_deployment_periods p
  JOIN farm.collection_resources r ON r.kind='GATEWAY' AND r.id=p.gateway_id AND r.timeline_version=p.version
  WHERE p.organization_id=farm.company() AND p.gateway_id=gateway AND p.valid_from<=at_time)
 OR EXISTS(SELECT 1 FROM farm.sensor_installation_periods p
  JOIN farm.collection_resources r ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
  WHERE p.organization_id=farm.company() AND p.gateway_id=gateway
   AND (p.technical_asset_id=asset OR p.point_id=point) AND p.valid_from<=at_time)
$$;
ALTER FUNCTION farm.screen_pond_actual_history_started(uuid,text,text,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_actual_history_started(uuid,text,text,timestamptz) FROM PUBLIC,huahai_farm_runtime;

CREATE FUNCTION farm.screen_pond_channel_rows(selected_unit uuid,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,
 selected_metric integer DEFAULT NULL)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT u.station_id INTO target FROM farm.production_units u
 WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit;
 IF latest_only IS NULL OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

 RETURN QUERY
 WITH managed AS MATERIALIZED (
  SELECT r.* FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric) r
 ), eligible AS MATERIALIZED (
  SELECT e.*,g.auth_status,g.node_id AS current_node,g.station_id AS current_station,g.gateway_code,
   v.node_id AS archived_node,v.station_id AS archived_station,v.revision,v.payload_hash AS config_hash,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.screen_pond_channel_identity(e.event_id) AS identity
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations s ON s.station_id=e.station_id AND s.organization_id=farm.company()
  JOIN iot.stations current_station ON current_station.station_id=g.station_id
   AND current_station.organization_id=s.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id'
   AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND NOT EXISTS(SELECT 1 FROM managed r WHERE r.event_id=e.event_id)
 ), evidence AS MATERIALIZED (
  SELECT e.*,bindings.unit_count,bindings.only_unit,
   farm.legacy_pond_target(selected_unit,'CHANNEL_EVENT',e.event_id::text) AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',now()) AS logical_now
  FROM eligible e CROSS JOIN LATERAL (
   SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit
   FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company() AND b.station_id=target
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))
  ) bindings
  WHERE NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
   to_timestamp(e.observed_at_ms/1000.0))
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN unit_count=1 AND only_unit=selected_unit::text THEN 'EXPLICIT_POINT_BINDING'
   WHEN unit_count=0 AND imported IS NOT NULL AND imported->'original_identity'=identity
    AND imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity::text,'UTF8'),'sha256'),'hex')
    AND e.observed_at_ms<=extract(epoch FROM (imported->>'cutoff_at')::timestamptz)*1000
   THEN 'LEGACY_CONFIRMED' END AS basis
  FROM evidence e
  WHERE (logical_then IS NULL OR logical_then->>'resolution_state'='RESOLVED'
    AND logical_then->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR e.auth_status='ACTIVE' AND current_node=archived_node
    AND current_station=archived_station AND reported_revision=revision AND reported_hash=config_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true'
    AND logical_now->>'resolution_state'='RESOLVED' AND logical_now->>'unit_id'=selected_unit::text
    AND logical_now->>'current_gateway_id'=e.gateway_id::text)
 ), legacy AS (
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
   jsonb_build_object('managed',false,'resolution_state','RESOLVED','unit_id',selected_unit,
    'business_station_id',target,'basis',basis,'is_current',latest_only,
    'manifest_id',CASE WHEN basis='LEGACY_CONFIRMED' THEN imported->'manifest_id' END,
    'control_eligible',false) AS provenance,
   jsonb_build_object('gateway_id',e.gateway_id,'gateway_code',e.gateway_code,
    'gateway_name',CASE WHEN latest_only THEN e.gateway_code ELSE '历史盒子' END,
    'channel_id',e.c->>'channel_id','asset_id',e.d->>'asset_id','point_id',e.d->>'point_id',
    'metric_code',CASE WHEN e.o->>'metric_code' ~ '^[1-9][0-9]{4}$' THEN (e.o->>'metric_code')::integer END,
    'unit',e.o->>'unit','config_revision',e.revision,
    'binding_revision',CASE WHEN e.c->>'binding_revision' ~ '^[1-9][0-9]{0,17}$' THEN (e.c->>'binding_revision')::bigint END,
    'point_name',NULL,'bus_id',e.d->>'bus_id') AS channel
  FROM attributed e WHERE basis IS NOT NULL
 )
 SELECT r.* FROM managed r
 UNION ALL
 SELECT r.* FROM legacy r WHERE NOT latest_only OR NOT EXISTS(
  SELECT 1 FROM legacy n WHERE n.channel->>'gateway_id'=r.channel->>'gateway_id'
   AND n.channel->>'channel_id'=r.channel->>'channel_id'
   AND (n.observed_at_ms,n.event_id)>(r.observed_at_ms,r.event_id));
END $$;
ALTER FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC,huahai_farm_runtime;

CREATE FUNCTION farm.screen_pond_telemetry(selected_unit uuid,selected_metric integer,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,
 selected_point uuid DEFAULT NULL,selected_physical uuid DEFAULT NULL,selected_asset text DEFAULT NULL,
 selected_buckets integer DEFAULT 48,selected_output_unit text DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;identity_count integer;result jsonb;row_count integer;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_asset IS NOT NULL AND length(selected_asset) NOT BETWEEN 1 AND 128)
  OR (selected_output_unit IS NOT NULL AND length(selected_output_unit)>64) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit AND organization_id=farm.company();
 WITH rows AS MATERIALIZED (
  SELECT r.* FROM farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,latest_only,
   selected_gateway,selected_channel,selected_metric) r
  WHERE (selected_point IS NULL OR r.channel->>'point_id'=selected_point::text)
   AND (selected_physical IS NULL OR r.provenance->>'physical_asset_id'=selected_physical::text)
   AND (selected_asset IS NULL OR r.channel->>'asset_id'=selected_asset)
   AND (selected_output_unit IS NULL OR coalesce(r.channel->>'unit','')=selected_output_unit)
 ), identities AS (
  SELECT DISTINCT r.channel->>'gateway_id',r.channel->>'channel_id',r.channel->>'point_id',
   r.channel->>'metric_code',r.provenance->>'physical_asset_id',r.channel->>'asset_id',r.channel->>'unit'
  FROM rows r
 ), chosen AS (
  SELECT r.* FROM rows r WHERE latest_only
  UNION ALL
  SELECT sampled.* FROM (
   SELECT DISTINCT ON(floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms))) r.*
   FROM rows r WHERE NOT latest_only
   ORDER BY floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms)),
    r.observed_at_ms DESC,r.event_id DESC
  ) sampled
 ), projected AS (
  SELECT farm.collection_telemetry_item(target,to_jsonb(r)) ||
   jsonb_build_object('collection_provenance',r.provenance,'unit_id',selected_unit,
    'physical_asset_id',r.provenance->'physical_asset_id','read_only',true) AS item,
   r.observed_at_ms,r.event_id FROM chosen r
 )
 SELECT (SELECT count(*) FROM identities),count(*),
  coalesce(jsonb_agg(item ORDER BY observed_at_ms,event_id),'[]'::jsonb)
 INTO identity_count,row_count,result FROM projected;
 IF NOT latest_only AND identity_count>1 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED'; END IF;
 IF row_count>10000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN result;
END $$;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text) TO huahai_farm_runtime;

CREATE FUNCTION farm.screen_pond_history_channels(selected_unit uuid,since_ms bigint,until_ms bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;row_count integer;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH rows AS MATERIALIZED (
  SELECT r.* FROM farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,false) r
 ), identities AS (
  SELECT r.channel->>'gateway_id' AS gateway_id,r.channel->>'channel_id' AS channel_id,
   r.channel->>'point_id' AS point_id,(r.channel->>'metric_code')::integer AS metric_code,
   r.channel->>'unit' AS unit,r.provenance->>'physical_asset_id' AS physical_asset_id,
   r.channel->>'asset_id' AS asset_id,min(r.observed_at_ms) AS first_ms,max(r.observed_at_ms) AS last_ms,
   jsonb_agg(DISTINCT r.frozen->>'source_type') AS source_types
  FROM rows r GROUP BY r.channel->>'gateway_id',r.channel->>'channel_id',r.channel->>'point_id',
   r.channel->>'metric_code',r.channel->>'unit',r.provenance->>'physical_asset_id',r.channel->>'asset_id'
 ), labeled AS (
  SELECT jsonb_build_object('gateway_id',i.gateway_id,'channel_id',i.channel_id,'point_id',i.point_id,
   'metric_code',i.metric_code,'unit',i.unit,'name',coalesce(m.name,'指标待核对'),
   'point_name',NULL,'physical_asset_id',i.physical_asset_id,'asset_id',i.asset_id,
   'first_observed_at',to_timestamp(i.first_ms/1000.0),'last_observed_at',to_timestamp(i.last_ms/1000.0),
   'source_types',i.source_types,'read_only',true) AS item
  FROM identities i LEFT JOIN iot.metric_definitions m ON m.code=i.metric_code
 ) SELECT count(*),coalesce(jsonb_agg(item ORDER BY item->>'gateway_id',item->>'channel_id',item->>'point_id',
  item->>'physical_asset_id',item->>'asset_id',item->>'unit'),'[]'::jsonb) INTO row_count,result FROM labeled;
 IF row_count>1000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN result;
END $$;
ALTER FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint) TO huahai_farm_runtime;

ALTER FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer) SET jit=off;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text) SET jit=off;
ALTER FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_history_channels(uuid,bigint,bigint) SET jit=off;

-- 旧协议只有原始观测身份，独立展示历史，不捏造V2通道或现场安装证明。
GRANT SELECT ON iot.observation_events,iot.ingest_messages TO huahai_farm_iot_read_owner;
CREATE POLICY screen_legacy_observations ON iot.observation_events FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY screen_legacy_ingest ON iot.ingest_messages FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE FUNCTION farm.screen_pond_legacy_observations(selected_unit uuid,since_ms bigint,until_ms bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;row_count integer;target uuid;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF since_ms IS NULL OR until_ms IS NULL OR since_ms<0 OR until_ms>4102444800000
  OR since_ms>=until_ms OR until_ms-since_ms>2678400000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit AND organization_id=farm.company();
 WITH eligible AS MATERIALIZED (
  SELECT e.*,i.gateway_id,i.received_at,i.raw_json,
   jsonb_build_object('schema_version',1,'kind','LEGACY_OBSERVATION','observation',to_jsonb(e),'ingest',to_jsonb(i)) AS identity,
   farm.legacy_pond_target(selected_unit,'LEGACY_OBSERVATION',e.event_id::text) AS imported
  FROM iot.observation_events e JOIN iot.ingest_messages i ON i.message_id=e.ingest_message_id
  JOIN iot.stations s ON s.station_id=e.station_id AND s.organization_id=farm.company()
  WHERE e.station_id=target AND i.status='PROCESSED' AND i.processed_at IS NOT NULL
   AND e.observed_at>=to_timestamp(since_ms/1000.0) AND e.observed_at<to_timestamp(until_ms/1000.0)
   AND e.metadata->>'unit_id' IS NULL AND e.metadata->>'point_id' IS NULL
   AND NOT EXISTS(SELECT 1 FROM farm.batch_profiles bs WHERE bs.batch_id=e.batch_id)
 ), accepted AS (
  SELECT e.* FROM eligible e WHERE imported->'original_identity'=identity
   AND imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity::text,'UTF8'),'sha256'),'hex')
   AND e.observed_at<=(imported->>'cutoff_at')::timestamptz
   AND e.created_at<=(imported->>'cutoff_at')::timestamptz
 ), labeled AS (
  SELECT jsonb_build_object('event_id',e.event_id,'gateway_id',e.gateway_id,
   'sensor_id',coalesce(e.metadata->>'sensor_id',e.raw_json->>'sensor_id'),
   'metric_code',e.metric_code,'value_text',e.value_text,'observed_at',e.observed_at,
   'received_at',e.received_at,'source_type',e.source_type,'quality',e.quality,
   'unit',coalesce(e.metadata->>'unit',e.raw_json->>'unit'),
   'unit_id',selected_unit,'station_id',target,'organization_id',farm.company(),
   'attribution_basis','LEGACY_CONFIRMED','manifest_id',e.imported->'manifest_id',
   'historical_only',true,'control_eligible',false,'read_only',true) AS item,e.observed_at,e.event_id
  FROM accepted e
 ) SELECT count(*),coalesce(jsonb_agg(item ORDER BY observed_at DESC,event_id),'[]'::jsonb) INTO row_count,result FROM labeled;
 IF row_count>1000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN result;
END $$;
ALTER FUNCTION farm.screen_pond_legacy_observations(uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_legacy_observations(uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_pond_legacy_observations(uuid,bigint,bigint) TO huahai_farm_runtime;
ALTER FUNCTION farm.screen_pond_legacy_observations(uuid,bigint,bigint) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_legacy_observations(uuid,bigint,bigint) SET jit=off;
COMMIT;
