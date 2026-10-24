-- 084后向前修复：保留跨公司拒绝，先物化公司候选再调用严格归属解析器。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE OR REPLACE FUNCTION farm.collection_channel_rows(target uuid,selected_unit uuid,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,selected_metric integer DEFAULT NULL)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH source_eligible AS MATERIALIZED (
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
 ), eligible AS MATERIALIZED (
  -- 严格公司解析器只接收已经物化的本公司候选，禁止优化器重排到全表。
  SELECT e.* FROM source_eligible e
  WHERE farm.collection_pond_assignment(e.gateway_id,to_timestamp(e.observed_at_ms/1000.0))->>'station_id'=target::text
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
   'calibration_state',r.frozen->'calibration_state','control_eligible',CASE WHEN r.attribution->>'basis'='ACTUAL_DEPLOYMENT' THEN r.frozen->'control_eligible' ELSE 'false'::jsonb END,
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


COMMIT;
