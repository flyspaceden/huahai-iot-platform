\set ON_ERROR_STOP on
-- Recover the confirmed Yongxing original probes; all other binding generations stay separate.
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE OR REPLACE FUNCTION admin_rpc.screen_channel_summary(
 target uuid, gateway uuid, selected_channel text,
 window_start_ms bigint, window_end_ms bigint, bucket_count integer
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iam,iot
AS $$
DECLARE applied jsonb; result jsonb; span_ms bigint;
BEGIN
 PERFORM admin_rpc.screen_assert('station',target,false);
 IF gateway IS NULL OR selected_channel IS NULL
  OR selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
  OR window_start_ms IS NULL OR window_end_ms IS NULL
  OR window_start_ms<0 OR window_start_ms>4102444800000
  OR window_end_ms<0 OR window_end_ms>4102444800000
  OR bucket_count IS NULL OR bucket_count<12 OR bucket_count>96
 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 span_ms:=window_end_ms-window_start_ms;
 IF span_ms<60000 OR span_ms>604800000 THEN
  RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
 END IF;
 SELECT entry INTO applied
 FROM jsonb_array_elements(admin_rpc.screen_channel_catalog(target)) AS catalog(entry)
 WHERE entry->>'gateway_id'=gateway::text AND entry->>'channel_id'=selected_channel
 LIMIT 1;
 IF applied IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH reference AS MATERIALIZED (
  SELECT device,channel,bus
  FROM iot.sensor_configuration_versions v
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
  CROSS JOIN LATERAL jsonb_array_elements(device->'channels') channel
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'buses') bus
  WHERE v.gateway_id=gateway AND v.station_id=target
   AND v.revision=(applied->>'config_revision')::bigint
   AND device->>'asset_id'=applied->>'asset_id'
   AND device->>'point_id'=applied->>'point_id'
   AND channel->>'channel_id'=selected_channel
   AND bus->>'bus_id'=device->>'bus_id'
   AND gateway='365aab14-1781-4dfe-9a8a-ea06abe81923'::uuid
   AND target='8a8f96a4-ca51-409a-8ac2-418db39b3785'::uuid
   AND (selected_channel,channel->>'binding_revision') IN (
    ('5d02ca86-d60c-4d3c-8407-965c250e0ce1','3'),
    ('80310aeb-ff6b-48f5-ab43-89483a925f22','3'),
    ('6ed3c446-3301-4f8f-9cff-f526a2c85efe','4'))
 ), restored_bindings AS MATERIALIZED (
  SELECT DISTINCT v.revision,historical_channel->'binding_revision' AS binding_revision,
   encode(public.digest(gateway::text||':'||selected_channel||':'||
    (historical_channel->>'binding_revision'),'sha256'),'hex')::char(64) AS stream_key
  FROM iot.sensor_configuration_versions v
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') historical_device
  CROSS JOIN LATERAL jsonb_array_elements(historical_device->'channels') historical_channel
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'buses') historical_bus
  CROSS JOIN reference r
  WHERE v.gateway_id=gateway AND v.station_id=target
   AND v.revision<=(applied->>'config_revision')::bigint
   AND historical_device->'asset_id'=r.device->'asset_id'
   AND historical_device->'point_id'=r.device->'point_id'
   AND historical_device->'bus_id'=r.device->'bus_id'
   AND historical_device->'modbus_address'=r.device->'modbus_address'
   AND historical_device->'template'=r.device->'template'
   AND historical_channel->>'channel_id'=selected_channel
   AND historical_channel->'channel_key'=r.channel->'channel_key'
   AND historical_bus=r.bus
   AND (selected_channel,historical_channel->>'binding_revision',r.channel->>'binding_revision') IN (
      ('5d02ca86-d60c-4d3c-8407-965c250e0ce1','1','3'),
      ('80310aeb-ff6b-48f5-ab43-89483a925f22','1','3'),
      ('6ed3c446-3301-4f8f-9cff-f526a2c85efe','2','4'))
 ), history_bindings AS MATERIALIZED (
  SELECT v.revision,applied->'binding_revision' AS binding_revision,
   encode(public.digest(gateway::text||':'||selected_channel||':'||
    (applied->>'binding_revision'),'sha256'),'hex')::char(64) AS stream_key
  FROM iot.sensor_configuration_versions v
  WHERE v.gateway_id=gateway AND v.station_id=target
   AND v.revision<=(applied->>'config_revision')::bigint
  UNION SELECT * FROM restored_bindings
 ), scoped AS (
  SELECT ((i.observed_at_ms-window_start_ms)*bucket_count/span_ms)::integer AS bucket_index,
   CASE WHEN jsonb_typeof(i.frozen->'value')='number'
      AND i.frozen->>'quality' IN ('GOOD','SUSPECT')
    THEN (i.frozen->>'value')::numeric ELSE NULL END AS numeric_value,
   i.observed_at_ms,i.storage_ts_ms,
   i.frozen->>'quality' AS quality,
   coalesce(i.frozen->>'source_type','UNKNOWN') AS source_type
  FROM iot.channel_ingest i
  WHERE i.station_id=target AND i.gateway_id=gateway AND i.state='STORED'
   AND i.stream_key=ANY(ARRAY(SELECT DISTINCT stream_key FROM history_bindings))
   AND i.storage_ts_ms>=window_start_ms
   AND i.observed_at_ms>=window_start_ms AND i.observed_at_ms<window_end_ms
   AND i.frozen @> jsonb_build_object(
    'channel_id',selected_channel,
    'metric_code',(applied->>'metric_code')::integer,
    'asset_id',applied->>'asset_id',
    'point_id',applied->>'point_id',
    'unit',applied->>'unit')
   AND EXISTS (SELECT 1 FROM history_bindings h
    WHERE i.stream_key=h.stream_key AND i.frozen->'config_revision'=to_jsonb(h.revision)
     AND i.frozen->'binding_revision'=h.binding_revision)
 ),
 aggregated AS (
  SELECT bucket_index,count(*) AS total_count,count(numeric_value) AS sample_count,
   round(avg(numeric_value),4) AS mean_value,
   min(numeric_value) AS minimum_value,max(numeric_value) AS maximum_value,
   count(*) FILTER (WHERE numeric_value IS NOT NULL AND quality='SUSPECT') AS suspect_count,
   coalesce(jsonb_agg(DISTINCT source_type) FILTER (WHERE numeric_value IS NOT NULL),'[]'::jsonb)
    AS source_types,
   (array_agg(jsonb_build_object('value',numeric_value,'observed_at_ms',observed_at_ms,
    'quality',quality,'source_type',source_type) ORDER BY observed_at_ms DESC,storage_ts_ms DESC)
    FILTER (WHERE numeric_value IS NOT NULL))[1] AS latest
  FROM scoped GROUP BY bucket_index
 )
 SELECT coalesce(jsonb_agg(jsonb_build_object(
  'bucket_index',b.index,
  'time_from_ms',window_start_ms+span_ms*b.index/bucket_count,
  'time_to_ms',window_start_ms+span_ms*(b.index+1)/bucket_count,
  'value',a.mean_value,
  'minimum',a.minimum_value,
  'maximum',a.maximum_value,
  'sample_count',coalesce(a.sample_count,0),
  'excluded_count',coalesce(a.total_count,0)-coalesce(a.sample_count,0),
  'quality',CASE WHEN coalesce(a.sample_count,0)=0 THEN 'MISSING'
   WHEN a.suspect_count>0 THEN 'SUSPECT' ELSE 'GOOD' END,
  'source_types',coalesce(a.source_types,'[]'::jsonb),
  'latest_value',a.latest->'value',
  'latest_observed_at_ms',a.latest->'observed_at_ms',
  'latest_quality',a.latest->'quality',
  'latest_source_type',a.latest->'source_type'
 ) ORDER BY b.index),'[]'::jsonb)
 INTO result
 FROM generate_series(0,bucket_count-1) AS b(index)
 LEFT JOIN aggregated a ON a.bucket_index=b.index;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)
 FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)
 TO huahai_admin_login;
COMMIT;
