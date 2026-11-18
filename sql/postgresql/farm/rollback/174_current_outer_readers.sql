BEGIN;
SET LOCAL lock_timeout='1s';
SET LOCAL statement_timeout='30s';
DO $migration$
DECLARE original_history_hash text;
BEGIN
 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION '174 回退前历史校验未通过'; END IF;
 original_history_hash:=farm._history_contract_hash();
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)')
  AND md5(pg_get_functiondef(p.oid))='173135065226c83e281609ec39a12dfd' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)='c8f9d06f1ddb23d3972e4e375c38022f') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：farm.screen_pond_telemetry';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('admin_rpc.pond_gateway_catalog_for_action(uuid,text)')
  AND md5(pg_get_functiondef(p.oid))='ff2f0202635d4955d54fc342e2163c8d' AND p.proowner='huahai_admin_data_rpc_owner'::regrole
  AND md5(p.proacl::text)='853af84584e373bc12437809f742385f') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：admin_rpc.pond_gateway_catalog_for_action';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])')
  AND md5(pg_get_functiondef(p.oid))='0f52900476514ad88947d731ff33f45c' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)='ffd0264f27f52371f403bde20025dd45') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：farm.overview_iot_pre_legacy_alert_102';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.screen_pond_current_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)')
  AND md5(pg_get_functiondef(p.oid))='d58e1743b0efea6188e77e8fcc3116b3' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)=md5('{huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}')) THEN
  RAISE EXCEPTION '174 私有当前大屏读取不匹配，停止回退'; END IF;
 EXECUTE $wrapper174$
CREATE OR REPLACE FUNCTION farm.screen_pond_telemetry(selected_unit uuid, selected_metric integer, since_ms bigint, until_ms bigint, latest_only boolean, selected_gateway uuid, selected_channel text, selected_point uuid, selected_physical uuid, selected_asset text, selected_buckets integer, selected_output_unit text, unregistered_source boolean)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $function$
DECLARE target uuid;identity_count integer;result jsonb;row_count integer;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_asset IS NOT NULL AND length(selected_asset) NOT BETWEEN 1 AND 128)
  OR (selected_output_unit IS NOT NULL AND length(selected_output_unit)>64)
  OR unregistered_source IS NULL OR unregistered_source AND selected_physical IS NOT NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit AND organization_id=farm.company();
 WITH rows AS MATERIALIZED (
  SELECT r.* FROM farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,latest_only,
   selected_gateway,selected_channel,selected_metric) r
  WHERE (selected_point IS NULL OR r.channel->>'point_id'=selected_point::text)
   AND (selected_physical IS NULL OR r.provenance->>'physical_asset_id'=selected_physical::text)
   AND (NOT unregistered_source OR r.provenance->>'physical_asset_id' IS NULL)
   AND (selected_asset IS NULL OR r.channel->>'asset_id'=selected_asset)
   AND (selected_output_unit IS NULL OR coalesce(r.channel->>'unit','')=selected_output_unit)
 ), identities AS (
  SELECT DISTINCT r.channel->>'gateway_id',r.channel->>'channel_id',r.channel->>'point_id',
   r.channel->>'metric_code',r.provenance->>'physical_asset_id',r.channel->>'asset_id',r.channel->>'unit'
  FROM rows r
 ), chosen AS (
  SELECT r.* FROM rows r WHERE latest_only
  UNION ALL
  SELECT sampled.* FROM (
   SELECT DISTINCT ON(floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms))) r.*
   FROM rows r WHERE NOT latest_only
   ORDER BY floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms)),
    r.observed_at_ms DESC,r.event_id DESC
  ) sampled
 ), projected AS (
  SELECT farm.collection_telemetry_item(target,to_jsonb(r)) ||
   jsonb_build_object('collection_provenance',r.provenance,'unit_id',selected_unit,
    'physical_asset_id',r.provenance->'physical_asset_id','read_only',true) AS item,
   r.observed_at_ms,r.event_id FROM chosen r
 )
 SELECT (SELECT count(*) FROM identities),count(*),
  coalesce(jsonb_agg(item ORDER BY observed_at_ms,event_id),'[]'::jsonb)
 INTO identity_count,row_count,result FROM projected;
 IF NOT latest_only AND identity_count>1 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED'; END IF;
 IF row_count>10000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN result;
END $function$

$wrapper174$;
 EXECUTE $wrapper174$
