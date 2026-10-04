\set ON_ERROR_STOP on
-- V2 raw telemetry projection for the existing telemetry permission, independent
-- of screen publication. No fabricated legacy sensor/observation identifiers.
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION admin_rpc.telemetry_channel_query(target UUID,selected_metric INTEGER,
 since_ms BIGINT,until_ms BIGINT,latest_only BOOLEAN,selected_gateway UUID DEFAULT NULL,
 selected_channel TEXT DEFAULT NULL) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE result JSONB;
BEGIN
 PERFORM iam.require_capability('telemetry.read');
 IF target IS NULL OR latest_only IS NULL OR NOT iam.capability_allows_station(target)
  OR NOT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
    WHERE s.station_id=target AND s.status='ACTIVE' AND o.status='ACTIVE') THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 IF (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND (since_ms<0 OR since_ms>4102444800000))
  OR (until_ms IS NOT NULL AND (until_ms<0 OR until_ms>4102444800000))
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND (length(selected_channel) NOT BETWEEN 1 AND 128 OR selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]*$')) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF selected_gateway IS NOT NULL AND NOT EXISTS(SELECT 1 FROM iot.gateways WHERE gateway_id=selected_gateway AND station_id=target) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 WITH events AS (
  SELECT e.* FROM iot.channel_ingest e WHERE NOT latest_only AND e.station_id=target AND e.state='STORED'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
  UNION ALL
  SELECT e.* FROM iot.channel_public_latest x JOIN iot.channel_ingest e USING(event_id)
   WHERE latest_only AND x.station_id=target AND e.state='STORED'
 ), rows AS (
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,g.gateway_id,g.display_name,g.gateway_code,
   d->>'asset_id' asset_id,d->>'point_id' point_id,c->>'channel_id' channel_id,
   d->>'bus_id' bus_id,(d->>'modbus_address')::integer modbus_address,p.name point_name
  FROM events e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  LEFT JOIN iot.measurement_points p ON p.point_id::text=d->>'point_id' AND p.station_id=target
  WHERE e.station_id=target AND g.station_id=target AND v.station_id=target AND v.node_id=g.node_id
   AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(d->'template'->'outputs') o
    WHERE o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
     AND o->>'unit'=e.frozen->>'unit')
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR g.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (NOT latest_only OR (g.auth_status='ACTIVE' AND cs.reported_revision=v.revision
    AND cs.reported_hash=v.payload_hash AND d->>'enabled'='true' AND c->>'enabled'='true'))
 ), chosen AS (
  SELECT * FROM rows r WHERE NOT latest_only OR NOT EXISTS(
   SELECT 1 FROM rows newer WHERE newer.gateway_id=r.gateway_id AND newer.channel_id=r.channel_id
    AND (newer.observed_at_ms,newer.event_id)>(r.observed_at_ms,r.event_id))
  ORDER BY observed_at_ms DESC,event_id LIMIT CASE WHEN latest_only THEN 10001 ELSE 1001 END
 )
 SELECT coalesce(jsonb_agg(jsonb_build_object(
  'telemetry_id','channel-'||r.event_id::text,'observation_event_id',NULL,'correction_eligible',false,
  'station_id',target,'gateway_id',r.gateway_id,'sensor_id',NULL,'channel_id',r.channel_id,
  'asset_id',r.asset_id,'point_id',r.point_id,'point_name',r.point_name,
  'gateway_name',coalesce(r.display_name,r.gateway_code),'bus_id',r.bus_id,'modbus_address',r.modbus_address,
  'metric_code',(r.frozen->>'metric_code')::integer,'unit',r.frozen->>'unit',
  'observed_at',to_timestamp(r.observed_at_ms/1000.0),'received_at',r.received_at,
  'config_revision',(r.frozen->>'config_revision')::bigint,'binding_revision',(r.frozen->>'binding_revision')::bigint,
  'original',jsonb_build_object('value_text',r.frozen->>'value','source_type',r.frozen->>'source_type',
   'quality',r.frozen->>'quality','calibration_state',r.frozen->>'calibration_state',
   'control_eligible',coalesce((r.frozen->>'control_eligible')::boolean,false)),
  'effective_overlay',NULL,'view_kind','RAW_OBSERVATION','corrections_applied',false,
  'effective_corrections','{}'::jsonb,'storage_source','CHANNEL_DURABLE_PROJECTION','tdengine_queried',false
 ) ORDER BY r.observed_at_ms,r.event_id),'[]'::jsonb) INTO result FROM chosen r;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.telemetry_channel_query(UUID,INTEGER,BIGINT,BIGINT,BOOLEAN,UUID,TEXT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.telemetry_channel_query(UUID,INTEGER,BIGINT,BIGINT,BOOLEAN,UUID,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.telemetry_channel_query(UUID,INTEGER,BIGINT,BIGINT,BOOLEAN,UUID,TEXT) TO huahai_admin_login;
COMMIT;
