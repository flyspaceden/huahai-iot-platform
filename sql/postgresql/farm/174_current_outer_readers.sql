-- 仅实时分支复用173早停读取；旧历史函数/契约与其哈希不变。
BEGIN;
SET LOCAL lock_timeout='1s';
SET LOCAL statement_timeout='30s';
DO $migration$
DECLARE original_history_hash text;
BEGIN
 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION '174 原历史校验未通过'; END IF;
 original_history_hash:=farm._history_contract_hash();
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)')
  AND md5(pg_get_functiondef(p.oid))='5bf2dd12a175fe6082a96439ef58300b' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)='ffd0264f27f52371f403bde20025dd45') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：farm.screen_pond_channel_rows';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.screen_pond_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)')
  AND md5(pg_get_functiondef(p.oid))='03678b394fd21460b889cd4434003c52' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)='c8f9d06f1ddb23d3972e4e375c38022f') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：farm.screen_pond_telemetry';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('admin_rpc.pond_gateway_catalog_for_action(uuid,text)')
  AND md5(pg_get_functiondef(p.oid))='e95de3bfc4b3bceb79007c2f39df4a80' AND p.proowner='huahai_admin_data_rpc_owner'::regrole
  AND md5(p.proacl::text)='853af84584e373bc12437809f742385f') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：admin_rpc.pond_gateway_catalog_for_action';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])')
  AND md5(pg_get_functiondef(p.oid))='dfebf1cea8761321195ed84bf3528565' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)='ffd0264f27f52371f403bde20025dd45') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：farm.overview_iot_pre_legacy_alert_102';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)')
  AND md5(pg_get_functiondef(p.oid))='755636aade639ca94bd2bb5a61724b21' AND p.proowner='huahai_farm_iot_read_owner'::regrole
  AND md5(p.proacl::text)='a606e783c7a97dcff946a2964c5e7f14') THEN
  RAISE EXCEPTION '174 实时外层定义、属主或授权不匹配：farm.collection_current_channel_rows';
 END IF;
 IF to_regprocedure('farm.screen_pond_current_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)') IS NOT NULL THEN RAISE EXCEPTION '174 私有当前大屏读取已存在，停止覆盖'; END IF;
 EXECUTE $clone174$
