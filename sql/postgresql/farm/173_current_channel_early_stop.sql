-- 当前读数独立优化；保留原历史函数、历史校验及所有采样核验。
BEGIN;
SET LOCAL lock_timeout='1s';
SET LOCAL statement_timeout='30s';
DO $migration$
DECLARE definition text;history_hash text;old_owner oid;old_acl aclitem[];old_config text[];
BEGIN
 IF md5(pg_get_functiondef('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM 'b7c3d60720558ad587fceae36ea017ab' OR NOT farm._history_contract_ok() THEN
  RAISE EXCEPTION '173 原采样归属或历史校验定义不匹配，停止变更';
 END IF;
 history_hash:=farm._history_contract_hash();
 SELECT proowner,proacl,proconfig INTO old_owner,old_acl,old_config FROM pg_proc WHERE oid='admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure;
 IF md5(pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '6351bcd714abe07fba4acc129b81f354'
 OR to_regprocedure('farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)') IS NOT NULL THEN
  RAISE EXCEPTION '173 当前读数优化前置定义不匹配，停止覆盖';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_index WHERE indexrelid=to_regclass('iot.collection_channel_latest_verified_scan') AND indisvalid AND indisready AND indislive) THEN
  RAISE EXCEPTION '173 当前通道索引尚未就绪，停止变更';
 END IF;
 EXECUTE $helper$
CREATE OR REPLACE FUNCTION farm.collection_current_channel_rows(target uuid, selected_unit uuid, since_ms bigint, until_ms bigint, latest_only boolean, selected_gateway uuid DEFAULT NULL::uuid, selected_channel text DEFAULT NULL::text, selected_metric integer DEFAULT NULL::integer)
 RETURNS TABLE(event_id uuid, observed_at_ms bigint, received_at timestamp with time zone, frozen jsonb, provenance jsonb, channel jsonb)
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $function$
 WITH gateway_scope AS MATERIALIZED (
  SELECT g.gateway_id FROM iot.gateways g
  JOIN iot.stations technical ON technical.station_id=g.station_id
  JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
  JOIN iot.organizations org ON org.organization_id=business.organization_id AND org.status='ACTIVE'
  WHERE business.status='ACTIVE'
   AND (business.organization_id=farm.company() OR (farm.company() IS NULL
    AND session_user<>'huahai_farm_runtime'
    AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'))
   AND (selected_gateway IS NULL OR g.gateway_id=selected_gateway)
 ), gateway_bounds AS MATERIALIZED (
  SELECT g.gateway_id,CASE WHEN plan.target_id IS NULL THEN '-9223372036854775808'::bigint
   ELSE greatest('-9223372036854775808'::numeric,least('9223372036854775807'::numeric,
    floor(extract(epoch FROM least(plan.recorded_at,periods.first_from))*1000)))::bigint END lower_ms
  FROM gateway_scope g LEFT JOIN farm.gateway_pond_targets plan USING(gateway_id)
  LEFT JOIN LATERAL (
   SELECT min(p.valid_from) first_from FROM farm.gateway_deployment_periods p
   JOIN farm.collection_resources r ON r.kind='GATEWAY' AND r.id=p.gateway_id AND r.timeline_version=p.version
   WHERE p.gateway_id=g.gateway_id
  ) periods ON true
 ), source_eligible AS MATERIALIZED (
  SELECT e.*,g.node_id AS current_node,g.station_id AS current_technical_station,g.auth_status,g.gateway_code,
   to_jsonb(g)->>'display_name' AS gateway_name,v.node_id AS archived_node,v.station_id AS archived_station,
   v.payload_hash AS archived_payload_hash,v.revision,cs.reported_revision,cs.reported_hash,d,c,o
  FROM gateway_bounds bounds CROSS JOIN LATERAL (
   SELECT e.* FROM iot.channel_ingest e
   WHERE latest_only IS FALSE AND e.gateway_id=bounds.gateway_id
    AND e.state='STORED' AND e.stored_at IS NOT NULL AND e.observed_at_ms>=bounds.lower_ms
    AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
    AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
    AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
    AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   OFFSET 0
  ) e
  JOIN iot.gateways g ON g.gateway_id=e.gateway_id
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=business.organization_id
  JOIN iot.organizations org ON org.organization_id=business.organization_id AND org.status='ACTIVE'
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE latest_only IS FALSE AND e.observed_at_ms>=bounds.lower_ms
   AND e.state='STORED' AND e.stored_at IS NOT NULL AND business.status='ACTIVE'
  AND (business.organization_id=farm.company() OR (farm.company() IS NULL
   AND session_user<>'huahai_farm_runtime'
   AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'))
   AND farm.collection_managed(e.gateway_id,d->>'asset_id')
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (NOT latest_only OR g.auth_status='ACTIVE' AND g.node_id=v.node_id AND g.station_id=v.station_id
    AND cs.reported_revision=v.revision AND cs.reported_hash=v.payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
   AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), eligible AS MATERIALIZED (
  -- 严格公司解析器只接收已经物化的本公司候选，禁止优化器重排到全表。
  SELECT e.* FROM source_eligible e
  WHERE farm.collection_pond_assignment(e.gateway_id,to_timestamp(e.observed_at_ms/1000.0))->>'station_id'=target::text
 ), candidates AS MATERIALIZED (
  SELECT e.*,farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.archived_payload_hash::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer) AS attribution
  FROM eligible e
 ), resolved AS (
  SELECT * FROM candidates WHERE attribution->>'managed'='true'
   AND attribution->>'resolution_state'='RESOLVED' AND attribution->>'business_station_id'=target::text
   AND (selected_unit IS NULL OR attribution->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR attribution->>'is_current'='true' AND auth_status='ACTIVE'
    AND current_node=archived_node AND current_technical_station=archived_station
    AND reported_revision=revision AND reported_hash=archived_payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
 ), current_channels AS MATERIALIZED (
  SELECT g.gateway_id,g.node_id AS current_node,g.station_id AS current_technical_station,
   g.auth_status,g.gateway_code,to_jsonb(g)->>'display_name' AS gateway_name,
   v.node_id AS archived_node,v.station_id AS archived_station,v.payload_hash AS archived_payload_hash,
   v.revision,cs.reported_revision,cs.reported_hash,d,c,o,bounds.lower_ms
  FROM gateway_bounds bounds JOIN iot.gateways g USING(gateway_id)
  JOIN iot.sensor_configuration_state cs USING(gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE latest_only IS NOT FALSE AND g.auth_status='ACTIVE'
   AND g.node_id=v.node_id AND g.station_id=v.station_id AND cs.reported_hash=v.payload_hash
   AND d->>'enabled'='true' AND c->>'enabled'='true'
   AND o->>'channel_key'=c->>'channel_key' AND farm.collection_managed(g.gateway_id,d->>'asset_id')
   AND (selected_gateway IS NULL OR g.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), current_period_channels AS MATERIALIZED (
  SELECT cc.*,CASE WHEN proof.current_value->>'resolution_state'='RESOLVED'
    AND proof.current_value->>'is_current'='true' AND proof.current_value->>'effective_from' IS NOT NULL
   THEN greatest('-9223372036854775808'::numeric,least('9223372036854775807'::numeric,
    floor(extract(epoch FROM (proof.current_value->>'effective_from')::timestamptz)*1000)))::bigint
   ELSE '-9223372036854775808'::bigint END current_lower_ms
  FROM current_channels cc CROSS JOIN LATERAL (
   SELECT farm.resolve_collection_source(cc.gateway_id,1,cc.revision,cc.archived_payload_hash::text,
    cc.d->>'asset_id',cc.c->>'channel_id',(cc.c->>'binding_revision')::bigint,now(),
    (cc.o->>'metric_code')::integer) current_value OFFSET 0
  ) proof
  -- 已证明属于别塘的当前时段不能提供本塘latest；未知证明仍走原逐样本验证。
  WHERE CASE WHEN proof.current_value->>'resolution_state'='RESOLVED'
    AND proof.current_value->>'is_current'='true' THEN
    proof.current_value->>'business_station_id'=target::text
    AND (selected_unit IS NULL OR proof.current_value->>'unit_id'=selected_unit::text)
   ELSE true END
 ), latest_rows AS (
  SELECT accepted.* FROM current_period_channels cc CROSS JOIN LATERAL (
   SELECT (e._current_ingest_row).*,cc.current_node,cc.current_technical_station,cc.auth_status,cc.gateway_code,cc.gateway_name,
    cc.archived_node,cc.archived_station,cc.archived_payload_hash,cc.revision,
    cc.reported_revision,cc.reported_hash,cc.d,cc.c,cc.o,proof.attribution
   FROM (
    SELECT e.* FROM (
     -- 通道/配置/时间索引先确定有序候选；技术证据在屏障外逐条核验。
     -- 不对原始样本提前LIMIT：坏的新样本不能遮住前一条合法读数。
     SELECT e.* FROM (
      SELECT e AS _current_ingest_row,e.*,e.frozen->>'channel_id' AS _current_channel_sort,e.frozen->>'config_revision' AS _current_revision_sort FROM iot.channel_ingest e
      WHERE e.gateway_id=cc.gateway_id AND e.frozen->>'channel_id'=cc.c->>'channel_id'
       AND e.frozen->>'config_revision'=cc.revision::text
       AND e.state='STORED' AND e.stored_at IS NOT NULL AND e.observed_at_ms>=cc.lower_ms
       AND e.observed_at_ms>=cc.current_lower_ms
       AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
       AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
       AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
       AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
      ORDER BY e.gateway_id,_current_channel_sort,_current_revision_sort,e.observed_at_ms DESC,e.event_id DESC OFFSET 0
     ) e
     WHERE e.gateway_id=cc.gateway_id AND e._current_channel_sort=cc.c->>'channel_id'
      AND e._current_revision_sort=cc.revision::text
      AND e.station_id=cc.archived_station AND e.frozen->>'station_id'=cc.archived_station::text
      AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=cc.archived_node
      AND e.frozen->>'asset_id'=cc.d->>'asset_id' AND e.frozen->>'point_id'=cc.d->>'point_id'
      AND e.frozen->>'binding_revision'=cc.c->>'binding_revision'
      AND e.frozen->>'metric_code'=cc.o->>'metric_code' AND e.frozen->>'unit'=cc.o->>'unit'
     ORDER BY e.gateway_id,e._current_channel_sort,e._current_revision_sort,e.observed_at_ms DESC,e.event_id DESC OFFSET 0
    ) e CROSS JOIN LATERAL (
     SELECT farm.collection_pond_assignment(e.gateway_id,to_timestamp(e.observed_at_ms/1000.0)) assigned OFFSET 0
    ) assignment
    WHERE assignment.assigned->>'station_id'=target::text
    AND e.gateway_id=cc.gateway_id AND e._current_channel_sort=cc.c->>'channel_id'
    AND e._current_revision_sort=cc.revision::text
    ORDER BY e.gateway_id,e._current_channel_sort,e._current_revision_sort,e.observed_at_ms DESC,e.event_id DESC OFFSET 0
   ) e CROSS JOIN LATERAL (
    SELECT farm.resolve_collection_source(e.gateway_id,
     CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
     cc.revision,cc.archived_payload_hash::text,cc.d->>'asset_id',cc.c->>'channel_id',
     (cc.c->>'binding_revision')::bigint,to_timestamp(e.observed_at_ms/1000.0),
     (cc.o->>'metric_code')::integer) attribution OFFSET 0
   ) proof
   WHERE proof.attribution->>'managed'='true' AND proof.attribution->>'resolution_state'='RESOLVED'
    AND e.gateway_id=cc.gateway_id AND e._current_channel_sort=cc.c->>'channel_id'
    AND e._current_revision_sort=cc.revision::text
    AND proof.attribution->>'business_station_id'=target::text
    AND (selected_unit IS NULL OR proof.attribution->>'unit_id'=selected_unit::text)
    AND proof.attribution->>'is_current'='true'
   ORDER BY e.gateway_id,e._current_channel_sort,e._current_revision_sort,e.observed_at_ms DESC,e.event_id DESC FETCH FIRST 1 ROW WITH TIES
  ) accepted
 ), chosen AS (
  SELECT * FROM resolved
  UNION ALL SELECT * FROM latest_rows
 )
 SELECT r.event_id,r.observed_at_ms,r.received_at,
  jsonb_build_object('gateway_id',r.gateway_id,'node_id',r.archived_node,
   'station_id',target,'technical_station_id',r.archived_station,
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','channel_id',r.c->>'channel_id',
   'channel_key',r.c->>'channel_key','metric_code',(r.o->>'metric_code')::integer,'unit',r.o->>'unit',
   'config_epoch',r.frozen->'config_epoch','config_revision',r.revision,
   'binding_revision',(r.c->>'binding_revision')::bigint,'value',r.frozen->'value',
   'quality',r.frozen->'quality','source_type',r.frozen->'source_type',
   'calibration_state',r.frozen->'calibration_state','control_eligible',CASE WHEN r.attribution->>'basis'='ACTUAL_DEPLOYMENT' THEN r.frozen->'control_eligible' ELSE 'false'::jsonb END,
   'interval_seconds',r.frozen->'interval_seconds','observed_at_ms',r.observed_at_ms)
   || coalesce((SELECT jsonb_object_agg(item.key,item.value) FROM jsonb_each(r.frozen) item
    WHERE item.key=ANY(ARRAY['metric_version_id','metric_version','catalog_hash','metric_semantic_hash',
     'metric_name','metric_unit','metric_source_family','rule_sources']::text[])),'{}'::jsonb),r.attribution,
  jsonb_build_object('gateway_id',r.gateway_id,'gateway_code',r.gateway_code,
   'gateway_name',coalesce(r.gateway_name,r.gateway_code),'channel_id',r.c->>'channel_id',
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','bus_id',r.d->>'bus_id',
   'modbus_address',(r.d->>'modbus_address')::integer,'metric_code',(r.o->>'metric_code')::integer,
   'unit',r.o->>'unit','config_revision',r.revision,'binding_revision',(r.c->>'binding_revision')::bigint,
   'collection_provenance',r.attribution)
 FROM chosen r
$function$;
$helper$;
 ALTER FUNCTION farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
 REVOKE ALL ON FUNCTION farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC;
 GRANT EXECUTE ON FUNCTION farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) TO huahai_admin_data_rpc_owner;
 SELECT pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure) INTO definition;
 IF (length(definition)-length(replace(definition,'farm.collection_channel_rows(','')))/length('farm.collection_channel_rows(')<>1 THEN
  RAISE EXCEPTION '173 当前读数调用位置不匹配，已回滚';
 END IF;
 EXECUTE replace(definition,'farm.collection_channel_rows(','farm.collection_current_channel_rows(');
 IF md5(pg_get_functiondef('farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '755636aade639ca94bd2bb5a61724b21'
 OR md5(pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '04a379975cda2c6a98a90c8ffdf07d5c' THEN
  RAISE EXCEPTION '173 当前读数优化结果不匹配，已回滚';
 END IF;
 IF md5(pg_get_functiondef('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM 'b7c3d60720558ad587fceae36ea017ab'
 OR NOT farm._history_contract_ok() OR farm._history_contract_hash() IS DISTINCT FROM history_hash THEN
  RAISE EXCEPTION '173 原采样归属或历史校验发生变化，已回滚';
 END IF;
 IF EXISTS(SELECT 1 FROM pg_proc WHERE oid='admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure AND (proowner IS DISTINCT FROM old_owner OR proacl IS DISTINCT FROM old_acl OR proconfig IS DISTINCT FROM old_config)) THEN
  RAISE EXCEPTION '173 当前读数入口权限或配置发生变化，已回滚';
 END IF;
END $migration$;
COMMIT;
