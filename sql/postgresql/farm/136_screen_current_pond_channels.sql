-- 发布大屏选塘后的现行通道读取；整基地RPC仍拒绝单塘账号。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE FUNCTION farm.screen_pond_current_channels(selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;result jsonb;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT u.station_id INTO target FROM farm.production_units u WHERE
  u.organization_id=farm.company() AND u.unit_id=selected_unit AND u.unit_type='POND';
 IF target IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;

 WITH points AS MATERIALIZED (
  SELECT b.point_id FROM farm.unit_point_bindings b
  JOIN iot.measurement_points p ON p.point_id=b.point_id AND p.station_id=target
  WHERE b.organization_id=farm.company() AND b.station_id=target
   AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())
  GROUP BY b.point_id HAVING count(*)=1 AND bool_and(b.unit_id=selected_unit)
 ), legacy AS (
  SELECT jsonb_build_object('gateway_id',g.gateway_id,'gateway_code',g.gateway_code,
   'channel_id',c->>'channel_id','asset_id',d->>'asset_id','point_id',d->>'point_id',
   'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
   'name',coalesce(m.name,o->>'channel_key'),'config_revision',v.revision,
   'binding_revision',(c->>'binding_revision')::bigint) AS item
  FROM iot.gateways g JOIN iot.sensor_configuration_state cs USING(gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  JOIN points p ON p.point_id::text=d->>'point_id'
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  LEFT JOIN iot.metric_definitions m ON m.code=(o->>'metric_code')::integer
  WHERE g.station_id=target AND g.auth_status='ACTIVE' AND v.station_id=target
   AND v.node_id=g.node_id AND cs.reported_hash=v.payload_hash
   AND d->>'enabled'='true' AND c->>'enabled'='true' AND o->>'channel_key'=c->>'channel_key'
   AND NOT farm.collection_managed(g.gateway_id,d->>'asset_id',d->>'point_id')
 ), scoped AS (
  SELECT item FROM legacy
  UNION ALL
  SELECT item FROM jsonb_array_elements(farm.collection_current_channels(target)) AS t(item)
  WHERE item#>>'{collection_provenance,unit_id}'=selected_unit::text
 ), bounded AS (
  SELECT item FROM scoped LIMIT 257
 )
 SELECT coalesce(jsonb_agg(item ORDER BY item->>'gateway_id',item->>'channel_id'),'[]'::jsonb)
 INTO result FROM bounded;
 IF jsonb_array_length(result)>256 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN result;
END $$;
ALTER FUNCTION farm.screen_pond_current_channels(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_pond_current_channels(uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION farm.screen_pond_current_channels(uuid) TO huahai_farm_runtime;
ALTER FUNCTION farm.screen_pond_current_channels(uuid) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_pond_current_channels(uuid) SET jit=off;
COMMIT;