CREATE OR REPLACE FUNCTION farm.screen_pond_current_channel_rows(selected_unit uuid, since_ms bigint, until_ms bigint, latest_only boolean, selected_gateway uuid DEFAULT NULL::uuid, selected_channel text DEFAULT NULL::text, selected_metric integer DEFAULT NULL::integer)
 RETURNS TABLE(event_id uuid, observed_at_ms bigint, received_at timestamp with time zone, frozen jsonb, provenance jsonb, channel jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $function$

DECLARE target uuid;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT u.station_id INTO target FROM farm.production_units u
 WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit;
 IF latest_only IS NULL OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

 RETURN QUERY
 WITH managed AS MATERIALIZED (
  SELECT r.* FROM farm.collection_current_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric) r
 ), eligible AS MATERIALIZED (
  SELECT e.*,g.auth_status,g.node_id AS current_node,g.station_id AS current_station,g.gateway_code,
   v.node_id AS archived_node,v.station_id AS archived_station,v.revision,v.payload_hash AS config_hash,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.screen_pond_channel_identity(e.event_id) AS identity
  FROM (
   SELECT e.* FROM iot.channel_ingest e
   WHERE NOT latest_only AND e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
    AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
    AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
    AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
    AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   OFFSET 0
  ) e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations s ON s.station_id=e.station_id AND s.organization_id=farm.company()
  JOIN iot.stations current_station ON current_station.station_id=g.station_id
   AND current_station.organization_id=s.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE NOT latest_only AND e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id'
   AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
   AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
   AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND NOT EXISTS(SELECT 1 FROM managed r WHERE r.event_id=e.event_id)
 ), evidence AS MATERIALIZED (
  SELECT e.*,bindings.unit_count,bindings.only_unit,
   CASE WHEN imported_manifest.manifest_id IS NOT NULL THEN jsonb_build_object(
    'manifest_id',imported_manifest.manifest_id,'original_identity',imported_item.original_identity,
    'expected_identity_hash',imported_item.original_identity_hash,'cutoff_at',imported_manifest.cutoff_at)
   END AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   NULL::jsonb AS logical_now
  FROM eligible e
  -- 入口仍执行can_read_unit；每条映射仍同时限定公司、基地、塘、类型和原事件。
  LEFT JOIN LATERAL (
   SELECT i.* FROM farm.legacy_pond_import_items i
   WHERE i.organization_id=farm.company() AND i.station_id=target
    AND i.unit_id=selected_unit AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text
   -- 固定事件键，避免候选行数低估后对每条样本重扫整塘映射。
   OFFSET 0
  ) imported_item ON true
  LEFT JOIN farm.legacy_pond_imports imported_manifest
   ON imported_manifest.manifest_id=imported_item.manifest_id
    AND imported_manifest.organization_id=imported_item.organization_id
    AND imported_manifest.station_id=imported_item.station_id AND imported_manifest.unit_id=imported_item.unit_id
  CROSS JOIN LATERAL (
   SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit
   FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company() AND b.station_id=target
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))
  ) bindings
  WHERE NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
   to_timestamp(e.observed_at_ms/1000.0))
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN unit_count=1 AND only_unit=selected_unit::text THEN 'EXPLICIT_POINT_BINDING'
   WHEN unit_count=0 AND imported IS NOT NULL AND imported->'original_identity'=identity
    AND imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity::text,'UTF8'),'sha256'),'hex')
    AND e.observed_at_ms<=extract(epoch FROM (imported->>'cutoff_at')::timestamptz)*1000
   THEN 'LEGACY_CONFIRMED' END AS basis
  FROM evidence e
  WHERE (logical_then IS NULL OR logical_then->>'resolution_state'='RESOLVED'
    AND logical_then->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR e.auth_status='ACTIVE' AND current_node=archived_node
    AND current_station=archived_station AND reported_revision=revision AND reported_hash=config_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true'
    AND logical_now->>'resolution_state'='RESOLVED' AND logical_now->>'unit_id'=selected_unit::text
    AND logical_now->>'current_gateway_id'=e.gateway_id::text)
 ), legacy_current_config AS MATERIALIZED (
  SELECT g.gateway_id,g.auth_status,g.node_id AS current_node,g.station_id AS current_station,g.gateway_code,
   v.node_id AS archived_node,v.station_id AS archived_station,v.revision,v.payload_hash AS config_hash,
   cs.reported_revision,cs.reported_hash,d,c,o
  FROM iot.gateways g JOIN iot.stations s ON s.station_id=g.station_id AND s.organization_id=farm.company()
  JOIN iot.sensor_configuration_state cs USING(gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE latest_only AND g.station_id=target AND v.station_id=g.station_id AND v.node_id=g.node_id
   AND g.auth_status='ACTIVE' AND cs.reported_hash=v.payload_hash
   AND d->>'enabled'='true' AND c->>'enabled'='true' AND o->>'channel_key'=c->>'channel_key'
   AND (selected_gateway IS NULL OR g.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), legacy_current_channels AS MATERIALIZED (
  SELECT cc.*,logical.proof AS logical_now,newest.observed_at_ms AS newer_ms,newest.event_id AS newer_id
  FROM legacy_current_config cc CROSS JOIN LATERAL (
   SELECT farm.collection_pond_target(cc.gateway_id,cc.d->>'asset_id',now()) proof OFFSET 0
  ) logical LEFT JOIN LATERAL (
   SELECT m.observed_at_ms,m.event_id FROM managed m
   WHERE m.channel->>'gateway_id'=cc.gateway_id::text AND m.channel->>'channel_id'=cc.c->>'channel_id'
   ORDER BY m.observed_at_ms DESC,m.event_id DESC LIMIT 1
  ) newest ON true
  WHERE logical.proof->>'resolution_state'='RESOLVED' AND logical.proof->>'unit_id'=selected_unit::text
   AND logical.proof->>'current_gateway_id'=cc.gateway_id::text
   -- 已开始实际历史后，回到原塘也不能把更早legacy阶段样本复活为当前值。
   AND NOT farm.screen_pond_actual_history_started(cc.gateway_id,cc.d->>'asset_id',cc.d->>'point_id',now())
 ), latest_legacy AS (
  SELECT accepted.* FROM legacy_current_channels cc CROSS JOIN LATERAL (
   SELECT e.*,cc.auth_status,cc.current_node,cc.current_station,cc.gateway_code,cc.archived_node,
    cc.archived_station,cc.revision,cc.config_hash,cc.reported_revision,cc.reported_hash,cc.d,cc.c,cc.o,
    identity.value AS identity,bindings.unit_count,bindings.only_unit,evidence.imported,evidence.logical_then,
    cc.logical_now,decision.basis
   FROM (
    SELECT e.* FROM iot.channel_ingest e
    WHERE e.gateway_id=cc.gateway_id AND e.frozen->>'channel_id'=cc.c->>'channel_id'
     AND e.frozen->>'config_revision'=cc.revision::text AND e.station_id=target
     AND e.state='STORED' AND e.stored_at IS NOT NULL
     AND e.observed_at_ms>=coalesce(cc.newer_ms,'-9223372036854775808'::bigint)
     AND (cc.newer_id IS NULL OR (e.observed_at_ms,e.event_id)>(cc.newer_ms,cc.newer_id))
     AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
   AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
     AND e.frozen->>'station_id'=cc.archived_station::text AND e.frozen->>'gateway_id'=e.gateway_id::text
     AND e.frozen->>'node_id'=cc.archived_node AND e.frozen->>'asset_id'=cc.d->>'asset_id'
     AND e.frozen->>'point_id'=cc.d->>'point_id' AND e.frozen->>'binding_revision'=cc.c->>'binding_revision'
     AND e.frozen->>'metric_code'=cc.o->>'metric_code' AND e.frozen->>'unit'=cc.o->>'unit'
     AND NOT EXISTS(SELECT 1 FROM managed r WHERE r.event_id=e.event_id)
    ORDER BY e.observed_at_ms DESC,e.event_id DESC OFFSET 0
   ) e CROSS JOIN LATERAL (
    SELECT farm.screen_pond_channel_identity(e.event_id) value OFFSET 0
   ) identity CROSS JOIN LATERAL (
    SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit
    FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company() AND b.station_id=target
     AND b.point_id::text=cc.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
     AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))
   ) bindings CROSS JOIN LATERAL (
    SELECT farm.legacy_pond_target(selected_unit,'CHANNEL_EVENT',e.event_id::text) imported,
     farm.collection_pond_target(e.gateway_id,cc.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) logical_then
    OFFSET 0
   ) evidence CROSS JOIN LATERAL (
    SELECT CASE WHEN bindings.unit_count=1 AND bindings.only_unit=selected_unit::text THEN 'EXPLICIT_POINT_BINDING'
     WHEN bindings.unit_count=0 AND evidence.imported IS NOT NULL AND evidence.imported->'original_identity'=identity.value
      AND evidence.imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity.value::text,'UTF8'),'sha256'),'hex')
      AND e.observed_at_ms<=extract(epoch FROM (evidence.imported->>'cutoff_at')::timestamptz)*1000
     THEN 'LEGACY_CONFIRMED' END AS basis OFFSET 0
   ) decision
   WHERE decision.basis IS NOT NULL
    AND NOT farm.screen_pond_actual_history_started(e.gateway_id,cc.d->>'asset_id',cc.d->>'point_id',
     to_timestamp(e.observed_at_ms/1000.0))
    AND (evidence.logical_then IS NULL OR evidence.logical_then->>'resolution_state'='RESOLVED'
     AND evidence.logical_then->>'unit_id'=selected_unit::text)
   ORDER BY e.observed_at_ms DESC,e.event_id DESC FETCH FIRST 1 ROW WITH TIES
  ) accepted
 ), legacy_sources AS (
  SELECT * FROM attributed
  UNION ALL SELECT * FROM latest_legacy
 ), legacy AS (
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
   jsonb_build_object('managed',false,'resolution_state','RESOLVED','unit_id',selected_unit,
    'business_station_id',target,'basis',basis,'is_current',latest_only,
    'manifest_id',CASE WHEN basis='LEGACY_CONFIRMED' THEN imported->'manifest_id' END,
    'control_eligible',false) AS provenance,
   jsonb_build_object('gateway_id',e.gateway_id,'gateway_code',e.gateway_code,
    'gateway_name',CASE WHEN latest_only THEN e.gateway_code ELSE '历史盒子' END,
    'channel_id',e.c->>'channel_id','asset_id',e.d->>'asset_id','point_id',e.d->>'point_id',
    'metric_code',CASE WHEN e.o->>'metric_code' ~ '^[1-9][0-9]{4}$' THEN (e.o->>'metric_code')::integer END,
    'unit',e.o->>'unit','config_revision',e.revision,
    'binding_revision',CASE WHEN e.c->>'binding_revision' ~ '^[1-9][0-9]{0,17}$' THEN (e.c->>'binding_revision')::bigint END,
    'point_name',NULL,'bus_id',e.d->>'bus_id') AS channel
  FROM legacy_sources e WHERE basis IS NOT NULL
 ), combined AS (
  SELECT r.* FROM managed r UNION ALL SELECT r.* FROM legacy r
 ), latest_chosen AS (
  SELECT DISTINCT ON(r.channel->>'gateway_id',r.channel->>'channel_id') r.*
  FROM combined r WHERE latest_only
  ORDER BY r.channel->>'gateway_id',r.channel->>'channel_id',r.observed_at_ms DESC,r.event_id DESC
 )
 SELECT r.* FROM combined r WHERE NOT latest_only
 UNION ALL SELECT r.* FROM latest_chosen r;
