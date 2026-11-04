-- 规则中心本地候选；不启用任何规则、不回填旧数据、不启动worker或通知。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.business_records DROP CONSTRAINT business_records_record_kind_check;
ALTER TABLE farm.business_records ADD CHECK(record_kind IN
 ('STOCK','SUPPLEMENT','TRANSFER','HARVEST','MORTALITY','FEED','CLOSE_CYCLE','OBSERVATION',
 'PURCHASE','WAREHOUSE_TRANSFER','ISSUE','RETURN','ALLOCATION','PHOTO','SPECIES_ALERT_STANDARDS','POND_SPECIES_ALERTS',
 'COMPANY_ALERT_RULE','ALERT_BASELINE','ALERT_WEATHER_SOURCE'));
ALTER TABLE farm.pond_alert_events DROP CONSTRAINT pond_alert_events_alert_type_check;
ALTER TABLE farm.pond_alert_events ADD CHECK(alert_type IN('LOW','HIGH','OFFLINE','DATA_QUALITY','RULE','FORECAST'));
CREATE TABLE farm.company_alert_rules (
 organization_id uuid NOT NULL REFERENCES iot.organizations,rule_id uuid NOT NULL,
 title text NOT NULL,version bigint NOT NULL CHECK(version>0),status text NOT NULL CHECK(status IN('DRAFT','ENABLED','DISABLED')),
 draft_definition jsonb NOT NULL CHECK(jsonb_typeof(draft_definition)='object'),active_definition jsonb,
 active_version bigint,effective_at timestamptz,record_id uuid NOT NULL,
 updated_by uuid NOT NULL REFERENCES farm.business_users,updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,rule_id),FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id),
 CHECK((status='ENABLED')=(active_definition IS NOT NULL AND active_version IS NOT NULL AND effective_at IS NOT NULL))
);
CREATE TABLE farm.company_alert_rule_versions (
 organization_id uuid NOT NULL,rule_id uuid NOT NULL,version bigint NOT NULL,status text NOT NULL,
 definition jsonb NOT NULL,active_version bigint,effective_at timestamptz,revision_id uuid NOT NULL,
 changed_by uuid NOT NULL REFERENCES farm.business_users,changed_at timestamptz NOT NULL DEFAULT now(),reason text NOT NULL,
 PRIMARY KEY(organization_id,rule_id,version),
 FOREIGN KEY(organization_id,rule_id) REFERENCES farm.company_alert_rules(organization_id,rule_id),
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
CREATE TABLE farm.company_alert_rule_states (
 organization_id uuid NOT NULL,rule_id uuid NOT NULL,unit_id uuid NOT NULL,rule_version bigint NOT NULL,
 test_only boolean NOT NULL DEFAULT false,state jsonb NOT NULL,result jsonb NOT NULL,evaluated_at timestamptz NOT NULL,
 PRIMARY KEY(organization_id,rule_id,unit_id,test_only),
 FOREIGN KEY(organization_id,rule_id) REFERENCES farm.company_alert_rules(organization_id,rule_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE TABLE farm.alert_baselines (
 organization_id uuid NOT NULL,baseline_id uuid NOT NULL,unit_id uuid NOT NULL,metric_code integer NOT NULL,point_id uuid,
 value text NOT NULL,unit text NOT NULL,status text NOT NULL CHECK(status IN('CANDIDATE','CONFIRMED')),version bigint NOT NULL CHECK(version>0),confirmed_by uuid REFERENCES farm.business_users,confirmed_at timestamptz,provenance text NOT NULL,
 valid_from timestamptz NOT NULL,valid_until timestamptz NOT NULL CHECK(valid_until>valid_from),record_id uuid NOT NULL,
 created_by uuid NOT NULL REFERENCES farm.business_users,created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,baseline_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.alert_baseline_versions (LIKE farm.alert_baselines INCLUDING DEFAULTS INCLUDING CONSTRAINTS);
ALTER TABLE farm.alert_baseline_versions ADD PRIMARY KEY(organization_id,baseline_id,version);
ALTER TABLE farm.alert_baseline_versions ADD COLUMN revision_id uuid NOT NULL;
ALTER TABLE farm.alert_baseline_versions ADD COLUMN reason text NOT NULL;
ALTER TABLE farm.alert_baseline_versions ADD FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id);
CREATE TABLE farm.alert_simulations (
 organization_id uuid NOT NULL,simulation_id uuid NOT NULL,definition jsonb NOT NULL,unit_ids uuid[] NOT NULL,
 start_at timestamptz NOT NULL,end_at timestamptz NOT NULL CHECK(end_at>start_at AND end_at-start_at<=interval '7 days'),
 mode text NOT NULL CHECK(mode='CURRENT_HYPOTHESIS'),status text NOT NULL CHECK(status='COMPLETED'),report jsonb NOT NULL,
 created_by uuid NOT NULL REFERENCES farm.business_users,created_at timestamptz NOT NULL DEFAULT now(),reason text NOT NULL,
 PRIMARY KEY(organization_id,simulation_id),CHECK(cardinality(unit_ids) BETWEEN 1 AND 20)
);
CREATE TABLE farm.alert_weather_sources (
 organization_id uuid NOT NULL,station_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
 provider text CHECK(provider='TENCENT_LOCATION'),observed_point_ids uuid[] NOT NULL DEFAULT '{}',location_proof jsonb NOT NULL,station_snapshot jsonb NOT NULL,
 record_id uuid NOT NULL,updated_by uuid NOT NULL REFERENCES farm.business_users,updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,station_id),FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.alert_weather_source_versions (LIKE farm.alert_weather_sources INCLUDING DEFAULTS INCLUDING CONSTRAINTS);
ALTER TABLE farm.alert_weather_source_versions ADD PRIMARY KEY(organization_id,station_id,version);
ALTER TABLE farm.alert_weather_source_versions ADD COLUMN revision_id uuid NOT NULL;
ALTER TABLE farm.alert_weather_source_versions ADD COLUMN reason text NOT NULL;
ALTER TABLE farm.alert_weather_source_versions ADD FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id);
CREATE TABLE farm.alert_weather_refreshes (
 organization_id uuid NOT NULL,request_id uuid NOT NULL,station_id uuid NOT NULL,source_version bigint NOT NULL,
 status text NOT NULL CHECK(status IN('PENDING','FETCHING','COMPLETED','FAILED','STALE')),station_snapshot jsonb NOT NULL,
 response jsonb,created_by uuid NOT NULL REFERENCES farm.business_users,reason text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),finished_at timestamptz,
 PRIMARY KEY(organization_id,request_id),
 FOREIGN KEY(organization_id,station_id,source_version) REFERENCES farm.alert_weather_source_versions(organization_id,station_id,version)
);
CREATE TABLE farm.alert_weather_batches (
 organization_id uuid NOT NULL,batch_id uuid NOT NULL,station_id uuid NOT NULL,source_version bigint NOT NULL,
 request_id uuid NOT NULL,provider text NOT NULL,issued_at timestamptz NOT NULL,valid_from timestamptz NOT NULL,
 valid_until timestamptz NOT NULL CHECK(valid_until>=valid_from),received_at timestamptz NOT NULL DEFAULT now(),payload jsonb NOT NULL,
 PRIMARY KEY(organization_id,batch_id),UNIQUE(organization_id,request_id),
 FOREIGN KEY(organization_id,station_id,source_version) REFERENCES farm.alert_weather_source_versions(organization_id,station_id,version),
 FOREIGN KEY(organization_id,request_id) REFERENCES farm.alert_weather_refreshes(organization_id,request_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['company_alert_rules','company_alert_rule_versions','company_alert_rule_states','alert_baselines','alert_baseline_versions','alert_simulations','alert_weather_sources','alert_weather_source_versions','alert_weather_refreshes','alert_weather_batches'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT,UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['company_alert_rule_versions','alert_baseline_versions','alert_simulations','alert_weather_source_versions','alert_weather_batches'] LOOP
  EXECUTE format('REVOKE UPDATE ON farm.%I FROM huahai_farm_runtime',t);
  EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
 END LOOP;
END $$;

-- 有界、包含已消费事实的回放入口，沿用历史归属校验及受限读角色。
CREATE FUNCTION farm.alert_rule_observations(selected_unit uuid,since_observed_at timestamptz,until_observed_at timestamptz,
 page_size integer DEFAULT 2000) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;target uuid;
BEGIN
 IF selected_unit IS NULL OR since_observed_at IS NULL OR until_observed_at IS NULL OR until_observed_at<since_observed_at OR until_observed_at-since_observed_at>interval '7 days' OR page_size IS NULL
 OR page_size NOT BETWEEN 1 AND 2000 OR NOT farm.can_read_unit(selected_unit) THEN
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
  AND e.stored_at IS NOT NULL AND to_timestamp(e.observed_at_ms/1000.0)>=since_observed_at
  AND to_timestamp(e.observed_at_ms/1000.0)<=until_observed_at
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
ALTER FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) TO huahai_farm_runtime;
ALTER FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.alert_rule_observations(uuid,timestamptz,timestamptz,integer) SET jit=off;
COMMIT;
