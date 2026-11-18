BEGIN;

CREATE OR REPLACE FUNCTION admin_rpc.list_stations()
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
AS $function$
BEGIN
  PERFORM iam.require_capability('station.read');
  RETURN coalesce((SELECT jsonb_agg((CASE
   WHEN iam.capability_allows_whole_station(item.station_id) THEN admin_rpc.station_json(item)
   ELSE (admin_rpc.station_json(item)-ARRAY['gateway_count','sensor_count','batch_count'])
    ||jsonb_build_object('selection_only',true) END)
    ORDER BY item.station_id) FROM iot.stations AS item), '[]'::jsonb);
END
$function$;

COMMIT;
