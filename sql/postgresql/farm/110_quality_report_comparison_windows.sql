-- 同塘前后两窗的窄能力；候选未应用，不回填旧报告或改写源事实。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.quality_reports ADD COLUMN comparison_key text;
ALTER TABLE farm.quality_reports ADD COLUMN comparison_spec jsonb;
CREATE FUNCTION farm.quality_report_comparison_spec_valid(spec jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
DECLARE selector jsonb;name text;mode text;lower_ts timestamptz;upper_ts timestamptz;
 lower_day date;upper_day date;zone text;
BEGIN
 IF spec IS NULL OR jsonb_typeof(spec) IS DISTINCT FROM 'object' OR octet_length(spec::text)>8192
  OR (SELECT count(*) FROM jsonb_object_keys(spec))<>7
  OR NOT spec ?& ARRAY['version','time_from','time_to','time_zone','date_from','date_to','selector']
  OR spec->'version' IS DISTINCT FROM '1'::jsonb THEN RETURN false; END IF;
 FOREACH name IN ARRAY ARRAY['time_from','time_to','time_zone','date_from','date_to'] LOOP
  IF jsonb_typeof(spec->name) IS DISTINCT FROM 'string' OR length(spec->>name) NOT BETWEEN 1 AND 200 THEN
   RETURN false; END IF;
 END LOOP;
 IF spec->>'time_from' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T.*(Z|[+-][0-9]{2}:[0-9]{2})$'
  OR spec->>'time_to' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T.*(Z|[+-][0-9]{2}:[0-9]{2})$'
  OR spec->>'date_from' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
  OR spec->>'date_to' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN RETURN false; END IF;
 selector:=spec->'selector';mode:=selector->>'mode';
 IF jsonb_typeof(selector) IS DISTINCT FROM 'object' OR mode IS NULL
  OR mode NOT IN('PREVIOUS_EQUAL_DAYS','CUSTOM') OR EXISTS(SELECT 1 FROM jsonb_object_keys(selector) k
   WHERE k NOT IN('mode','date_from','date_to')) THEN RETURN false; END IF;
 IF mode='CUSTOM' AND (selector->>'date_from' IS DISTINCT FROM spec->>'date_from'
  OR selector->>'date_to' IS DISTINCT FROM spec->>'date_to') THEN RETURN false; END IF;
 IF mode='PREVIOUS_EQUAL_DAYS' AND (selector->>'date_from' IS NOT NULL OR selector->>'date_to' IS NOT NULL)
  THEN RETURN false; END IF;
 lower_ts:=(spec->>'time_from')::timestamptz;upper_ts:=(spec->>'time_to')::timestamptz;
 lower_day:=(spec->>'date_from')::date;upper_day:=(spec->>'date_to')::date;zone:=spec->>'time_zone';
 RETURN lower_ts<upper_ts AND extract(epoch FROM lower_ts)>=0
  AND extract(epoch FROM upper_ts)<=4102444800 AND lower_day<=upper_day
  AND (lower_ts AT TIME ZONE zone)::date=lower_day
  AND (((upper_ts-interval '1 microsecond') AT TIME ZONE zone)::date=upper_day
   OR (upper_ts AT TIME ZONE zone)=upper_day::timestamp);
 EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow OR invalid_parameter_value
  THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION farm.quality_report_comparison_spec_valid(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.quality_report_comparison_spec_valid(jsonb)
 TO huahai_farm_runtime,huahai_farm_iot_read_owner;
ALTER TABLE farm.quality_reports ADD CONSTRAINT comparison_fields_together CHECK(
 (comparison_key IS NULL AND comparison_spec IS NULL) OR
 (comparison_key IS NOT NULL AND comparison_key ~ '^[0-9a-f]{64}$'
  AND comparison_spec IS NOT NULL AND farm.quality_report_comparison_spec_valid(comparison_spec)));
ALTER TABLE farm.quality_reports ADD CONSTRAINT comparison_same_single_pond CHECK(
 comparison_spec IS NULL OR (report_type='POND_PERIOD' AND cardinality(unit_ids)=1 AND unit_ids[1] IS NOT NULL AND unit_id=unit_ids[1]
 AND comparison_spec->>'time_zone'=time_zone));
DROP INDEX farm.quality_report_pond_key;
CREATE UNIQUE INDEX quality_report_pond_key ON farm.quality_reports
 (organization_id,unit_id,date_from,date_to,time_zone) WHERE report_type='POND_PERIOD' AND comparison_key IS NULL;
CREATE UNIQUE INDEX quality_report_pond_comparison_key ON farm.quality_reports
 (organization_id,unit_id,date_from,date_to,time_zone,comparison_key)
 WHERE report_type='POND_PERIOD' AND comparison_key IS NOT NULL;

CREATE FUNCTION farm.quality_report_window_bounds(selected_job uuid,selected_token uuid,selected_window text)
RETURNS TABLE(time_from timestamptz,time_to timestamptz,time_zone text,unit_ids uuid[],data_cutoff_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE report_row farm.quality_reports%ROWTYPE;cutoff timestamptz;
BEGIN
 IF selected_window IS NULL OR selected_window NOT IN('CURRENT','REFERENCE') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT r.* INTO report_row
 FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
 SELECT j.data_cutoff_at INTO cutoff FROM farm.quality_report_jobs j
 WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token;
 IF cutoff IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
 IF selected_window='CURRENT' THEN
  RETURN QUERY SELECT report_row.time_from,report_row.time_to,report_row.time_zone,report_row.unit_ids,cutoff;
 ELSE
  IF report_row.comparison_key IS NULL OR report_row.comparison_spec IS NULL
   OR report_row.report_type<>'POND_PERIOD' OR cardinality(report_row.unit_ids)<>1
   OR NOT farm.quality_report_comparison_spec_valid(report_row.comparison_spec)
   OR report_row.comparison_spec->>'time_zone'<>report_row.time_zone
   OR (report_row.comparison_spec->>'time_to')::timestamptz>cutoff THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN QUERY SELECT (report_row.comparison_spec->>'time_from')::timestamptz,
   (report_row.comparison_spec->>'time_to')::timestamptz,report_row.time_zone,report_row.unit_ids,cutoff;
 END IF;
END $$;
ALTER FUNCTION farm.quality_report_window_bounds(uuid,uuid,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_window_bounds(uuid,uuid,text) FROM PUBLIC,huahai_farm_runtime;

CREATE FUNCTION farm.quality_report_range_allowed(selected_job uuid,selected_token uuid,selected_unit uuid,
 since_ms bigint,until_ms bigint) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE report_row farm.quality_reports%ROWTYPE;cutoff timestamptz;
BEGIN
 IF selected_unit IS NULL OR since_ms IS NULL OR until_ms IS NULL OR since_ms>=until_ms THEN RETURN false; END IF;
 SELECT r.* INTO report_row
 FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation;
 IF NOT FOUND OR NOT coalesce(selected_unit=ANY(report_row.unit_ids),false) THEN RETURN false; END IF;
 SELECT j.data_cutoff_at INTO cutoff FROM farm.quality_report_jobs j
 WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token;
 IF cutoff IS NULL THEN RETURN false; END IF;
 -- 一次读取必须完整落在其中一窗，绝不是两窗最小/最大边界的并集。
 IF since_ms>=ceil(extract(epoch FROM report_row.time_from)*1000)::bigint
  AND until_ms<=ceil(extract(epoch FROM report_row.time_to)*1000)::bigint THEN RETURN true; END IF;
 IF report_row.comparison_key IS NULL OR report_row.comparison_spec IS NULL
  OR report_row.report_type<>'POND_PERIOD' OR cardinality(report_row.unit_ids)<>1
  OR NOT farm.quality_report_comparison_spec_valid(report_row.comparison_spec)
  OR report_row.comparison_spec->>'time_zone'<>report_row.time_zone
  OR (report_row.comparison_spec->>'time_to')::timestamptz>cutoff THEN RETURN false; END IF;
 RETURN since_ms>=ceil(extract(epoch FROM (report_row.comparison_spec->>'time_from')::timestamptz)*1000)::bigint
  AND until_ms<=ceil(extract(epoch FROM (report_row.comparison_spec->>'time_to')::timestamptz)*1000)::bigint;
END $$;
ALTER FUNCTION farm.quality_report_range_allowed(uuid,uuid,uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_range_allowed(uuid,uuid,uuid,bigint,bigint) FROM PUBLIC,huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.quality_report_channel_rows(selected_job uuid,selected_token uuid,selected_unit uuid,since_ms bigint,until_ms bigint)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;latest_only boolean:=false;selected_gateway uuid:=NULL;selected_channel text:=NULL;selected_metric integer:=NULL;
BEGIN
 IF NOT farm.quality_report_range_allowed(selected_job,selected_token,selected_unit,since_ms,until_ms) THEN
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
  SELECT r.event_id,r.observed_at_ms,r.received_at,
   r.frozen||jsonb_build_object('data_truth',e.frozen->'data_truth','test_only',e.frozen->'test_only') AS frozen,
   r.provenance,r.channel FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric) r
  JOIN iot.channel_ingest e ON e.event_id=r.event_id
  WHERE r.received_at<=(SELECT data_cutoff_at FROM farm.quality_report_jobs WHERE organization_id=farm.company() AND job_id=selected_job)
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
  AND e.received_at<=(SELECT data_cutoff_at FROM farm.quality_report_jobs WHERE organization_id=farm.company() AND job_id=selected_job)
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


CREATE OR REPLACE FUNCTION farm.quality_report_weather_rows(
 selected_job uuid,selected_token uuid,selected_station uuid,selected_version bigint,
 since_ms bigint,until_ms bigint)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,
 frozen jsonb,provenance jsonb,source_context jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE cutoff timestamptz;report_start timestamptz;report_end timestamptz;
 points uuid[];report_units uuid[];source_start timestamptz;source_end timestamptz;
BEGIN
 SELECT j.data_cutoff_at,r.time_from,r.time_to,r.unit_ids INTO cutoff,report_start,report_end,report_units
 FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation
 AND EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=j.organization_id
  AND u.unit_id=ANY(r.unit_ids) AND u.station_id=selected_station);
 IF NOT FOUND OR cutoff IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_version IS NULL OR selected_version<1 OR since_ms IS NULL OR until_ms IS NULL
 OR since_ms<0 OR until_ms>4102444800000 OR since_ms>=until_ms OR until_ms-since_ms>2678400000
 OR NOT EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=farm.company()
  AND u.unit_id=ANY(report_units) AND u.station_id=selected_station
  AND farm.quality_report_range_allowed(selected_job,selected_token,u.unit_id,since_ms,until_ms)) THEN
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

CREATE FUNCTION farm.quality_report_window_context(target_job uuid,token uuid,selected_window text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE result jsonb;old_job text;old_lease text;cutoff timestamptz;
 report_row farm.quality_reports%ROWTYPE;points jsonb;stages jsonb;baselines jsonb;protection jsonb;standards jsonb;
BEGIN
 SELECT r.* INTO report_row FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=target_job AND j.lease_token=token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
 SELECT data_cutoff_at INTO cutoff FROM farm.quality_report_jobs WHERE organization_id=farm.company() AND job_id=target_job;
 IF cutoff IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
 SELECT b.time_from,b.time_to INTO report_row.time_from,report_row.time_to
 FROM farm.quality_report_window_bounds(target_job,token,selected_window) b;
 old_job:=current_setting('farm.report_job_id',true);old_lease:=current_setting('farm.report_lease',true);
 PERFORM set_config('farm.report_job_id',target_job::text,true),set_config('farm.report_lease',token::text,true);
 WITH eligible AS MATERIALIZED (
 SELECT v.* FROM farm.alert_point_profile_versions v JOIN farm.alert_point_profile_changes c
 ON c.organization_id=v.organization_id AND c.unit_id=v.unit_id AND c.point_id=v.point_id
 AND c.change_id=v.change_id AND c.current_version=v.version
 WHERE v.organization_id=farm.company() AND v.unit_id=ANY(report_row.unit_ids)
 AND v.actual_at<report_row.time_to AND v.recorded_at<=cutoff AND v.operation<>'VOID')
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.actual_at,v.change_id),'[]') INTO points
 FROM eligible v WHERE v.actual_at>=report_row.time_from
 OR NOT EXISTS(SELECT 1 FROM eligible newer WHERE newer.unit_id=v.unit_id AND newer.point_id=v.point_id
 AND newer.actual_at>v.actual_at AND newer.actual_at<report_row.time_from)
 OR (v.position_action='MOVE' AND NOT EXISTS(SELECT 1 FROM eligible newer
 WHERE newer.unit_id=v.unit_id AND newer.point_id=v.point_id AND newer.position_action='MOVE'
 AND newer.actual_at>v.actual_at AND newer.actual_at<report_row.time_from));
 WITH eligible AS MATERIALIZED (
 SELECT v.*,c.origin,c.source_record_id FROM farm.pond_source_stage_versions v
 JOIN farm.pond_source_stage_changes c USING(organization_id,change_id,unit_id,entry_id)
 JOIN farm.pond_species_alert_versions p ON p.organization_id=v.organization_id
 AND p.unit_id=v.unit_id AND p.version=v.protection_version
 LEFT JOIN farm.unit_cycles cy ON cy.organization_id=p.organization_id AND cy.cycle_id=p.cycle_id
 WHERE v.organization_id=farm.company() AND v.unit_id=ANY(report_row.unit_ids)
 AND v.version=c.current_version AND v.recorded_at<=cutoff AND v.lower_bound<report_row.time_to
 AND v.operation<>'VOID' AND (p.cycle_id IS NULL OR (cy.state<>'VOIDED' AND cy.opened_at<report_row.time_to
 AND (cy.closed_at IS NULL OR cy.closed_at>=report_row.time_from))))
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.lower_bound,v.change_id),'[]') INTO stages
 FROM eligible v WHERE v.upper_bound>=report_row.time_from
 OR NOT EXISTS(SELECT 1 FROM eligible newer WHERE newer.unit_id=v.unit_id AND newer.entry_id=v.entry_id
 AND newer.lower_bound>v.upper_bound AND newer.upper_bound<report_row.time_from);
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.baseline_id,v.version),'[]') INTO baselines
 FROM farm.alert_baseline_versions v WHERE v.organization_id=farm.company()
 AND v.unit_id=ANY(report_row.unit_ids) AND v.created_at<=cutoff
 AND v.valid_from<report_row.time_to AND v.valid_until>report_row.time_from;
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.unit_id,v.version),'[]') INTO protection
 FROM farm.pond_species_alert_versions v WHERE v.organization_id=farm.company()
 AND v.unit_id=ANY(report_row.unit_ids) AND v.changed_at<=cutoff
 AND (v.changed_at<report_row.time_to OR EXISTS(SELECT 1 FROM jsonb_array_elements(stages) e
 WHERE e->>'unit_id'=v.unit_id::text AND (e->>'protection_version')::bigint=v.version));
 SELECT coalesce(jsonb_agg(jsonb_build_object('version',v.version,'changed_at',v.changed_at,
 'revision_id',v.revision_id,'standards',chosen.items) ORDER BY v.version),'[]') INTO standards
 FROM farm.species_alert_standard_versions v
 CROSS JOIN LATERAL (SELECT jsonb_agg(item) AS items FROM jsonb_array_elements(v.standards) item
 WHERE EXISTS(SELECT 1 FROM jsonb_array_elements(stages) e WHERE e->>'standard_id'=item->>'standard_id')
 OR EXISTS(SELECT 1 FROM jsonb_array_elements(protection) pv CROSS JOIN LATERAL jsonb_array_elements(pv->'entries') e
 WHERE e->>'standard_id'=item->>'standard_id')) chosen
 WHERE v.organization_id=farm.company() AND v.changed_at<=cutoff AND v.changed_at<report_row.time_to
 AND chosen.items IS NOT NULL;
 result:=jsonb_build_object('point_changes',points,'stage_versions',stages,'baseline_versions',baselines,
 'protection_versions',protection,'species_standard_versions',standards);
 PERFORM set_config('farm.report_job_id',coalesce(old_job,''),true),set_config('farm.report_lease',coalesce(old_lease,''),true);
 RETURN result;
