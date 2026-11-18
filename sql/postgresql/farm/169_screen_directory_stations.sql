-- 大屏目录沿用原基地读取能力，不读取设备统计或业务明细。
BEGIN;

CREATE FUNCTION admin_rpc.screen_directory_stations()
RETURNS TABLE(station_id uuid, value jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
BEGIN
  PERFORM iam.require_capability('station.read');
  RETURN QUERY
  SELECT s.station_id, jsonb_build_object(
    'station_id',s.station_id,'organization_id',s.organization_id,
    'station_code',s.station_code,'name',s.name,'station_type',s.station_type,'subtype',s.subtype,
    'province',s.province,'city',s.city,'district',s.district,'latitude',s.latitude,'longitude',s.longitude,
    'status',s.status,'source_type',s.source_type,'data_truth',s.data_truth,'truth_label',s.truth_label,
    'field_telemetry_verified',s.field_telemetry_verified,'version',s.version
  ) || CASE WHEN s.address_detail IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('address_detail',s.address_detail) END
    || CASE WHEN s.remote_monitoring IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('remote_monitoring',s.remote_monitoring) END
    || CASE WHEN iam.capability_allows_whole_station(s.station_id) THEN '{}'::jsonb ELSE jsonb_build_object('selection_only',true) END
  FROM iot.stations s
  WHERE iam.capability_allows(s.organization_id,s.station_id);
END
$$;

ALTER FUNCTION admin_rpc.screen_directory_stations() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_directory_stations() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.screen_directory_stations() TO huahai_admin_login;

COMMIT;
