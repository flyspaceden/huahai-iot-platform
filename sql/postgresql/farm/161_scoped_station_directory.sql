BEGIN;

CREATE FUNCTION admin_rpc.list_stations_for_organizations(organizations uuid[])
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
BEGIN
  PERFORM iam.require_capability('station.read');
  RETURN coalesce((SELECT jsonb_agg((CASE
   WHEN iam.capability_allows_whole_station(item.station_id) THEN admin_rpc.station_json(item)
   ELSE (admin_rpc.station_json(item)-ARRAY['gateway_count','sensor_count','batch_count'])
    ||jsonb_build_object('selection_only',true) END)
    ORDER BY item.station_id) FROM iot.stations AS item
    WHERE item.organization_id = ANY(organizations)), '[]'::jsonb);
END
$$;
ALTER FUNCTION admin_rpc.list_stations_for_organizations(uuid[]) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.list_stations_for_organizations(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.list_stations_for_organizations(uuid[]) TO huahai_admin_login;

COMMIT;