END $$;


ALTER FUNCTION farm.quality_report_window_context(uuid,uuid,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_window_context(uuid,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.quality_report_window_context(uuid,uuid,text) TO huahai_farm_runtime;
CREATE OR REPLACE FUNCTION farm.quality_report_point_context(target_job uuid,token uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT farm.quality_report_window_context(target_job,token,'CURRENT')
$$;
ALTER FUNCTION farm.quality_report_point_context(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)
 SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint) SET jit=off;

CREATE OR REPLACE FUNCTION farm.invalidate_quality_sample() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE company uuid;r record;old_company text;observed timestamptz;
BEGIN
 IF NEW.state<>'STORED' OR (TG_OP='UPDATE' AND OLD.state='STORED') THEN RETURN NEW; END IF;
 SELECT organization_id INTO company FROM iot.stations WHERE station_id=NEW.station_id;
 old_company:=current_setting('farm.organization_id',true);PERFORM set_config('farm.organization_id',company::text,true);
 observed:=to_timestamp(NEW.observed_at_ms/1000.0);
 FOR r IN SELECT report_id FROM farm.quality_reports WHERE organization_id=company AND
  ((observed>=time_from AND observed<time_to) OR
   (comparison_spec IS NOT NULL AND farm.quality_report_comparison_spec_valid(comparison_spec)
    AND observed>=(comparison_spec->>'time_from')::timestamptz
    AND observed<(comparison_spec->>'time_to')::timestamptz)) ORDER BY report_id LOOP
  PERFORM farm.queue_quality_report(r.report_id,'收到报告任一已选区间内的采样');
 END LOOP;
 PERFORM set_config('farm.organization_id',coalesce(old_company,''),true);RETURN NEW;
END $$;
ALTER FUNCTION farm.invalidate_quality_sample() OWNER TO huahai_farm_iot_read_owner;
COMMIT;
