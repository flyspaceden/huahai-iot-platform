-- Local proposal only: current-directory legacy config barrier. No sampling/index/cache changes.
BEGIN;
SET LOCAL lock_timeout='250ms';
SET LOCAL statement_timeout='5s';
DO $current_directory$
DECLARE original text;attributes jsonb;next_attributes jsonb;
BEGIN
 IF NOT farm._history_contract_ok() OR (SELECT count(*) FROM farm.history_projection_contract)<>90 THEN
  RAISE EXCEPTION 'current directory requires intact approved history contract90';END IF;
 IF EXISTS(SELECT 1 FROM farm.history_projection_contract WHERE signature='farm.screen_pond_current_channels(uuid)') THEN
  RAISE EXCEPTION 'directory became a history dependency; separate review required';END IF;
 SELECT pg_get_functiondef(oid),to_jsonb(p)-'prosrc' INTO original,attributes FROM pg_proc p WHERE oid=to_regprocedure('farm.screen_pond_current_channels(uuid)');
 IF original IS NULL OR md5(original)<>'f548c0861564996eb0207d025457f563' THEN RAISE EXCEPTION 'current directory baseline differs';END IF;
 EXECUTE $current_candidate$CREATE OR REPLACE FUNCTION farm.screen_pond_current_channels(selected_unit uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $function$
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
 ), legacy_configs AS MATERIALIZED (
  SELECT g.gateway_id,g.gateway_code,v.revision,v.canonical_payload
  FROM iot.gateways g JOIN iot.sensor_configuration_state cs USING(gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
  WHERE g.station_id=target AND g.auth_status='ACTIVE' AND v.station_id=target
   AND v.node_id=g.node_id AND cs.reported_hash=v.payload_hash
 ), legacy AS (
  SELECT jsonb_build_object('gateway_id',v.gateway_id,'gateway_code',v.gateway_code,
   'channel_id',c->>'channel_id','asset_id',d->>'asset_id','point_id',d->>'point_id',
   'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
   'name',coalesce(m.name,o->>'channel_key'),'config_revision',v.revision,
   'binding_revision',(c->>'binding_revision')::bigint) AS item
  FROM legacy_configs v
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  JOIN points p ON p.point_id::text=d->>'point_id'
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  LEFT JOIN iot.metric_definitions m ON m.code=(o->>'metric_code')::integer
  WHERE d->>'enabled'='true' AND c->>'enabled'='true' AND o->>'channel_key'=c->>'channel_key'
   AND NOT farm.collection_managed(v.gateway_id,d->>'asset_id',d->>'point_id')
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
END $function$
$current_candidate$;
 SELECT to_jsonb(p)-'prosrc' INTO next_attributes FROM pg_proc p WHERE oid=to_regprocedure('farm.screen_pond_current_channels(uuid)');
 IF next_attributes IS DISTINCT FROM attributes OR md5(pg_get_functiondef(to_regprocedure('farm.screen_pond_current_channels(uuid)')))<>'1a0b08f5158273fef3e7fe7b1b8bbc04' THEN
  RAISE EXCEPTION 'current directory declaration/owner/ACL/config changed';END IF;
 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION 'history contract changed';END IF;
END $current_directory$;
COMMIT;
