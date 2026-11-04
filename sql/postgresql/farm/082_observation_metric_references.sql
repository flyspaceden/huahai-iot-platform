-- 读取接收时冻结的指标版本；不重算、回填或改写任何采样事实。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION iot.runtime_metric_reference(frozen jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN frozen ? 'metric_version_id' THEN jsonb_build_object(
  'metric_code',frozen->'metric_code','metric_version_id',frozen->'metric_version_id',
  'metric_version',frozen->'metric_version','catalog_hash',frozen->'catalog_hash',
  'metric_semantic_hash',frozen->'metric_semantic_hash','metric_name',frozen->'metric_name',
  'metric_unit',frozen->'metric_unit','metric_source_family',frozen->'metric_source_family',
  'rule_sources',frozen->'rule_sources') ELSE NULL END
$$;
REVOKE ALL ON FUNCTION iot.runtime_metric_reference(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.runtime_metric_reference(jsonb) TO huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION farm.overview_iot_pre_collection_066(selected_units uuid[],selected_stations uuid[],selected_metrics integer[])
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE readings jsonb; warnings jsonb;
BEGIN
 IF selected_units IS NULL OR selected_stations IS NULL OR selected_metrics IS NULL
 OR cardinality(selected_units)>10000 OR cardinality(selected_stations)>10000 OR cardinality(selected_metrics)>12
 OR EXISTS(SELECT 1 FROM unnest(selected_units) x WHERE NOT farm.can_read_unit(x))
 OR EXISTS(SELECT 1 FROM unnest(selected_stations) x WHERE NOT EXISTS(
  SELECT 1 FROM iot.stations st JOIN farm.company_memberships m ON m.organization_id=st.organization_id
  WHERE st.station_id=x AND st.organization_id=farm.company() AND m.user_id=farm.actor() AND m.status='ACTIVE'
  AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
   WHERE s.membership_id=m.membership_id AND s.station_id=x AND s.valid_from<=now()
   AND (s.valid_until IS NULL OR s.valid_until>now()))))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 WITH bound AS (
  SELECT DISTINCT b.unit_id,b.station_id,b.point_id,p.name point_name FROM farm.unit_point_bindings b
  JOIN iot.measurement_points p ON p.point_id=b.point_id AND p.station_id=b.station_id
  WHERE b.organization_id=farm.company() AND b.unit_id=ANY(selected_units)
  AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())
 ), expected AS (
  SELECT b.*,g.gateway_id,g.gateway_code,d->>'asset_id' asset_id,c->>'channel_id' channel_id,
   (o->>'metric_code')::integer metric_code,o->>'unit' unit,v.revision,v.payload_hash,
   c->>'binding_revision' binding_revision,g.auth_status,cs.reported_revision,cs.reported_hash
  FROM bound b JOIN iot.gateways g ON g.station_id=b.station_id
  JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision AND v.station_id=b.station_id AND v.node_id=g.node_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d->'template'->'outputs') o
  WHERE d->>'point_id'=b.point_id::text AND d->>'enabled'='true' AND c->>'enabled'='true'
  AND o->>'channel_key'=c->>'channel_key' AND (o->>'metric_code')::integer=ANY(selected_metrics)
 ), chosen AS (
  SELECT x.*,e.event_id,e.observed_at_ms,e.received_at,e.frozen FROM expected x
  LEFT JOIN iot.channel_public_latest pl ON pl.gateway_id=x.gateway_id AND pl.station_id=x.station_id AND pl.channel_id=x.channel_id AND pl.config_revision=x.revision
  LEFT JOIN iot.channel_ingest e ON e.event_id=pl.event_id AND e.station_id=x.station_id AND e.gateway_id=x.gateway_id AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.frozen->>'config_revision'=x.revision::text AND e.frozen->>'asset_id'=x.asset_id
   AND e.frozen->>'point_id'=x.point_id::text AND e.frozen->>'channel_id'=x.channel_id
   AND e.frozen->>'binding_revision'=x.binding_revision AND e.frozen->>'metric_code'=x.metric_code::text
   AND e.frozen->>'unit'=x.unit AND x.auth_status='ACTIVE' AND x.reported_hash=x.payload_hash
   AND EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=x.unit_id AND b.point_id=x.point_id
    AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('unit_id',unit_id,'station_id',station_id,'point_id',point_id,
  'point_name',point_name,'gateway_id',gateway_id,'gateway_name',gateway_code,'channel_id',channel_id,
  'metric_code',metric_code,'unit',unit,'observed_at',to_timestamp(observed_at_ms/1000.0),
  'received_at',received_at,'metric_binding',iot.runtime_metric_reference(frozen),'value_text',frozen->>'value','quality',frozen->>'quality',
  'calibration_state',frozen->>'calibration_state','source_type',frozen->>'source_type')),'[]'::jsonb)
 INTO readings FROM (SELECT DISTINCT ON(unit_id,gateway_id,channel_id) * FROM chosen
 ORDER BY unit_id,gateway_id,channel_id,observed_at_ms DESC NULLS LAST LIMIT 100001) x;
 IF jsonb_array_length(readings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 WITH selected AS (
  SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   ARRAY(SELECT DISTINCT u.unit_id FROM farm.production_units u WHERE u.unit_id=ANY(selected_units)
    AND u.station_id=a.station_id AND (a.evidence->>'unit_id'=u.unit_id::text OR EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=u.unit_id AND b.point_id::text=a.evidence->>'point_id'
      AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at)))) unit_ids
  FROM iot.alerts a JOIN iot.stations st ON st.station_id=a.station_id
  WHERE st.organization_id=farm.company() AND a.status IN ('OPEN','ACKNOWLEDGED')
 ) SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.triggered_at DESC,x.alert_id),'[]'::jsonb)
 INTO warnings FROM (SELECT * FROM selected WHERE cardinality(unit_ids)>0 OR station_id=ANY(selected_stations)
 ORDER BY triggered_at DESC,alert_id LIMIT 100001) x;
 IF jsonb_array_length(warnings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 RETURN jsonb_build_object('readings',readings,'alerts',warnings);
END $$;

CREATE OR REPLACE FUNCTION farm.overview_iot(selected_units uuid[],selected_stations uuid[],selected_metrics integer[]) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE previous jsonb;readings jsonb;warnings jsonb;
BEGIN
 -- 先执行原完整公司/基地/塘范围验证。
 previous:=farm.overview_iot_pre_collection_066(selected_units,selected_stations,selected_metrics);
 SELECT coalesce(jsonb_agg(x),'[]') INTO readings FROM jsonb_array_elements(previous->'readings') x
 WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id',x->>'point_id');
 WITH eligible_units AS MATERIALIZED (
  SELECT unit_id,station_id FROM farm.production_units
  WHERE organization_id=farm.company() AND unit_id=ANY(selected_units)
 ), channels AS (
  SELECT u.unit_id,u.station_id,c FROM eligible_units u
  CROSS JOIN LATERAL jsonb_array_elements(farm.collection_current_channels(u.station_id)) c
  WHERE u.unit_id=ANY(selected_units) AND c#>>'{collection_provenance,unit_id}'=u.unit_id::text
   AND (c->>'metric_code')::integer=ANY(selected_metrics)
 ), expected AS (
  SELECT x.*,r.frozen,r.observed_at_ms,r.received_at FROM channels x LEFT JOIN LATERAL(
   SELECT * FROM farm.collection_channel_rows(x.station_id,x.unit_id,NULL,NULL,true,(x.c->>'gateway_id')::uuid,x.c->>'channel_id') LIMIT 1
  ) r ON true
 ) SELECT readings||coalesce(jsonb_agg(c||jsonb_build_object('unit_id',unit_id,'station_id',station_id,
  'observed_at',to_timestamp(observed_at_ms/1000.0),'received_at',received_at,'value_text',frozen->>'value',
  'metric_binding',iot.runtime_metric_reference(frozen),
  'quality',frozen->>'quality','calibration_state',frozen->>'calibration_state','source_type',frozen->>'source_type')),'[]') INTO readings FROM expected;
 WITH eligible_alerts AS MATERIALIZED (
  SELECT a.* FROM iot.alerts a
  JOIN iot.stations st ON st.station_id=a.station_id AND st.organization_id=farm.company()
  WHERE a.status IN ('OPEN','ACKNOWLEDGED')
 ), candidates AS MATERIALIZED (
  SELECT a.*,farm.collection_evidence_target(a.evidence) attribution FROM eligible_alerts a
 ), matched AS (
  SELECT a.alert_id,CASE WHEN a.attribution->>'managed'='true' THEN (a.attribution->>'business_station_id')::uuid ELSE a.station_id END station_id,
   a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   ARRAY(SELECT u.unit_id FROM farm.production_units u WHERE u.unit_id=ANY(selected_units) AND (
    a.attribution->>'managed'='true' AND a.attribution->>'resolution_state'='RESOLVED' AND a.attribution->>'unit_id'=u.unit_id::text
    OR a.attribution->>'managed'='false' AND u.station_id=a.station_id AND (a.evidence->>'unit_id'=u.unit_id::text
     OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=u.unit_id AND b.point_id::text=a.evidence->>'point_id'
      AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at))))) unit_ids
  FROM candidates a WHERE a.attribution->>'managed'='false' OR a.attribution->>'resolution_state'='RESOLVED'
 ) SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.triggered_at DESC,x.alert_id),'[]') INTO warnings
 FROM (SELECT * FROM matched WHERE cardinality(unit_ids)>0 OR station_id=ANY(selected_stations) ORDER BY triggered_at DESC,alert_id LIMIT 100001) x;
 IF jsonb_array_length(readings)>100000 OR jsonb_array_length(warnings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 RETURN jsonb_build_object('readings',readings,'alerts',warnings);
END $$;

CREATE OR REPLACE FUNCTION farm.pond_alert_observations(selected_unit uuid,after_stored_at timestamptz,
 page_size integer DEFAULT 200) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;target uuid;
BEGIN
 IF selected_unit IS NULL OR after_stored_at IS NULL OR page_size IS NULL
 OR page_size NOT BETWEEN 1 AND 1000 OR NOT farm.can_read_unit(selected_unit) THEN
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
  AND e.stored_at IS NOT NULL AND e.stored_at>=after_stored_at
  AND NOT EXISTS(SELECT 1 FROM farm.pond_alert_consumed_observations seen
   WHERE seen.organization_id=farm.company() AND seen.unit_id=selected_unit AND seen.event_id=e.event_id)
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
    AND CASE WHEN managed THEN attribution->>'is_current'='true' ELSE EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
      AND b.unit_id=selected_unit AND b.point_id::text=d->>'point_id'
      AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())) END) AS is_current
  FROM attributed e WHERE
   (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=target::text AND attribution->>'unit_id'=selected_unit::text)
   OR (NOT managed AND archived_station=target AND EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
     AND b.unit_id=selected_unit AND b.station_id=target AND b.point_id::text=d->>'point_id'
     AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
     AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))))
  ORDER BY e.event_id
 ), chosen AS (
  SELECT * FROM matched ORDER BY stored_at,event_id LIMIT page_size+1
 ), payload AS (
  SELECT jsonb_build_object('event_id',event_id,'stored_at',stored_at,
   'unit_id',selected_unit,'station_id',target,'gateway_id',gateway_id,
   'point_id',d->>'point_id','asset_id',d->>'asset_id','channel_id',c->>'channel_id',
   'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
   'metric_binding',iot.runtime_metric_reference(frozen),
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
COMMIT;
