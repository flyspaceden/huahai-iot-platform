-- NULL实物身份也是一个明确的历史来源，不把未知来源与后来登记的探头混为一条曲线。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION farm.screen_pond_telemetry(selected_unit uuid,selected_metric integer,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid,selected_channel text,selected_point uuid,selected_physical uuid,
 selected_asset text,selected_buckets integer,selected_output_unit text,unregistered_source boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;identity_count integer;result jsonb;row_count integer;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_asset IS NOT NULL AND length(selected_asset) NOT BETWEEN 1 AND 128)
  OR (selected_output_unit IS NOT NULL AND length(selected_output_unit)>64)
  OR unregistered_source IS NULL OR unregistered_source AND selected_physical IS NOT NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit AND organization_id=farm.company();
 WITH rows AS MATERIALIZED (
  SELECT r.* FROM farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,latest_only,
   selected_gateway,selected_channel,selected_metric) r
  WHERE (selected_point IS NULL OR r.channel->>'point_id'=selected_point::text)
   AND (selected_physical IS NULL OR r.provenance->>'physical_asset_id'=selected_physical::text)
   AND (NOT unregistered_source OR r.provenance->>'physical_asset_id' IS NULL)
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
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)
 OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean) TO huahai_farm_runtime;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean) SET jit=off;

CREATE OR REPLACE FUNCTION farm.screen_pond_telemetry(selected_unit uuid,selected_metric integer,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,
 selected_point uuid DEFAULT NULL,selected_physical uuid DEFAULT NULL,selected_asset text DEFAULT NULL,
 selected_buckets integer DEFAULT 48,selected_output_unit text DEFAULT NULL)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT farm.screen_pond_telemetry(selected_unit,selected_metric,since_ms,until_ms,latest_only,selected_gateway,
  selected_channel,selected_point,selected_physical,selected_asset,selected_buckets,selected_output_unit,false)
$$;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text)
 SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text) SET jit=off;
COMMIT;
