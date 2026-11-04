-- 报告专属全量基地气象读；只新增窄RPC，不改旧试算/108或采集事实。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION farm.quality_report_weather_rows(
 selected_job uuid,selected_token uuid,selected_station uuid,selected_version bigint,
 since_ms bigint,until_ms bigint)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,
 frozen jsonb,provenance jsonb,source_context jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE cutoff timestamptz;report_start timestamptz;report_end timestamptz;
 points uuid[];source_start timestamptz;source_end timestamptz;
BEGIN
 SELECT j.data_cutoff_at,r.time_from,r.time_to INTO cutoff,report_start,report_end
 FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation
 AND EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=j.organization_id
  AND u.unit_id=ANY(r.unit_ids) AND u.station_id=selected_station);
 IF NOT FOUND OR cutoff IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_version IS NULL OR selected_version<1 OR since_ms IS NULL OR until_ms IS NULL
 OR since_ms<0 OR until_ms>4102444800000 OR since_ms>=until_ms OR until_ms-since_ms>2678400000
 OR since_ms<ceil(extract(epoch FROM report_start)*1000)::bigint
 OR until_ms>ceil(extract(epoch FROM report_end)*1000)::bigint THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT v.observed_point_ids,v.updated_at INTO points,source_start
 FROM farm.alert_weather_source_versions v WHERE v.organization_id=farm.company()
 AND v.station_id=selected_station AND v.version=selected_version AND v.updated_at<=cutoff;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT min(v.updated_at) INTO source_end FROM farm.alert_weather_source_versions v
 WHERE v.organization_id=farm.company() AND v.station_id=selected_station AND v.updated_at<=cutoff
 AND (v.updated_at,v.version)>(source_start,selected_version);
 source_end:=coalesce(source_end,'infinity'::timestamptz);
 IF cardinality(points)>30 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF coalesce(cardinality(points),0)=0 THEN RETURN; END IF;
 RETURN QUERY
 WITH approved_metrics AS MATERIALIZED (
  SELECT value AS definition FROM jsonb_array_elements(iot.runtime_metric_catalog())
 ), eligible AS MATERIALIZED (
  SELECT e.*,v.node_id AS archived_node,v.station_id AS archived_station,v.payload_hash AS config_digest,
   v.revision,d,c,o,metric.definition AS metric_definition,
   to_jsonb(business)->>'source_type' AS station_source_type,
   to_jsonb(business)->>'data_truth' AS station_data_truth,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=selected_station
   AND business.organization_id=technical.organization_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  JOIN approved_metrics metric ON metric.definition->>'code'=e.frozen->>'metric_code'
   AND metric.definition->>'unit'=e.frozen->>'unit'
   AND metric.definition->>'value_type' IN('NUMBER','INTEGER')
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE technical.organization_id=farm.company() AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.received_at<=cutoff AND e.stored_at<=cutoff
   AND e.observed_at_ms>=since_ms AND e.observed_at_ms<until_ms
   AND to_timestamp(e.observed_at_ms/1000.0)>=source_start
   AND to_timestamp(e.observed_at_ms/1000.0)<source_end
   AND e.frozen->>'point_id'=ANY(ARRAY(SELECT x::text FROM unnest(points) x))
   AND e.frozen->>'metric_code' ~ '^[1-9][0-9]{4}$'
   -- 15项既有环境指标按其固定物理含义共享；不把所有OTHER或水质放进基地环境。
   AND (e.frozen->>'metric_code'=ANY(ARRAY['41101','41102','41103','41104','41105','41107','41108',
     '41111','41112','41115','41116','41117','41118','41119','41120'])
    OR (e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
       unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
     AND iot.metric_execution_contract_valid(metric.definition->'metadata')
     AND metric.definition#>>'{metadata,execution_contract,source_family}'='WEATHER_OBSERVED'
     AND metric.definition#>>'{metadata,execution_contract,wire_schema}'='HH-MQTT-v2'
     AND metric.definition#>>'{metadata,execution_contract,decoder}'='MODBUS_RTU_NUMERIC_V1'
     AND e.frozen->>'metric_source_family'='WEATHER_OBSERVED'
     AND e.frozen->>'metric_version_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     AND e.frozen->>'metric_version' ~ '^[1-9][0-9]*$'
     AND jsonb_typeof(e.frozen->'rule_sources')='array'
     AND (e.frozen->'rule_sources') ? 'WEATHER_OBSERVED'))
   AND NOT e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
    unnest(iot.runtime_metric_source_codes('WATER')) x))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.config_digest::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer)
   ELSE jsonb_build_object('managed',false,'resolution_state','RESOLVED','basis','ARCHIVED_BASE_CONFIGURATION') END AS attribution
  FROM eligible e
 ), before_actual_history AS MATERIALIZED (
  -- 当前已经纳管不等于旧样本采集时已有实际移动历史；不凭技术base永久兜底。
  SELECT e.*,farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',
    to_timestamp(e.observed_at_ms/1000.0)) AS logical_then
  FROM attributed e WHERE e.managed AND e.attribution->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
   AND NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
    to_timestamp(e.observed_at_ms/1000.0))
 ), historical_proof AS MATERIALIZED (
  SELECT e.event_id,CASE
   WHEN e.logical_then->>'resolution_state'='RESOLVED'
    AND e.logical_then->>'station_id'=selected_station::text
    THEN e.logical_then||jsonb_build_object('business_station_id',selected_station)
   WHEN e.logical_then IS NULL AND NOT EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))
    THEN (SELECT jsonb_build_object('resolution_state','RESOLVED','business_station_id',selected_station,
      'basis','LEGACY_CONFIRMED','manifest_id',m.manifest_id,'manifest_hash',m.manifest_hash)
     FROM farm.legacy_pond_import_items i JOIN farm.legacy_pond_imports m USING(manifest_id)
     WHERE i.organization_id=farm.company() AND i.station_id=selected_station
      AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text AND m.recorded_at<=cutoff
      AND e.observed_at_ms<=extract(epoch FROM m.cutoff_at)*1000
      AND i.original_identity=farm.screen_pond_channel_identity(e.event_id)
      AND i.original_identity_hash=encode(public.digest(
       convert_to(i.original_identity::text,'UTF8'),'sha256'),'hex'))
   END AS proof
  FROM before_actual_history e
 ), matched AS (
  SELECT DISTINCT ON(e.event_id) e.*,coalesce(p.proof,e.attribution) AS proven
  FROM attributed e LEFT JOIN historical_proof p USING(event_id)
  WHERE (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=selected_station::text)
   OR (NOT managed AND archived_station=selected_station)
   OR p.proof->>'resolution_state'='RESOLVED'
  ORDER BY e.event_id
 )
 SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
  jsonb_build_object('managed',e.managed,'resolution_state','RESOLVED',
   'business_station_id',selected_station,'basis',e.proven->'basis',
   'deployment_period_id',e.proven->'deployment_period_id','deployment_version',e.proven->'deployment_version',
   'installation_period_id',e.proven->'installation_period_id','installation_version',e.proven->'installation_version',
   'effective_from',e.proven->'effective_from','effective_until',e.proven->'effective_until',
   'manifest_id',e.proven->'manifest_id','manifest_hash',e.proven->'manifest_hash',
   'physical_asset_id',e.proven->'physical_asset_id'),
  jsonb_build_object('station_id',selected_station,'source_version',selected_version,
   'metric_governance',jsonb_build_object('code',e.metric_definition->'code',
    'unit',e.metric_definition->'unit','value_type',e.metric_definition->'value_type',
    'version_id',e.metric_definition->'version_id','version_no',e.metric_definition->'version_no',
    'execution_contract',e.metric_definition#>'{metadata,execution_contract}'),
   'station_source_type_at_query',e.station_source_type,
   'station_data_truth_at_query',e.station_data_truth,'input_source','WEATHER_OBSERVED')
 FROM matched e ORDER BY e.observed_at_ms,e.event_id;
END $$;
ALTER FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)
 OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)
 TO huahai_farm_runtime;
