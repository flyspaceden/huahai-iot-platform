-- 持久事实逐条消费；不以采集时间或随机UUID最大值推进，晚入库仍可被发现。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.pond_alert_settings ADD COLUMN created_at timestamptz NOT NULL DEFAULT now();
CREATE TABLE farm.pond_alert_consumed_observations (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,event_id uuid NOT NULL,
 observed_at timestamptz NOT NULL,stored_at timestamptz NOT NULL,outcome text NOT NULL,
 consumed_at timestamptz NOT NULL,PRIMARY KEY(organization_id,unit_id,event_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
ALTER TABLE farm.pond_alert_consumed_observations ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.pond_alert_consumed_observations FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.pond_alert_consumed_observations
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.pond_alert_consumed_observations FROM PUBLIC;
GRANT SELECT,INSERT ON farm.pond_alert_consumed_observations TO huahai_farm_runtime;
GRANT SELECT ON farm.pond_alert_consumed_observations TO huahai_farm_iot_read_owner;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.pond_alert_consumed_observations
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

CREATE FUNCTION farm.pond_alert_observations(selected_unit uuid,after_stored_at timestamptz,
 page_size integer DEFAULT 200) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;target uuid;
BEGIN
 IF selected_unit IS NULL OR after_stored_at IS NULL OR page_size IS NULL
 OR page_size NOT BETWEEN 1 AND 1000 OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT station_id INTO target FROM farm.production_units
 WHERE organization_id=farm.company() AND unit_id=selected_unit;
 -- 公司谓词先物化；严格租户解析器不能被SQL优化器提前到跨公司数据上。
 WITH eligible AS MATERIALIZED (
  SELECT e.*,g.node_id AS current_node,g.station_id AS current_technical_station,
   g.auth_status,v.node_id AS archived_node,v.station_id AS archived_station,
   v.payload_hash AS archived_payload_hash,v.revision,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_versions v
   ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE technical.organization_id=farm.company() AND e.state='STORED'
  AND e.stored_at IS NOT NULL AND e.stored_at>=after_stored_at
  AND NOT EXISTS(SELECT 1 FROM farm.pond_alert_consumed_observations seen
   WHERE seen.organization_id=farm.company() AND seen.unit_id=selected_unit AND seen.event_id=e.event_id)
  AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
  AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
  AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
  AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
  AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
  AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.archived_payload_hash::text,e.d->>'asset_id',e.c->>'channel_id',
   (e.c->>'binding_revision')::bigint,to_timestamp(e.observed_at_ms/1000.0),
   (e.o->>'metric_code')::integer) ELSE jsonb_build_object('managed',false) END AS attribution
  FROM eligible e
 ), matched AS (
  SELECT DISTINCT ON(e.event_id) e.*,
   (auth_status='ACTIVE' AND current_node=archived_node AND current_technical_station=archived_station
    AND reported_revision=revision AND reported_hash=archived_payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true'
    AND CASE WHEN managed THEN attribution->>'is_current'='true' ELSE EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
      AND b.unit_id=selected_unit AND b.point_id::text=d->>'point_id'
      AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())) END) AS is_current
  FROM attributed e WHERE
   (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=target::text AND attribution->>'unit_id'=selected_unit::text)
   OR (NOT managed AND archived_station=target AND EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
     AND b.unit_id=selected_unit AND b.station_id=target AND b.point_id::text=d->>'point_id'
     AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
     AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))))
  ORDER BY e.event_id
 ), chosen AS (
  SELECT * FROM matched ORDER BY stored_at,event_id LIMIT page_size+1
 ), payload AS (
  SELECT jsonb_build_object('event_id',event_id,'stored_at',stored_at,
   'unit_id',selected_unit,'station_id',target,'gateway_id',gateway_id,
   'point_id',d->>'point_id','asset_id',d->>'asset_id','channel_id',c->>'channel_id',
   'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
   'observed_at',to_timestamp(observed_at_ms/1000.0),'received_at',received_at,
   'value_text',frozen->>'value','quality',frozen->>'quality',
   'source_type',frozen->>'source_type','calibration_state',frozen->>'calibration_state',
   'current_source',coalesce(is_current,false),'collection_provenance',
   CASE WHEN managed THEN attribution ELSE NULL END) AS item,stored_at,event_id
  FROM chosen
 ) SELECT jsonb_build_object('items',coalesce((SELECT jsonb_agg(item ORDER BY stored_at,event_id)
  FROM (SELECT * FROM payload ORDER BY stored_at,event_id LIMIT page_size) rows),'[]'::jsonb),
  'has_more',(SELECT count(*)>page_size FROM payload)) INTO result;
 RETURN result;
END $$;
ALTER FUNCTION farm.pond_alert_observations(uuid,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_alert_observations(uuid,timestamptz,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_alert_observations(uuid,timestamptz,integer) TO huahai_farm_runtime;
ALTER FUNCTION farm.pond_alert_observations(uuid,timestamptz,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.pond_alert_observations(uuid,timestamptz,integer) SET jit=off;
COMMIT;
