BEGIN;

CREATE FUNCTION admin_rpc.station_history_options()
RETURNS TABLE (
  station_id uuid, organization_id uuid, station_code text, name text, station_type text,
  source_type text, data_truth text, status text
)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
BEGIN
  PERFORM admin_rpc.function_resource_read_actor('station.read');
  RETURN QUERY
  SELECT s.station_id, s.organization_id, s.station_code::text, s.name::text, s.station_type::text,
    s.source_type::text, s.data_truth::text, s.status::text
  FROM iot.stations AS s
  WHERE iam.capability_allows(s.organization_id, s.station_id);
END
$$;

ALTER FUNCTION admin_rpc.station_history_options() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.station_history_options() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.station_history_options() TO huahai_admin_login;

COMMIT;
