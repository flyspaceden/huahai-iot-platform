-- 098：地块底座第 2 期——按基地读气象站读数（不绑定报告任务）
--   （计划 docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md Task 2 与“数据约定 A”的 098）。
--
--   新函数（属主 huahai_farm_iot_read_owner，只授 huahai_farm_runtime；按 farm.company() 限定在当前公司）：
--   farm.station_weather_rows(selected_station uuid, since_ms bigint, until_ms bigint,
--                             metric_codes integer[] DEFAULT NULL)
--        RETURNS TABLE(event_id uuid, observed_at_ms bigint, received_at timestamptz, frozen jsonb,
--                      provenance jsonb, source_context jsonb)
--        函数体取 farm.quality_report_weather_rows 的现行定义（sql/postgresql/farm/110_*.sql:223；基线快照
--        live_schema_before_20261114.sql 与之相同，sql/baseline/next/ 里没有重定义过），返回列与原函数完全相同；
--        行的筛选条件（指标白名单、配置版本对齐、state='STORED'、归属证明）逐字照抄，只改三处：
--        ① 去掉报告任务和租约的检查，换成“调用人能读这个基地里至少一个在用单元（farm.can_read_unit，
--           单元不限塘或地块）”，不能读报 HUAI_REASON:RESOURCE_NOT_FOUND；
--        ② 测点取 farm.alert_weather_sources 的当前行（不按版本，也不按版本生效时间裁窗口）；没有配置或测点为空
--           返回 0 行；source_context.source_version 取当前行的 version；
--        ③ 去掉数据截止时间（received_at / stored_at / 旧数据导入记录时间 <= cutoff 这几条）；一次最多 8 天
--           （超出报 HUAI_REASON:VALIDATION_FAILED），最多 12000 行（超出时保留最新的 12000 行，仍按
--           observed_at_ms, event_id 升序返回）。
--        其余照旧：since_ms >= 0、until_ms <= 4102444800000、since_ms < until_ms，测点超过 30 个报 VALIDATION_FAILED。
--        ④ 第 4 个参数 metric_codes（可空，默认 NULL = 白名单内全部指标）：不为空时只留指标编码在其中、且仍在上面
--           白名单内的读数；这个筛选在 12000 行上限之前做。原因：白名单 15 项按 30 秒一条上报，24 小时就超过
--           12000 行，截断后雨量只剩最近几小时；调用方（公司侧/保险侧“气象实测”）因此把雨量单独取 24 小时、
--           其余六项只取 6 小时，各自都不会被截断。
--        098 未上线前曾以 3 个参数的签名执行过（本机库）：本文件先删掉旧签名再建新签名，避免两个重载调用时歧义。
--        只返回读数原样（frozen），来源 DEVICE、质量 GOOD 的筛选由调用方做（同原函数）。
--
-- 依赖 077（顺序前置，下面检查）；不依赖 097。不改表结构、不改已有函数、不改数据；不在历史投影函数指纹契约内。
-- 可重复执行。
-- 回退：sql/baseline/next/rollback/098_station_weather_rows_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 前置检查：077 必须已执行
DO $$
BEGIN
  IF to_regclass('iam.insurer_display_accounts') IS NULL
     OR to_regprocedure('farm.insurer_display_view()') IS NULL THEN
    RAISE EXCEPTION '098 被拒绝：077 尚未执行，先执行 077' USING ERRCODE = '55000';
  END IF;
END $$;

-- 098 未上线前的 3 参数旧签名（只可能存在于本机库）：删掉，免得与新签名（第 4 参数有默认值）调用歧义
DROP FUNCTION IF EXISTS farm.station_weather_rows(uuid,bigint,bigint);

CREATE OR REPLACE FUNCTION farm.station_weather_rows(selected_station uuid,since_ms bigint,until_ms bigint,
 metric_codes integer[] DEFAULT NULL)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,
 frozen jsonb,provenance jsonb,source_context jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE points uuid[];source_version bigint;