CREATE OR REPLACE FUNCTION admin_rpc.pond_gateway_catalog_for_action(selected_unit uuid, action_value text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'farm'
AS $function$
DECLARE item jsonb;rows jsonb;selected_at timestamptz:=clock_timestamp();
BEGIN
 IF action_value IS NULL OR action_value NOT IN('gateway.read','sensor.read','telemetry.read','sensor.create') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 item:=admin_rpc.require_pond(selected_unit,action_value);
 IF action_value<>'gateway.read' THEN
  RETURN jsonb_build_object('items',farm.pond_gateway_relations(selected_unit,selected_at),
   'unit_id',selected_unit,'read_only',true,'has_more',false,'operation',action_value,'minimal_relation',true); END IF;
 WITH readings AS MATERIALIZED(
  SELECT DISTINCT r.frozen->>'gateway_id' AS gateway_id
  FROM farm.collection_channel_rows((item->>'station_id')::uuid,selected_unit,NULL,NULL,true,NULL,NULL,NULL) r
 ), gateways AS MATERIALIZED(
  SELECT g,farm.collection_pond_assignment(g.gateway_id,selected_at) AS proof FROM farm.pond_gateway_records(selected_unit,selected_at) g
 ) SELECT coalesce(jsonb_agg(admin_rpc.gateway_json(g)||jsonb_build_object('unit_id',selected_unit,
  'business_station_id',item->'station_id','assignment_basis',proof->>'basis','target_registered_at',proof->'recorded_at',
  'assignment_state',CASE WHEN EXISTS(SELECT 1 FROM readings r WHERE r.gateway_id=(g).gateway_id::text)
   THEN 'HAS_DATA' ELSE 'WAITING_DATA' END,'control_eligible',false) ORDER BY (g).gateway_code),'[]') INTO rows
 FROM gateways;
 RETURN jsonb_build_object('items',rows,'unit_id',selected_unit,'read_only',true,'has_more',false,'operation',action_value,'minimal_relation',false);
END $function$

$wrapper174$;
 EXECUTE $wrapper174$
CREATE OR REPLACE FUNCTION farm.overview_iot_pre_legacy_alert_102(selected_units uuid[], selected_stations uuid[], selected_metrics integer[])
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
AS $function$
DECLARE previous jsonb;readings jsonb;warnings jsonb;
BEGIN
 -- 先执行原完整公司/基地/塘范围验证。
 previous:=farm.overview_iot_pre_collection_066(selected_units,selected_stations,selected_metrics);
 SELECT coalesce(jsonb_agg(x),'[]') INTO readings FROM jsonb_array_elements(previous->'readings') x
 WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id',x->>'point_id');
 WITH eligible_units AS MATERIALIZED (
  SELECT unit_id,station_id FROM farm.production_units
  WHERE organization_id=farm.company() AND unit_id=ANY(selected_units)
 ), channels AS (
  SELECT u.unit_id,u.station_id,c FROM eligible_units u
  CROSS JOIN LATERAL jsonb_array_elements(farm.collection_current_channels(u.station_id)) c
  WHERE u.unit_id=ANY(selected_units) AND c#>>'{collection_provenance,unit_id}'=u.unit_id::text
   AND (c->>'metric_code')::integer=ANY(selected_metrics)
 ), expected AS (
  SELECT x.*,r.frozen,r.observed_at_ms,r.received_at FROM channels x LEFT JOIN LATERAL(
   SELECT * FROM farm.collection_channel_rows(x.station_id,x.unit_id,NULL,NULL,true,(x.c->>'gateway_id')::uuid,x.c->>'channel_id') LIMIT 1
  ) r ON true
 ) SELECT readings||coalesce(jsonb_agg(c||jsonb_build_object('unit_id',unit_id,'station_id',station_id,
  'observed_at',to_timestamp(observed_at_ms/1000.0),'received_at',received_at,'value_text',frozen->>'value',
  'metric_binding',iot.runtime_metric_reference(frozen),
  'quality',frozen->>'quality','calibration_state',frozen->>'calibration_state','source_type',frozen->>'source_type')),'[]') INTO readings FROM expected;
 WITH eligible_alerts AS MATERIALIZED (
  SELECT a.* FROM iot.alerts a
  JOIN iot.stations st ON st.station_id=a.station_id AND st.organization_id=farm.company()
  WHERE a.status IN ('OPEN','ACKNOWLEDGED')
 ), candidates AS MATERIALIZED (
  SELECT a.*,farm.collection_evidence_target(a.evidence) attribution FROM eligible_alerts a
 ), matched AS (
  SELECT a.alert_id,CASE WHEN a.attribution->>'managed'='true' THEN (a.attribution->>'business_station_id')::uuid ELSE a.station_id END station_id,
   a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   ARRAY(SELECT u.unit_id FROM farm.production_units u WHERE u.unit_id=ANY(selected_units) AND (
    a.attribution->>'managed'='true' AND a.attribution->>'resolution_state'='RESOLVED' AND a.attribution->>'unit_id'=u.unit_id::text
    OR a.attribution->>'managed'='false' AND u.station_id=a.station_id AND (a.evidence->>'unit_id'=u.unit_id::text
     OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=u.unit_id AND b.point_id::text=a.evidence->>'point_id'
      AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at))))) unit_ids
  FROM candidates a WHERE a.attribution->>'managed'='false' OR a.attribution->>'resolution_state'='RESOLVED'
 ) SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.triggered_at DESC,x.alert_id),'[]') INTO warnings
 FROM (SELECT * FROM matched WHERE cardinality(unit_ids)>0 OR station_id=ANY(selected_stations) ORDER BY triggered_at DESC,alert_id LIMIT 100001) x;
 IF jsonb_array_length(readings)>100000 OR jsonb_array_length(warnings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 RETURN jsonb_build_object('readings',readings,'alerts',warnings);
END $function$

$wrapper174$;
 DROP FUNCTION farm.screen_pond_current_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer);
 IF NOT farm._history_contract_ok() OR farm._history_contract_hash() IS DISTINCT FROM original_history_hash THEN
  RAISE EXCEPTION '174 回退改变历史契约或哈希，停止回退'; END IF;
END $migration$;
COMMIT;
