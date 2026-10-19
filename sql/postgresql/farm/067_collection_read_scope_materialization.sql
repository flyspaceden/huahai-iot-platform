-- 在调用租户严格解析器之前物化合格来源；不改归属、原始数据、IAM或读口授权。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ BEGIN
 IF to_regprocedure('farm.collection_current_channels(uuid)') IS NULL
  OR to_regprocedure('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)') IS NULL
  OR to_regprocedure('farm.overview_iot(uuid[],uuid[],integer[])') IS NULL THEN
  RAISE EXCEPTION '067 requires collection read functions from 066';
 END IF;
END $$;

-- MATERIALIZED是执行边界；不能把resolver和公司谓词放在可重排的同一层。
CREATE OR REPLACE FUNCTION farm.collection_channel_rows(target uuid,selected_unit uuid,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,selected_metric integer DEFAULT NULL)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH eligible AS MATERIALIZED (
  SELECT e.*,g.node_id AS current_node,g.station_id AS current_technical_station,g.auth_status,g.gateway_code,
   to_jsonb(g)->>'display_name' AS gateway_name,v.node_id AS archived_node,v.station_id AS archived_station,
   v.payload_hash AS archived_payload_hash,v.revision,cs.reported_revision,cs.reported_hash,d,c,o
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=business.organization_id
  JOIN iot.organizations org ON org.organization_id=business.organization_id AND org.status='ACTIVE'
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL AND business.status='ACTIVE'
  AND (business.organization_id=farm.company() OR (farm.company() IS NULL
   AND session_user<>'huahai_farm_runtime'
   AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'))
   AND farm.collection_managed(e.gateway_id,d->>'asset_id')
   AND EXISTS(SELECT 1 FROM farm.gateway_deployment_periods period WHERE period.gateway_id=e.gateway_id
    AND period.station_id=target AND period.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='GATEWAY' AND r.id=e.gateway_id)
    AND period.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (period.valid_until IS NULL OR period.valid_until>to_timestamp(e.observed_at_ms/1000.0))
    AND (NOT latest_only OR period.valid_from<=now() AND (period.valid_until IS NULL OR period.valid_until>now())))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (NOT latest_only OR g.auth_status='ACTIVE' AND g.node_id=v.node_id AND g.station_id=v.station_id
    AND cs.reported_revision=v.revision AND cs.reported_hash=v.payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), candidates AS MATERIALIZED (
  SELECT e.*,farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.archived_payload_hash::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer) AS attribution
  FROM eligible e
 ), resolved AS (
  SELECT * FROM candidates WHERE attribution->>'managed'='true'
   AND attribution->>'resolution_state'='RESOLVED' AND attribution->>'business_station_id'=target::text
   AND (selected_unit IS NULL OR attribution->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR attribution->>'is_current'='true' AND auth_status='ACTIVE'
    AND current_node=archived_node AND current_technical_station=archived_station
    AND reported_revision=revision AND reported_hash=archived_payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
 ), chosen AS (
  SELECT * FROM resolved r WHERE NOT latest_only OR NOT EXISTS(SELECT 1 FROM resolved n
   WHERE n.gateway_id=r.gateway_id AND n.c->>'channel_id'=r.c->>'channel_id'
    AND (n.observed_at_ms,n.event_id)>(r.observed_at_ms,r.event_id))
 )
 SELECT r.event_id,r.observed_at_ms,r.received_at,
  jsonb_build_object('gateway_id',r.gateway_id,'node_id',r.archived_node,
   'station_id',target,'technical_station_id',r.archived_station,
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','channel_id',r.c->>'channel_id',
   'channel_key',r.c->>'channel_key','metric_code',(r.o->>'metric_code')::integer,'unit',r.o->>'unit',
   'config_epoch',r.frozen->'config_epoch','config_revision',r.revision,
   'binding_revision',(r.c->>'binding_revision')::bigint,'value',r.frozen->'value',
   'quality',r.frozen->'quality','source_type',r.frozen->'source_type',
   'calibration_state',r.frozen->'calibration_state','control_eligible',r.frozen->'control_eligible',
   'interval_seconds',r.frozen->'interval_seconds','observed_at_ms',r.observed_at_ms),r.attribution,
  jsonb_build_object('gateway_id',r.gateway_id,'gateway_code',r.gateway_code,
   'gateway_name',coalesce(r.gateway_name,r.gateway_code),'channel_id',r.c->>'channel_id',
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','bus_id',r.d->>'bus_id',
   'modbus_address',(r.d->>'modbus_address')::integer,'metric_code',(r.o->>'metric_code')::integer,
   'unit',r.o->>'unit','config_revision',r.revision,'binding_revision',(r.c->>'binding_revision')::bigint,
   'collection_provenance',r.attribution)
 FROM chosen r
$$;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) SET jit=off;

CREATE OR REPLACE FUNCTION farm.collection_current_channels(target uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH eligible AS MATERIALIZED (
 SELECT g.gateway_id,g.gateway_code,v.revision,v.payload_hash,d,c,o
 FROM iot.gateways g JOIN iot.sensor_configuration_state cs USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
 JOIN iot.stations technical ON technical.station_id=v.station_id
 JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
 CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
 WHERE g.auth_status='ACTIVE' AND v.station_id=g.station_id AND v.node_id=g.node_id
  AND cs.reported_hash=v.payload_hash AND d->>'enabled'='true' AND c->>'enabled'='true'
  AND o->>'channel_key'=c->>'channel_key' AND business.status='ACTIVE'
  AND (business.organization_id=farm.company() OR (farm.company() IS NULL
   AND session_user<>'huahai_farm_runtime'
   AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'))
 ), attributed AS MATERIALIZED (
  -- 只列当前配置通道；epoch=1仍不充当采样、STORED或设备应用证明。
  SELECT e.*,farm.resolve_collection_source(e.gateway_id,1,e.revision,e.payload_hash::text,
   e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,now(),
   (e.o->>'metric_code')::integer) AS attribution FROM eligible e
 )
 SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',e.gateway_id,'gateway_code',e.gateway_code,
  'channel_id',e.c->>'channel_id','asset_id',e.d->>'asset_id','point_id',e.d->>'point_id',
  'metric_code',(e.o->>'metric_code')::integer,'unit',e.o->>'unit',
  'name',coalesce(m.name,e.o->>'channel_key'),'config_revision',e.revision,
  'binding_revision',(e.c->>'binding_revision')::bigint,'bus_id',e.d->>'bus_id',
  'modbus_address',(e.d->>'modbus_address')::integer,'collection_provenance',e.attribution)
  ORDER BY e.gateway_id,e.c->>'channel_id'),'[]'::jsonb)
 FROM attributed e LEFT JOIN iot.metric_definitions m ON m.code=(e.o->>'metric_code')::integer
 WHERE e.attribution->>'managed'='true' AND e.attribution->>'resolution_state'='RESOLVED'
  AND e.attribution->>'is_current'='true' AND e.attribution->>'business_station_id'=target::text
$$;
ALTER FUNCTION farm.collection_current_channels(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_current_channels(uuid) FROM PUBLIC;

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
ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) FROM PUBLIC;
-- CREATE OR REPLACE保留原OID与既有EXECUTE白名单；不授予任何新表读取权限。
COMMIT;
