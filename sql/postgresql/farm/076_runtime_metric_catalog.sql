-- 统一已批准指标目录的运行时读取；不自动注册指标、不回填既有事实或规则。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE FUNCTION iot.metric_execution_contract_valid(metadata_value jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
DECLARE contract jsonb;name text;allowed text[]:=ARRAY['measurement_object','measurement_basis','source_family','wire_schema','decoder'];
BEGIN
 IF metadata_value IS NULL OR jsonb_typeof(metadata_value)<>'object' THEN RETURN false; END IF;
 IF NOT metadata_value ? 'execution_contract' THEN RETURN true; END IF;
 contract:=metadata_value->'execution_contract';
 IF jsonb_typeof(contract) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
 IF (SELECT count(*) FROM jsonb_object_keys(contract))<>5 OR EXISTS(
  SELECT 1 FROM jsonb_object_keys(contract) k WHERE NOT k=ANY(allowed)) THEN RETURN false; END IF;
 FOREACH name IN ARRAY allowed LOOP
  IF jsonb_typeof(contract->name) IS DISTINCT FROM 'string' OR length(btrim(contract->>name)) NOT BETWEEN 1 AND 200 THEN
   RETURN false;
  END IF;
 END LOOP;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION iot.metric_execution_contract_valid(jsonb) FROM PUBLIC;

-- 两道发布边界都检查，旧兼容说明不能授权同编码改义。
CREATE FUNCTION iot.guard_runtime_metric_semantics() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE old_definition iot.metric_definitions%ROWTYPE;
BEGIN
 IF NEW.code NOT BETWEEN 40000 AND 49999 THEN RETURN NEW; END IF;
 IF NOT iot.metric_execution_contract_valid(NEW.metadata) THEN
  RAISE EXCEPTION 'HUAI_REASON:METRIC_EXECUTION_CONTRACT_INVALID';
 END IF;
 SELECT * INTO old_definition FROM iot.metric_definitions WHERE code=NEW.code;
 IF old_definition.code IS NOT NULL AND (
  NEW.unit IS DISTINCT FROM old_definition.unit OR NEW.value_type IS DISTINCT FROM old_definition.value_type
  OR NEW.metadata->'execution_contract' IS DISTINCT FROM old_definition.metadata->'execution_contract') THEN
  RAISE EXCEPTION 'HUAI_REASON:METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE';
 END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION iot.guard_runtime_metric_semantics() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION iot.guard_runtime_metric_semantics() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.metric_execution_contract_valid(jsonb) TO huahai_admin_data_rpc_owner;
CREATE TRIGGER runtime_metric_candidate_semantics BEFORE INSERT ON iot.metric_change_candidates
 FOR EACH ROW EXECUTE FUNCTION iot.guard_runtime_metric_semantics();
CREATE TRIGGER runtime_metric_version_semantics BEFORE INSERT ON iot.metric_definition_versions
 FOR EACH ROW EXECUTE FUNCTION iot.guard_runtime_metric_semantics();
CREATE TRIGGER runtime_metric_current_semantics BEFORE UPDATE OF unit,value_type,metadata ON iot.metric_definitions
 FOR EACH ROW EXECUTE FUNCTION iot.guard_runtime_metric_semantics();

-- 既有NOLOGIN只读owner只读当前已生效版本；不扩展发布者或业务事实的RLS。
GRANT SELECT(code,name,unit,value_type,registry_status,version_id,version_no,metadata,valid_min,valid_max,
 recommended_interval_seconds,display_interval_seconds,status) ON iot.metric_definition_versions
 TO huahai_farm_iot_read_owner;
CREATE POLICY runtime_catalog_current_versions ON iot.metric_definition_versions
 FOR SELECT TO huahai_farm_iot_read_owner USING(status='EFFECTIVE' AND EXISTS(
  SELECT 1 FROM iot.metric_definitions d WHERE d.code=metric_definition_versions.code
   AND d.current_version_id=metric_definition_versions.version_id));
GRANT EXECUTE ON FUNCTION iot.metric_execution_contract_valid(jsonb) TO huahai_farm_iot_read_owner;

CREATE FUNCTION iot.runtime_metric_catalog() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT coalesce(jsonb_agg(jsonb_build_object(
  'code',v.code,'name',v.name,'unit',v.unit,'value_type',v.value_type,
  'registry_status',v.registry_status,'version_id',v.version_id,'version_no',v.version_no,
  'metadata',CASE WHEN v.metadata ? 'execution_contract'
   THEN jsonb_build_object('execution_contract',v.metadata->'execution_contract') ELSE '{}'::jsonb END,
  'valid_min',v.valid_min,'valid_max',v.valid_max,
  'recommended_interval_seconds',v.recommended_interval_seconds,
  'display_interval_seconds',v.display_interval_seconds) ORDER BY v.code),'[]'::jsonb)
 FROM iot.metric_definitions d JOIN iot.metric_definition_versions v ON v.version_id=d.current_version_id AND v.code=d.code
 WHERE d.code BETWEEN 40000 AND 49999 AND v.status='EFFECTIVE'
$$;
ALTER FUNCTION iot.runtime_metric_catalog() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION iot.runtime_metric_catalog() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.runtime_metric_catalog() TO huahai_mqtt,huahai_farm_runtime,huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.runtime_metric_catalog() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT iot.runtime_metric_catalog()
$$;
ALTER FUNCTION admin_rpc.runtime_metric_catalog() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.runtime_metric_catalog() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.runtime_metric_catalog() TO huahai_admin_login;

-- 已批准语义用于历史来源筛选；停用不抹除旧事实。是否可用于当前规则由当前目录另验。
CREATE FUNCTION iot.runtime_metric_source_codes(selected_family text) RETURNS integer[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT coalesce(array_agg(DISTINCT code ORDER BY code),'{}'::integer[]) FROM (
  SELECT unnest(CASE selected_family
   WHEN 'WATER' THEN ARRAY[41201,41202,41203,41204,41206,41207,41208,41209]
   WHEN 'WEATHER_OBSERVED' THEN ARRAY[41101,41102,41103,41104,41105,41115,41116,41117,41120]
   ELSE '{}'::integer[] END) AS code
  UNION ALL
  SELECT d.code FROM iot.metric_definitions d JOIN iot.metric_definition_versions v ON v.version_id=d.current_version_id
  WHERE d.code BETWEEN 40000 AND 49999 AND v.status='EFFECTIVE' AND v.value_type='NUMBER'
   AND v.unit IS NOT NULL AND btrim(v.unit)<>'' AND selected_family IN('WATER','WEATHER_OBSERVED')
   AND iot.metric_execution_contract_valid(v.metadata)
   AND v.metadata#>>'{execution_contract,source_family}'=selected_family
   AND v.metadata#>>'{execution_contract,wire_schema}'='HH-MQTT-v2'
   AND v.metadata#>>'{execution_contract,decoder}'='MODBUS_RTU_NUMERIC_V1'
   AND NOT d.code=ANY(ARRAY[40105,41101,41102,41103,41104,41105,41107,41108,41111,41112,41115,41116,41117,41118,41119,41120,
    41201,41202,41203,41204,41206,41207,41208,41209,41301,41302,41303,41304,41307,41308,41309,41311,
    42201,42202,42203,42204,42208,42211,42215,42216,42301,42302,42303,42304,42305,42306,42310,42312,
    42401,42402,42403,42404,42405,42406,42407,42410,42411,42413,42414])
 ) codes
$$;
ALTER FUNCTION iot.runtime_metric_source_codes(text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION iot.runtime_metric_source_codes(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.runtime_metric_source_codes(text) TO huahai_farm_iot_read_owner;

ALTER TABLE farm.company_alert_rules ADD COLUMN draft_metric_bindings jsonb;
ALTER TABLE farm.company_alert_rules ADD COLUMN active_metric_bindings jsonb;
ALTER TABLE farm.company_alert_rule_versions ADD COLUMN metric_bindings jsonb;

CREATE OR REPLACE FUNCTION farm._alert_rule_observations(selected_unit uuid,since_observed_at timestamptz,until_observed_at timestamptz,
 page_size integer,weather_points uuid[]) RETURNS jsonb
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
  AND (CASE WHEN weather_points IS NULL THEN e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM unnest(iot.runtime_metric_source_codes('WATER')) x))
   ELSE e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
    AND (cardinality(weather_points)=0 OR e.frozen->>'point_id'=ANY(ARRAY(SELECT x::text FROM unnest(weather_points) x))) END)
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
    AND CASE WHEN managed THEN attribution->>'is_current'='true' ELSE weather_points IS NOT NULL OR EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
      AND b.unit_id=selected_unit AND b.point_id::text=d->>'point_id'
      AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())) END) AS is_current
  FROM attributed e WHERE
   (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=target::text
    AND (weather_points IS NOT NULL OR attribution->>'unit_id'=selected_unit::text))
   OR (NOT managed AND archived_station=target AND (weather_points IS NOT NULL OR EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
     AND b.unit_id=selected_unit AND b.station_id=target AND b.point_id::text=d->>'point_id'
     AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
     AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))))
  ORDER BY e.event_id
 ), chosen AS (
  SELECT * FROM matched WHERE weather_points IS NULL OR cardinality(weather_points)>0
   OR event_id IN(SELECT event_id FROM iot.channel_public_latest)
  ORDER BY stored_at,event_id LIMIT page_size+1
 ), payload AS (
  SELECT jsonb_build_object('event_id',event_id,'stored_at',stored_at,
   'unit_id',selected_unit,'station_id',target,
   'input_source',CASE WHEN weather_points IS NULL THEN 'WATER' ELSE 'WEATHER_OBSERVED' END,'gateway_id',gateway_id,
   'point_id',d->>'point_id','asset_id',d->>'asset_id','channel_id',c->>'channel_id',
   'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
   'metric_binding',CASE WHEN frozen ? 'metric_version_id' THEN jsonb_build_object(
    'metric_code',frozen->'metric_code','metric_version_id',frozen->'metric_version_id',
    'metric_version',frozen->'metric_version','catalog_hash',frozen->'catalog_hash',
    'metric_semantic_hash',frozen->'metric_semantic_hash','metric_name',frozen->'metric_name',
    'metric_unit',frozen->'metric_unit','metric_source_family',frozen->'metric_source_family',
    'rule_sources',frozen->'rule_sources') ELSE NULL END,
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

ALTER FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) FROM PUBLIC,huahai_farm_runtime;
ALTER FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm._alert_rule_observations(uuid,timestamptz,timestamptz,integer,uuid[]) SET jit=off;

COMMIT;