END 
$function$

$clone174$;
 ALTER FUNCTION farm.screen_pond_current_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
 REVOKE ALL ON FUNCTION farm.screen_pond_current_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC;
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
  SELECT r.* FROM (
   SELECT current_rows.* FROM farm.screen_pond_current_channel_rows(selected_unit,since_ms,until_ms,latest_only,
    selected_gateway,selected_channel,selected_metric) current_rows WHERE latest_only IS TRUE
   UNION ALL
   SELECT original_rows.* FROM farm.screen_pond_channel_rows(selected_unit,since_ms,until_ms,latest_only,
    selected_gateway,selected_channel,selected_metric) original_rows WHERE latest_only IS NOT TRUE
  ) r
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
  FROM farm.collection_current_channel_rows((item->>'station_id')::uuid,selected_unit,NULL,NULL,true,NULL,NULL,NULL) r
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
   SELECT * FROM farm.collection_current_channel_rows(x.station_id,x.unit_id,NULL,NULL,true,(x.c->>'gateway_id')::uuid,x.c->>'channel_id') LIMIT 1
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
 IF NOT farm._history_contract_ok() OR farm._history_contract_hash() IS DISTINCT FROM original_history_hash THEN
  RAISE EXCEPTION '174 历史契约或哈希发生变化，停止变更';
 END IF;
END $migration$;
COMMIT;
