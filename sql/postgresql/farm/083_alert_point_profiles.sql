-- 测点业务属性与设备报文隔离；只追加审计版本，不更改采集/搬运事实。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE TABLE farm.alert_point_profiles (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,point_id uuid NOT NULL,
 version bigint NOT NULL CHECK(version>0),
 PRIMARY KEY(organization_id,unit_id,point_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(point_id) REFERENCES iot.measurement_points(point_id)
);
CREATE TABLE farm.alert_point_profile_changes (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,point_id uuid NOT NULL,change_id uuid NOT NULL,
 current_version bigint NOT NULL CHECK(current_version>0),
 PRIMARY KEY(organization_id,unit_id,point_id,change_id),
 FOREIGN KEY(organization_id,unit_id,point_id) REFERENCES farm.alert_point_profiles
);
CREATE TABLE farm.alert_point_profile_versions (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,point_id uuid NOT NULL,change_id uuid NOT NULL,
 version bigint NOT NULL CHECK(version>0),operation text NOT NULL CHECK(operation IN('CREATE','CORRECT','VOID')),
 position_epoch uuid NOT NULL,position_action text NOT NULL CHECK(position_action IN('INITIAL','MOVE')),
 actual_at timestamptz NOT NULL,measurement_role text CHECK(length(measurement_role) BETWEEN 1 AND 100),
 layer text CHECK(length(layer) BETWEEN 1 AND 100),depth_m text
 CHECK(depth_m ~ '^(0|[1-9][0-9]{0,17})(\.[0-9]{1,12})?$'),
 attribution_snapshot jsonb NOT NULL CHECK(jsonb_typeof(attribution_snapshot)='object'),
 changed_by uuid NOT NULL REFERENCES farm.business_users,recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 CHECK(actual_at<=recorded_at),
 PRIMARY KEY(organization_id,unit_id,point_id,change_id,version),
 FOREIGN KEY(organization_id,unit_id,point_id,change_id) REFERENCES farm.alert_point_profile_changes
);
ALTER TABLE farm.alert_point_profile_changes ADD CONSTRAINT alert_point_current_version
 FOREIGN KEY(organization_id,unit_id,point_id,change_id,current_version)
 REFERENCES farm.alert_point_profile_versions(organization_id,unit_id,point_id,change_id,version)
 DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX alert_point_actual_time ON farm.alert_point_profile_versions(organization_id,unit_id,point_id,actual_at);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['alert_point_profiles','alert_point_profile_changes','alert_point_profile_versions'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company() AND farm.can_read_unit(unit_id)) WITH CHECK(organization_id=farm.company() AND farm.can_read_unit(unit_id))',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
END $$;
GRANT UPDATE(version) ON farm.alert_point_profiles TO huahai_farm_runtime;
GRANT UPDATE(current_version) ON farm.alert_point_profile_changes TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.alert_point_profile_versions
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

ALTER TABLE farm.alert_baselines ADD COLUMN position_snapshot jsonb
 CHECK(position_snapshot IS NULL OR jsonb_typeof(position_snapshot)='object');
ALTER TABLE farm.alert_baseline_versions ADD COLUMN position_snapshot jsonb
 CHECK(position_snapshot IS NULL OR jsonb_typeof(position_snapshot)='object');

-- 元数据只返回本塘测点名、指标和实际归属证明；无读数、生产事实或其他塘名称。
CREATE FUNCTION farm.alert_point_metadata(selected_unit uuid,selected_at timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;
BEGIN
 IF selected_unit IS NULL OR selected_at IS NULL OR selected_at>clock_timestamp() OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.production_units WHERE organization_id=farm.company()
  AND unit_id=selected_unit AND unit_type='POND') THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 WITH target AS MATERIALIZED (
  SELECT * FROM farm.production_units WHERE organization_id=farm.company() AND unit_id=selected_unit AND unit_type='POND'
 ), managed_eligible AS MATERIALIZED (
  SELECT ci.*,v.revision AS resolved_revision,v.payload_hash AS resolved_hash,
   coalesce(md.name,ci.channel_key) AS metric_name,p.name
  FROM farm.sensor_channel_instances ci
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=ci.gateway_id AND v.revision=ci.config_revision
  JOIN iot.stations technical ON technical.station_id=v.station_id AND technical.organization_id=ci.organization_id
  JOIN iot.measurement_points p ON p.point_id::text=ci.point_id
  LEFT JOIN iot.metric_definitions md ON md.code=ci.metric_code
  WHERE ci.organization_id=farm.company()
 ), managed_candidates AS MATERIALIZED (
  SELECT e.point_id,e.channel_id,e.metric_code,e.metric_name,e.name,r.proof
  FROM managed_eligible e
  -- 公司先物化；1仅沿既有元数据模式，不冒充采样boot或STORED证明。
  CROSS JOIN LATERAL (SELECT farm.resolve_collection_source(e.gateway_id,1,e.resolved_revision,e.resolved_hash::text,
   e.technical_asset_id,e.channel_id,e.binding_revision,selected_at,e.metric_code) AS proof) r
  WHERE r.proof->>'managed'='true'
   AND r.proof->>'resolution_state'='RESOLVED'
 ), legacy_candidates AS MATERIALIZED (
  SELECT b.point_id::text AS point_id,c->>'channel_id' AS channel_id,(o->>'metric_code')::integer AS metric_code,
   coalesce(md.name,o->>'channel_key') AS metric_name,p.name,
   jsonb_build_object('managed',false,'binding_id',b.binding_id,'valid_from',b.valid_from,'valid_until',b.valid_until,
    'unit_id',b.unit_id,'business_station_id',b.station_id) AS proof
  FROM farm.unit_point_bindings b JOIN target t ON t.organization_id=b.organization_id AND t.unit_id=b.unit_id
  JOIN iot.measurement_points p ON p.point_id=b.point_id AND p.station_id=b.station_id
  JOIN iot.sensor_configuration_versions v ON v.station_id=b.station_id
  JOIN iot.gateways g ON g.gateway_id=v.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  LEFT JOIN iot.metric_definitions md ON md.code=(o->>'metric_code')::integer
  WHERE b.valid_from<=selected_at AND (b.valid_until IS NULL OR b.valid_until>selected_at)
   AND d->>'point_id'=b.point_id::text AND d->>'enabled'='true' AND c->>'enabled'='true'
   AND o->>'channel_key'=c->>'channel_key'
   AND NOT farm.collection_managed(g.gateway_id,d->>'asset_id',d->>'point_id')
 ), legacy_points AS MATERIALIZED (
  SELECT b.point_id::text AS point_id,NULL::text AS channel_id,NULL::integer AS metric_code,
   NULL::text AS metric_name,p.name,
   jsonb_build_object('managed',false,'binding_id',b.binding_id,'valid_from',b.valid_from,
    'valid_until',b.valid_until,'unit_id',b.unit_id,'business_station_id',b.station_id) AS proof
  FROM farm.unit_point_bindings b JOIN target t ON t.organization_id=b.organization_id AND t.unit_id=b.unit_id
  JOIN iot.measurement_points p ON p.point_id=b.point_id AND p.station_id=b.station_id
  WHERE b.valid_from<=selected_at AND (b.valid_until IS NULL OR b.valid_until>selected_at)
   AND NOT farm.collection_managed(NULL,NULL,b.point_id::text)
 ), candidates AS MATERIALIZED (
  SELECT * FROM managed_candidates UNION ALL SELECT * FROM legacy_candidates UNION ALL SELECT * FROM legacy_points
 ), matched_points AS (
  SELECT DISTINCT point_id FROM candidates WHERE proof->>'unit_id'=selected_unit::text
 ), grouped AS (
  SELECT c.point_id,max(c.name) FILTER(WHERE c.proof->>'unit_id'=selected_unit::text) AS name,
   coalesce(jsonb_agg(DISTINCT c.metric_code) FILTER(WHERE c.proof->>'unit_id'=selected_unit::text
    AND c.metric_code IS NOT NULL),'[]'::jsonb) AS metric_codes,
   coalesce(jsonb_agg(DISTINCT jsonb_build_object('channel_id',c.channel_id,'name',c.metric_name,'metric_code',c.metric_code))
    FILTER(WHERE c.proof->>'unit_id'=selected_unit::text AND c.channel_id IS NOT NULL),'[]'::jsonb) AS channel_options,
   count(DISTINCT jsonb_build_object('unit_id',c.proof->>'unit_id','physical_asset_id',c.proof->>'physical_asset_id',
    'effective_from',c.proof->>'effective_from','binding_id',c.proof->>'binding_id')) AS anchors,
   (jsonb_agg(c.proof) FILTER(WHERE c.proof->>'unit_id'=selected_unit::text))->0 AS attribution
  FROM candidates c JOIN matched_points p USING(point_id) GROUP BY c.point_id
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',point_id,'name',name,'metric_codes',metric_codes,
   'channel_options',channel_options,'attribution_state',CASE WHEN anchors=1 THEN 'RESOLVED' ELSE 'CONFLICT' END,
   'attribution',CASE WHEN anchors=1 THEN attribution ELSE NULL END) ORDER BY point_id),'[]'::jsonb)
 INTO result FROM grouped;
 IF jsonb_array_length(result)>2000 THEN RAISE EXCEPTION 'HUAI_REASON:ALERT_POINT_OPTIONS_TRUNCATED'; END IF;
 RETURN result;
END $$;
ALTER FUNCTION farm.alert_point_metadata(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_point_metadata(uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_point_metadata(uuid,timestamptz) TO huahai_farm_runtime;
ALTER FUNCTION farm.alert_point_metadata(uuid,timestamptz) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.alert_point_metadata(uuid,timestamptz) SET jit=off;
COMMIT;
