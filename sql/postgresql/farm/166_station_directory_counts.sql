-- 基地列表按当前授权范围汇总设备和批次，单塘账号仍只取得基地选择项。
BEGIN;

DO $migration$
BEGIN
  IF md5(pg_get_functiondef('admin_rpc.list_stations()'::regprocedure)) IS DISTINCT FROM '891fff6d7d918526bd2c65f893dd5892' THEN
    RAISE EXCEPTION '166 基地列表函数与核验版本不一致';
  END IF;
END $migration$;

CREATE OR REPLACE FUNCTION admin_rpc.list_stations()
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $function$
DECLARE result jsonb;
BEGIN
  PERFORM iam.require_capability('station.read');
  WITH visible AS MATERIALIZED (
    SELECT item.*, iam.capability_allows_whole_station(item.station_id) AS whole_station
    FROM iot.stations AS item
  ), gateways AS MATERIALIZED (
    SELECT gateway.gateway_id, gateway.station_id
    FROM iot.gateways AS gateway
    JOIN visible ON visible.station_id = gateway.station_id AND visible.whole_station
  ), gateway_counts AS (
    SELECT station_id, count(*) AS total FROM gateways GROUP BY station_id
  ), sensor_counts AS (
    SELECT gateway.station_id, count(*) AS total
    FROM iot.sensors AS sensor
    JOIN gateways AS gateway USING (gateway_id)
    GROUP BY gateway.station_id
  ), batch_counts AS (
    SELECT batch.station_id, count(*) AS total
    FROM iot.production_batches AS batch
    JOIN visible ON visible.station_id = batch.station_id AND visible.whole_station
    GROUP BY batch.station_id
  )
  SELECT coalesce(jsonb_agg(
    jsonb_build_object(
      'station_id', item.station_id, 'organization_id', item.organization_id,
      'station_code', item.station_code, 'name', item.name,
      'station_type', item.station_type, 'subtype', item.subtype,
      'province', item.province, 'city', item.city, 'district', item.district,
      'latitude', item.latitude, 'longitude', item.longitude,
      'status', item.status, 'source_type', item.source_type,
      'data_truth', item.data_truth, 'truth_label', item.truth_label,
      'field_telemetry_verified', item.field_telemetry_verified,
      'version', item.version,
      'demo_capabilities', iot.demo_capabilities_for_station(item.station_id)
    )
    || CASE WHEN item.address_detail IS NULL THEN '{}'::jsonb
       ELSE jsonb_build_object('address_detail', item.address_detail) END
    || CASE WHEN item.remote_monitoring IS NULL THEN '{}'::jsonb
       ELSE jsonb_build_object('remote_monitoring', item.remote_monitoring) END
    || CASE WHEN item.whole_station THEN jsonb_build_object(
      'gateway_count', coalesce(gateway_counts.total, 0),
      'sensor_count', coalesce(sensor_counts.total, 0),
      'batch_count', coalesce(batch_counts.total, 0)
    ) ELSE jsonb_build_object('selection_only', true) END
    ORDER BY item.station_id
  ), '[]'::jsonb)
  INTO result
  FROM visible AS item
  LEFT JOIN gateway_counts USING (station_id)
  LEFT JOIN sensor_counts USING (station_id)
  LEFT JOIN batch_counts USING (station_id);
  RETURN result;
END
$function$;

COMMIT;
