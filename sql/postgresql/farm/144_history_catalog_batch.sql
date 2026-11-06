-- 全塘历史目录只传所需字段；少量候选沿用原索引路径，结果不截断。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $migration$
DECLARE definition text;previous_body text;replacement text;fallback text;expected record;
BEGIN
 SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,previous_body
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
 WHERE p.oid=to_regprocedure('farm.screen_pond_history_channels(uuid,bigint,bigint)')
  AND p.prosecdef AND p.provolatile='s' AND r.rolname='huahai_farm_iot_read_owner'
  AND 'search_path=pg_catalog, farm, iot'=ANY(p.proconfig)
  AND 'plan_cache_mode=force_generic_plan'=ANY(p.proconfig) AND 'jit=off'=ANY(p.proconfig);
 IF definition IS NULL OR md5(previous_body)<>'8cf48a6c808b1a09a6d7ed3b1750a3c7' THEN
  RAISE EXCEPTION '144 历史目录基线不匹配，未修改'; END IF;
 FOR expected IN SELECT * FROM (VALUES
  ('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)',
   'b18c97ebb991d12c463a8017497bccc7'),
  ('farm.screen_pond_channel_identity(uuid)','92c078192ca75a4a16a1d5d135d6033f')
 ) AS original(signature,source_hash) LOOP
  IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
   WHERE p.oid=to_regprocedure(expected.signature) AND md5(p.prosrc)=expected.source_hash
    AND p.prosecdef AND p.provolatile='s' AND r.rolname='huahai_farm_iot_read_owner') THEN
   RAISE EXCEPTION '144 归属或15键身份定义不匹配，未修改'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM unnest(ARRAY[
  'farm.screen_pond_actual_history_started(uuid,text,text,timestamp with time zone)',
  'farm.collection_pond_target(uuid,text,timestamp with time zone)'
 ]) signature WHERE NOT EXISTS(SELECT 1 FROM pg_proc p
  WHERE p.oid=to_regprocedure(signature) AND p.provolatile='s')) THEN
  RAISE EXCEPTION '144 归属证明不再为STABLE，未修改'; END IF;
 fallback:=substring(previous_body FROM position(' WITH rows AS MATERIALIZED (' IN previous_body)
  FOR position(E'\nEND ' IN previous_body)-position(' WITH rows AS MATERIALIZED (' IN previous_body));
 replacement:=$catalog$
DECLARE result jsonb;row_count integer;target uuid;candidate_count integer;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF since_ms IS NULL OR until_ms IS NULL OR since_ms NOT BETWEEN 0 AND 4102444800000
  OR until_ms NOT BETWEEN 0 AND 4102444800000 OR since_ms>=until_ms
  OR until_ms-since_ms>2678400000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT station_id INTO target FROM farm.production_units
 WHERE unit_id=selected_unit AND organization_id=farm.company();
 -- 门槛仅选执行计划：实测953/764条时原索引更快；两条路径都读取完整窗口。
 SELECT count(*) INTO candidate_count FROM (
  SELECT 1 FROM iot.channel_ingest WHERE station_id=target AND state='STORED' AND stored_at IS NOT NULL
   AND observed_at_ms>=since_ms AND observed_at_ms<until_ms LIMIT 1025
 ) candidates;
 IF candidate_count<=1024 THEN
__ORIGINAL_CATALOG__
 END IF;
