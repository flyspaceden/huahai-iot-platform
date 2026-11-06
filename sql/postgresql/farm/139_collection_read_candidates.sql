-- 同公司候选先物化；历史范围完整，实时通道按索引验证到首个合法事件。
-- 原始事件、配置、权限与归属解析器均不修改；120冻结指标字段沿实际函数保留。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $migration$
DECLARE definition text;previous_body text;replacement text;screen_definition text;screen_body text;
BEGIN
 SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,previous_body
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=to_regprocedure('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)')
  AND p.prosecdef AND p.provolatile='s' AND l.lanname='sql' AND r.rolname='huahai_farm_iot_read_owner';
 IF definition IS NULL OR md5(btrim(definition,E' \t\n\r'))<>'58b595d059e55bd86d4e05c04854b946' THEN
  RAISE EXCEPTION '139 采样读取函数与核验快照不一致，未修改'; END IF;
 SELECT pg_get_functiondef(p.oid),p.prosrc INTO screen_definition,screen_body
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=to_regprocedure('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)')
  AND p.prosecdef AND p.provolatile='s' AND l.lanname='plpgsql' AND r.rolname='huahai_farm_iot_read_owner';
 IF screen_definition IS NULL OR md5(btrim(screen_definition,E' \t\n\r'))<>'c13a65ccda090df365ea07b6b018c8f3' THEN
  RAISE EXCEPTION '139 大屏采样读取函数与核验快照不一致，未修改'; END IF;
 -- 生产须在事务外并发预建并确认完成；缺索引时的普通创建仅供离线安装。
 IF to_regclass('iot.collection_channel_latest_verified_scan') IS NOT NULL THEN
  IF NOT EXISTS(SELECT 1 FROM pg_index i
   WHERE i.indexrelid=to_regclass('iot.collection_channel_latest_verified_scan')
    AND i.indrelid='iot.channel_ingest'::regclass AND i.indisvalid AND i.indisready AND i.indislive
    AND NOT i.indisunique AND NOT i.indisprimary AND NOT i.indisexclusion AND NOT i.indnullsnotdistinct
    AND i.indnkeyatts=5 AND i.indnatts=5
    AND pg_get_indexdef(i.indexrelid)=$index$CREATE INDEX collection_channel_latest_verified_scan ON iot.channel_ingest USING btree (gateway_id, ((frozen ->> 'channel_id'::text)), ((frozen ->> 'config_revision'::text)), observed_at_ms DESC, event_id DESC) WHERE ((state = 'STORED'::text) AND (stored_at IS NOT NULL))$index$)
  THEN RAISE EXCEPTION '139 同名预建索引的结构或有效状态不匹配，未修改'; END IF;
 ELSE
  -- 066索引缺通道/配置前缀；101索引缺通道和稳定event_id顺序。
  CREATE INDEX collection_channel_latest_verified_scan ON iot.channel_ingest
   (gateway_id,(frozen->>'channel_id'),(frozen->>'config_revision'),observed_at_ms DESC,event_id DESC)
   WHERE state='STORED' AND stored_at IS NOT NULL;
 END IF;
 replacement:=$read$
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
  FROM gateway_bounds bounds JOIN iot.channel_ingest e ON e.gateway_id=bounds.gateway_id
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
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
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
 ), latest_rows AS (
  SELECT accepted.* FROM current_channels cc CROSS JOIN LATERAL (
   SELECT e.*,cc.current_node,cc.current_technical_station,cc.auth_status,cc.gateway_code,cc.gateway_name,
    cc.archived_node,cc.archived_station,cc.archived_payload_hash,cc.revision,
    cc.reported_revision,cc.reported_hash,cc.d,cc.c,cc.o,proof.attribution
   FROM (
    SELECT e.* FROM (
     -- OFFSET 0保留逐样本技术证据屏障；不截断，也不物化全通道历史。
     SELECT e.* FROM iot.channel_ingest e
     WHERE e.gateway_id=cc.gateway_id AND e.frozen->>'channel_id'=cc.c->>'channel_id'
      AND e.frozen->>'config_revision'=cc.revision::text
      AND e.state='STORED' AND e.stored_at IS NOT NULL AND e.observed_at_ms>=cc.lower_ms
      AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
      AND e.station_id=cc.archived_station AND e.frozen->>'station_id'=cc.archived_station::text
      AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=cc.archived_node
      AND e.frozen->>'asset_id'=cc.d->>'asset_id' AND e.frozen->>'point_id'=cc.d->>'point_id'
      AND e.frozen->>'binding_revision'=cc.c->>'binding_revision'
      AND e.frozen->>'metric_code'=cc.o->>'metric_code' AND e.frozen->>'unit'=cc.o->>'unit'
     ORDER BY e.observed_at_ms DESC,e.event_id DESC OFFSET 0
    ) e CROSS JOIN LATERAL (
     SELECT farm.collection_pond_assignment(e.gateway_id,to_timestamp(e.observed_at_ms/1000.0)) assigned OFFSET 0
    ) assignment
    WHERE assignment.assigned->>'station_id'=target::text
    ORDER BY e.observed_at_ms DESC,e.event_id DESC OFFSET 0
   ) e CROSS JOIN LATERAL (
    SELECT farm.resolve_collection_source(e.gateway_id,
     CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
     cc.revision,cc.archived_payload_hash::text,cc.d->>'asset_id',cc.c->>'channel_id',
     (cc.c->>'binding_revision')::bigint,to_timestamp(e.observed_at_ms/1000.0),
     (cc.o->>'metric_code')::integer) attribution OFFSET 0
   ) proof
   WHERE proof.attribution->>'managed'='true' AND proof.attribution->>'resolution_state'='RESOLVED'
    AND proof.attribution->>'business_station_id'=target::text
    AND (selected_unit IS NULL OR proof.attribution->>'unit_id'=selected_unit::text)
    AND proof.attribution->>'is_current'='true'
   ORDER BY e.observed_at_ms DESC,e.event_id DESC FETCH FIRST 1 ROW WITH TIES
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
$read$;
 IF (length(definition)-length(replace(definition,previous_body,'')))/length(previous_body)<>1 THEN
  RAISE EXCEPTION '139 采样读取函数体匹配数量异常，未修改'; END IF;
 EXECUTE replace(definition,previous_body,replacement);
 replacement:=$screen$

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
  SELECT r.* FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric) r
 ), eligible AS MATERIALIZED (
  SELECT e.*,g.auth_status,g.node_id AS current_node,g.station_id AS current_station,g.gateway_code,
   v.node_id AS archived_node,v.station_id AS archived_station,v.revision,v.payload_hash AS config_hash,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.screen_pond_channel_identity(e.event_id) AS identity
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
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
   AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND NOT EXISTS(SELECT 1 FROM managed r WHERE r.event_id=e.event_id)
 ), evidence AS MATERIALIZED (
  SELECT e.*,bindings.unit_count,bindings.only_unit,
   farm.legacy_pond_target(selected_unit,'CHANNEL_EVENT',e.event_id::text) AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',now()) AS logical_now
  FROM eligible e CROSS JOIN LATERAL (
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
     AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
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
$screen$;
 IF (length(screen_definition)-length(replace(screen_definition,screen_body,'')))/length(screen_body)<>1 THEN
  RAISE EXCEPTION '139 大屏采样读取函数体匹配数量异常，未修改'; END IF;
 EXECUTE replace(screen_definition,screen_body,replacement);
END $migration$;
COMMIT;