BEGIN
 -- 098 ①：调用人须能读这个基地里至少一个在用单元（塘或地块）
 IF selected_station IS NULL OR NOT EXISTS(SELECT 1 FROM farm.production_units u
  WHERE u.organization_id=farm.company() AND u.station_id=selected_station AND u.status='ACTIVE'
  AND farm.can_read_unit(u.unit_id)) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 -- 098 ③：一次最多 8 天
 IF since_ms IS NULL OR until_ms IS NULL
 OR since_ms<0 OR until_ms>4102444800000 OR since_ms>=until_ms OR until_ms-since_ms>691200000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 -- 098 ②：测点取气象来源的当前行，不按版本
 SELECT s.observed_point_ids,s.version INTO points,source_version
 FROM farm.alert_weather_sources s WHERE s.organization_id=farm.company() AND s.station_id=selected_station;
 IF cardinality(points)>30 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF coalesce(cardinality(points),0)=0 THEN RETURN; END IF;
 RETURN QUERY
 WITH approved_metrics AS MATERIALIZED (
  SELECT value AS definition FROM jsonb_array_elements(iot.runtime_metric_catalog())
 ), eligible AS MATERIALIZED (
  SELECT e.*,v.node_id AS archived_node,v.station_id AS archived_station,v.payload_hash AS config_digest,
   v.revision,d,c,o,metric.definition AS metric_definition,
   to_jsonb(business)->>'source_type' AS station_source_type,
   to_jsonb(business)->>'data_truth' AS station_data_truth,
   farm.collection_managed(e.gateway_id,d->>'asset_id',d->>'point_id') AS managed
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=selected_station
   AND business.organization_id=technical.organization_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=technical.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  JOIN approved_metrics metric ON metric.definition->>'code'=e.frozen->>'metric_code'
   AND metric.definition->>'unit'=e.frozen->>'unit'
   AND metric.definition->>'value_type' IN('NUMBER','INTEGER')
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE technical.organization_id=farm.company() AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.observed_at_ms>=since_ms AND e.observed_at_ms<until_ms
   AND e.frozen->>'point_id'=ANY(ARRAY(SELECT x::text FROM unnest(points) x))
   AND e.frozen->>'metric_code' ~ '^[1-9][0-9]{4}$'
   -- 098 ④：调用方指定的指标（仍须在下面的白名单内）；在 12000 行上限之前筛
   AND (metric_codes IS NULL OR e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM unnest(metric_codes) x)))
   -- 15项既有环境指标按其固定物理含义共享；不把所有OTHER或水质放进基地环境。
   AND (e.frozen->>'metric_code'=ANY(ARRAY['41101','41102','41103','41104','41105','41107','41108',
     '41111','41112','41115','41116','41117','41118','41119','41120'])
    OR (e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
       unnest(iot.runtime_metric_source_codes('WEATHER_OBSERVED')) x))
     AND iot.metric_execution_contract_valid(metric.definition->'metadata')
     AND metric.definition#>>'{metadata,execution_contract,source_family}'='WEATHER_OBSERVED'
     AND metric.definition#>>'{metadata,execution_contract,wire_schema}'='HH-MQTT-v2'
     AND metric.definition#>>'{metadata,execution_contract,decoder}'='MODBUS_RTU_NUMERIC_V1'
     AND e.frozen->>'metric_source_family'='WEATHER_OBSERVED'
     AND e.frozen->>'metric_version_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     AND e.frozen->>'metric_version' ~ '^[1-9][0-9]*$'
     AND jsonb_typeof(e.frozen->'rule_sources')='array'
     AND (e.frozen->'rule_sources') ? 'WEATHER_OBSERVED'))
   AND NOT e.frozen->>'metric_code'=ANY(ARRAY(SELECT x::text FROM
    unnest(iot.runtime_metric_source_codes('WATER')) x))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN managed THEN farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.config_digest::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer)
   ELSE jsonb_build_object('managed',false,'resolution_state','RESOLVED','basis','ARCHIVED_BASE_CONFIGURATION') END AS attribution
  FROM eligible e
 ), before_actual_history AS MATERIALIZED (
  -- 当前已经纳管不等于旧样本采集时已有实际移动历史；不凭技术base永久兜底。
  SELECT e.*,farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',
    to_timestamp(e.observed_at_ms/1000.0)) AS logical_then
  FROM attributed e WHERE e.managed AND e.attribution->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
   AND NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
    to_timestamp(e.observed_at_ms/1000.0))
 ), historical_proof AS MATERIALIZED (
  SELECT e.event_id,CASE
   WHEN e.logical_then->>'resolution_state'='RESOLVED'
    AND e.logical_then->>'station_id'=selected_station::text
    THEN e.logical_then||jsonb_build_object('business_station_id',selected_station)
   WHEN e.logical_then IS NULL AND NOT EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company()
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))
    THEN (SELECT jsonb_build_object('resolution_state','RESOLVED','business_station_id',selected_station,
      'basis','LEGACY_CONFIRMED','manifest_id',m.manifest_id,'manifest_hash',m.manifest_hash)
     FROM farm.legacy_pond_import_items i JOIN farm.legacy_pond_imports m USING(manifest_id)
     WHERE i.organization_id=farm.company() AND i.station_id=selected_station
      AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text
      AND e.observed_at_ms<=extract(epoch FROM m.cutoff_at)*1000
      AND i.original_identity=farm.screen_pond_channel_identity(e.event_id)
      AND i.original_identity_hash=encode(public.digest(
       convert_to(i.original_identity::text,'UTF8'),'sha256'),'hex'))
   END AS proof
  FROM before_actual_history e
 ), matched AS (
  SELECT DISTINCT ON(e.event_id) e.*,coalesce(p.proof,e.attribution) AS proven
  FROM attributed e LEFT JOIN historical_proof p USING(event_id)
  WHERE (managed AND attribution->>'resolution_state'='RESOLVED'
    AND attribution->>'business_station_id'=selected_station::text)
   OR (NOT managed AND archived_station=selected_station)
   OR p.proof->>'resolution_state'='RESOLVED'
  ORDER BY e.event_id
 ), capped AS (
  -- 098：最多 12000 行，超出时保留最新的（调用方取最新读数和近 24 小时雨量）
  SELECT m.* FROM matched m ORDER BY m.observed_at_ms DESC,m.event_id DESC LIMIT 12000
 )
 SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
  jsonb_build_object('managed',e.managed,'resolution_state','RESOLVED',
   'business_station_id',selected_station,'basis',e.proven->'basis',
   'deployment_period_id',e.proven->'deployment_period_id','deployment_version',e.proven->'deployment_version',
   'installation_period_id',e.proven->'installation_period_id','installation_version',e.proven->'installation_version',
   'effective_from',e.proven->'effective_from','effective_until',e.proven->'effective_until',
   'manifest_id',e.proven->'manifest_id','manifest_hash',e.proven->'manifest_hash',
   'physical_asset_id',e.proven->'physical_asset_id'),
  jsonb_build_object('station_id',selected_station,'source_version',source_version,
   'metric_governance',jsonb_build_object('code',e.metric_definition->'code',
    'unit',e.metric_definition->'unit','value_type',e.metric_definition->'value_type',
    'version_id',e.metric_definition->'version_id','version_no',e.metric_definition->'version_no',
    'execution_contract',e.metric_definition#>'{metadata,execution_contract}'),
   'station_source_type_at_query',e.station_source_type,
   'station_data_truth_at_query',e.station_data_truth,'input_source','WEATHER_OBSERVED')
 FROM capped e ORDER BY e.observed_at_ms,e.event_id;
END $$;
ALTER FUNCTION farm.station_weather_rows(uuid,bigint,bigint,integer[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.station_weather_rows(uuid,bigint,bigint,integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.station_weather_rows(uuid,bigint,bigint,integer[]) TO huahai_farm_runtime;
ALTER FUNCTION farm.station_weather_rows(uuid,bigint,bigint,integer[]) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.station_weather_rows(uuid,bigint,bigint,integer[]) SET jit=off;

COMMIT;