WITH managed AS MATERIALIZED (
 SELECT r.channel->>'gateway_id' gateway_id,r.channel->>'channel_id' channel_id,r.channel->>'point_id' point_id,
 (r.channel->>'metric_code')::integer metric_code,r.channel->>'unit' unit,r.provenance->>'physical_asset_id' physical_asset_id,
 r.channel->>'asset_id' asset_id,r.observed_at_ms,r.frozen->>'source_type' source_type,r.event_id
 FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,false,NULL,NULL,NULL) r
), raw AS MATERIALIZED (
 SELECT e.event_id,e.gateway_id,e.station_id,e.observed_at_ms,f.config_revision,
 f.station_id frozen_station,f.gateway_id frozen_gateway,f.node_id,f.asset_id,f.point_id,f.channel_id,
 f.binding_revision,f.metric_code metric_value,f.metric_code#>>'{}' metric_code,f.unit,f.source_type
 FROM iot.channel_ingest e CROSS JOIN LATERAL jsonb_to_record(
  CASE WHEN jsonb_typeof(e.frozen)='object' THEN e.frozen ELSE '{}'::jsonb END
 ) f(config_revision text,station_id text,gateway_id text,node_id text,asset_id text,point_id text,
     channel_id text,binding_revision text,metric_code jsonb,unit text,source_type text)
 WHERE e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
 AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
 AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
 AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
), refs AS MATERIALIZED (
 -- 只合并配置引用，展开后的设备/通道/输出行不去重。
 SELECT DISTINCT gateway_id,config_revision FROM raw
), configs AS MATERIALIZED (
 SELECT g.gateway_id,v.station_id,v.node_id,v.revision::text revision,s.organization_id,v.payload_hash::text config_hash,
 d->>'asset_id' asset_id,d->>'point_id' point_id,c->>'channel_id' channel_id,
 c->>'binding_revision' binding_revision,o->>'metric_code' metric_code,o->>'unit' unit
 FROM refs JOIN iot.sensor_configuration_versions v ON v.gateway_id=refs.gateway_id AND v.revision::text=refs.config_revision
 JOIN iot.gateways g ON g.gateway_id=v.gateway_id
 JOIN iot.stations s ON s.station_id=v.station_id AND s.organization_id=farm.company()
 JOIN iot.stations current_station ON current_station.station_id=g.station_id AND current_station.organization_id=s.organization_id
 LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
 CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
 WHERE v.station_id=target AND o->>'channel_key'=c->>'channel_key'
), technical AS MATERIALIZED (
 SELECT e.*,cc.organization_id,cc.revision,cc.config_hash,jsonb_build_array(e.gateway_id,e.asset_id,e.point_id,e.observed_at_ms) scope_key
 FROM raw e JOIN configs cc ON cc.gateway_id=e.gateway_id AND cc.revision=e.config_revision
 WHERE e.station_id=cc.station_id AND e.frozen_station=cc.station_id::text AND e.frozen_gateway=e.gateway_id::text
 AND e.node_id=cc.node_id AND e.asset_id=cc.asset_id AND e.point_id=cc.point_id
 AND e.channel_id=cc.channel_id AND e.binding_revision=cc.binding_revision
 AND cc.metric_code=e.metric_code AND cc.unit=e.unit
 AND NOT EXISTS(SELECT 1 FROM managed m WHERE m.event_id=e.event_id)
), position_refs AS MATERIALIZED (
 -- 同一SQL内复用相同入参的STABLE证明，随后回接全部原事件。
 SELECT DISTINCT scope_key,gateway_id,asset_id,point_id,observed_at_ms FROM technical
), safe_refs AS MATERIALIZED (
 SELECT * FROM position_refs p WHERE NOT farm.screen_pond_actual_history_started(p.gateway_id,p.asset_id,p.point_id,to_timestamp(p.observed_at_ms/1000.0))
), proofs AS MATERIALIZED (
 SELECT p.scope_key,bindings.unit_count=1 explicit_binding
 FROM safe_refs p CROSS JOIN LATERAL (
 SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit FROM farm.unit_point_bindings b
 WHERE b.organization_id=farm.company() AND b.station_id=target AND b.point_id::text=p.point_id
 AND b.valid_from<=to_timestamp(p.observed_at_ms/1000.0) AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(p.observed_at_ms/1000.0))
 ) bindings CROSS JOIN LATERAL (
 SELECT farm.collection_pond_target(p.gateway_id,p.asset_id,to_timestamp(p.observed_at_ms/1000.0)) AS logical_then OFFSET 0
 ) logical WHERE (logical_then IS NULL OR logical_then->>'resolution_state'='RESOLVED' AND logical_then->>'unit_id'=selected_unit::text)
 AND (bindings.unit_count=0 OR bindings.unit_count=1 AND bindings.only_unit=selected_unit::text)
), scoped AS MATERIALIZED (
 -- IS TRUE保留WHERE的NULL语义，并固定哈希子计划，避免误估一行后反复扫描。
 SELECT e.*,e.scope_key IN(SELECT scope_key FROM proofs WHERE explicit_binding) explicit_binding
 FROM technical e WHERE (e.scope_key IN(SELECT scope_key FROM proofs)) IS TRUE
), event_keys AS MATERIALIZED (
 SELECT DISTINCT event_id::text resource_id FROM scoped
), mapping AS MATERIALIZED (
 SELECT i.resource_id,i.original_identity,i.original_identity_hash,m.cutoff_at
 FROM farm.legacy_pond_import_items i
 JOIN farm.legacy_pond_imports m ON m.manifest_id=i.manifest_id AND m.organization_id=i.organization_id
 AND m.station_id=i.station_id AND m.unit_id=i.unit_id
 WHERE i.organization_id=farm.company() AND i.station_id=target AND i.unit_id=selected_unit AND i.kind='CHANNEL_EVENT'
 AND (i.resource_id IN(SELECT resource_id FROM event_keys)) IS TRUE
), compared AS MATERIALIZED (
 SELECT e.*,i.resource_id mapped_id,i.original_identity,i.original_identity_hash,i.cutoff_at,
 CASE WHEN NOT e.explicit_binding AND i.resource_id IS NOT NULL THEN jsonb_build_object(
 'event_id',e.event_id::text,'organization_id',e.organization_id::text,'station_id',e.station_id::text,
 'gateway_id',e.gateway_id::text,'node_id',e.node_id,'asset_id',e.asset_id,'point_id',e.point_id,
 'channel_id',e.channel_id,'binding_revision',e.binding_revision,'config_revision',e.revision,
 'config_hash',e.config_hash,'metric_code',e.metric_value,'unit',e.unit,'observed_at_ms',e.observed_at_ms,
 'source_type',e.source_type) END identity
 FROM scoped e LEFT JOIN mapping i ON i.resource_id=e.event_id::text
), accepted AS (
 SELECT e.gateway_id::text gateway_id,e.channel_id,e.point_id,
 CASE WHEN e.metric_code ~ '^[1-9][0-9]{4}$' THEN e.metric_code::integer END metric_code,e.unit,
 NULL::text physical_asset_id,e.asset_id,e.observed_at_ms,e.source_type
 FROM compared e WHERE explicit_binding OR mapped_id IS NOT NULL AND e.original_identity=e.identity
 AND e.original_identity_hash=encode(public.digest(convert_to(e.identity::text,'UTF8'),'sha256'),'hex')
 AND e.observed_at_ms<=extract(epoch FROM e.cutoff_at)*1000
), all_rows AS (
 SELECT gateway_id,channel_id,point_id,metric_code,unit,physical_asset_id,asset_id,observed_at_ms,source_type FROM managed
 UNION ALL SELECT * FROM accepted
), identities AS (
 SELECT gateway_id,channel_id,point_id,metric_code,unit,physical_asset_id,asset_id,
 min(observed_at_ms) first_ms,max(observed_at_ms) last_ms,jsonb_agg(DISTINCT source_type) source_types
 FROM all_rows GROUP BY gateway_id,channel_id,point_id,metric_code,unit,physical_asset_id,asset_id
), labeled AS (
 SELECT jsonb_build_object('gateway_id',i.gateway_id,'channel_id',i.channel_id,'point_id',i.point_id,
 'metric_code',i.metric_code,'unit',i.unit,'name',coalesce(m.name,'指标待核对'),'point_name',NULL,
 'physical_asset_id',i.physical_asset_id,'asset_id',i.asset_id,'first_observed_at',to_timestamp(i.first_ms/1000.0),
 'last_observed_at',to_timestamp(i.last_ms/1000.0),'source_types',i.source_types,'read_only',true) item
 FROM identities i LEFT JOIN iot.metric_definitions m ON m.code=i.metric_code
) SELECT count(*),coalesce(jsonb_agg(item ORDER BY item->>'gateway_id',item->>'channel_id',item->>'point_id',
 item->>'physical_asset_id',item->>'asset_id',item->>'unit'),'[]'::jsonb) INTO row_count,result FROM labeled;
 IF row_count>1000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN result;
END 
$catalog$;
 replacement:=replace(replacement,'__ORIGINAL_CATALOG__',fallback);
 EXECUTE replace(definition,previous_body,replacement);
END $migration$;
COMMIT;