ALTER FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)
 SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) SET jit=off;

-- 来源选择器只返回必要环境测点目录，不返回读数，不更改旧预警家族。
CREATE FUNCTION farm.environment_source_point_options(selected_station uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations org USING(organization_id)
  JOIN farm.company_memberships m ON m.organization_id=s.organization_id AND m.user_id=farm.actor()
  WHERE s.station_id=selected_station AND s.organization_id=farm.company() AND s.status='ACTIVE'
   AND org.status='ACTIVE' AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY'
    OR EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=s.organization_id
      AND u.station_id=selected_station AND farm.can_read_unit(u.unit_id)))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=farm.company()
  AND u.station_id=selected_station AND farm.can_read_unit(u.unit_id)) THEN RETURN '[]'::jsonb; END IF;
 WITH approved_metrics AS MATERIALIZED (
  SELECT value AS definition FROM jsonb_array_elements(iot.runtime_metric_catalog())
 ), eligible AS MATERIALIZED (
  SELECT e.*,v.revision,v.station_id AS archived_station,v.payload_hash AS config_digest,d,c,o,
   p.name,metric.definition,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_public_latest latest JOIN iot.channel_ingest e ON e.event_id=latest.event_id
  JOIN iot.stations technical ON technical.station_id=e.station_id AND technical.organization_id=farm.company()
  JOIN iot.gateways g ON g.gateway_id=e.gateway_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  JOIN approved_metrics metric ON metric.definition->>'code'=e.frozen->>'metric_code'
   AND metric.definition->>'unit'=e.frozen->>'unit' AND metric.definition->>'value_type' IN('NUMBER','INTEGER')
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  JOIN iot.measurement_points p ON p.point_id::text=d->>'point_id' AND p.station_id=v.station_id
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL AND g.auth_status='ACTIVE'
   AND g.node_id=v.node_id AND g.station_id=v.station_id
   AND cs.reported_revision=v.revision AND cs.reported_hash=v.payload_hash
   AND d->>'enabled'='true' AND c->>'enabled'='true'
   AND e.observed_at_ms>=extract(epoch FROM (now()-interval '7 days'))*1000
   AND e.observed_at_ms<=extract(epoch FROM now())*1000
   -- 15项既有环境指标按其固定物理含义共享；不把所有OTHER或水质放进基地环境。
   AND (e.frozen->>'metric_code'=ANY(ARRAY['41101','41102','41103','41104','41105','41107','41108',
     '41111','41112','41115','41116','41117','41118','41119','41120'])
    OR (e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
       unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
     AND iot.metric_execution_contract_valid(metric.definition->'metadata')
     AND metric.definition#>>'{metadata,execution_contract,source_family}'='WEATHER_OBSERVED'
     AND metric.definition#>>'{metadata,execution_contract,wire_schema}'='HH-MQTT-v2'
     AND metric.definition#>>'{metadata,execution_contract,decoder}'='MODBUS_RTU_NUMERIC_V1'
     AND e.frozen->>'metric_source_family'='WEATHER_OBSERVED'
     AND e.frozen->>'metric_version_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     AND e.frozen->>'metric_version' ~ '^[1-9][0-9]*$'
     AND jsonb_typeof(e.frozen->'rule_sources')='array'
     AND (e.frozen->'rule_sources') ? 'WEATHER_OBSERVED'))
   AND NOT e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
    unnest(iot.runtime_metric_source_codes('WATER')) x))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.config_digest::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer)
   ELSE NULL END AS attribution FROM eligible e
 ), points AS (
  SELECT (e.d->>'point_id')::uuid AS point_id,e.name,
   jsonb_agg(DISTINCT (e.o->>'metric_code')::integer ORDER BY (e.o->>'metric_code')::integer) AS metric_codes
  FROM attributed e WHERE (NOT e.managed AND e.archived_station=selected_station)
   OR (e.managed AND e.attribution->>'resolution_state'='RESOLVED'
    AND e.attribution->>'business_station_id'=selected_station::text AND e.attribution->>'is_current'='true')
  GROUP BY e.d->>'point_id',e.name
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',p.point_id,'name',p.name,
  'metric_codes',p.metric_codes) ORDER BY p.name,p.point_id),'[]'::jsonb) INTO result FROM points p;
 RETURN result;
END $$;
ALTER FUNCTION farm.environment_source_point_options(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.environment_source_point_options(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.environment_source_point_options(uuid) TO huahai_farm_runtime;
ALTER FUNCTION farm.environment_source_point_options(uuid) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.environment_source_point_options(uuid) SET jit=off;
COMMIT;
