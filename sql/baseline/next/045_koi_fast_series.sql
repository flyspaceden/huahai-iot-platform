-- 045：锦鲤通道——曲线快速读取（性能；设计依据 /private/tmp/claude-501/koi16/perf-report.md 的实测）。
--   新增 farm.koi_unit_telemetry(unit, metric, since_ms, until_ms, gateway, channel, buckets)：
--     锦鲤看板 / 指标详情 / 每日摘要取“某一路探头的分段序列”专用，结果与
--     farm.iot_unit_telemetry(unit, metric, since_ms, until_ms, false, gateway, channel, buckets) 结果完全相同（返回的 jsonb 相等）。
--   farm.iot_unit_telemetry 及其调用链（screen_pond_telemetry / screen_pond_channel_rows / collection_channel_rows）一字不改，
--   水产公司的曲线、大屏、历史投影照旧走原函数。
--   规则（权限、两条来源、绑定有效期、受管登记、配置版本、按段取最新、返回列）全部沿用原函数，只换取数方式：
--     1. 只按“盒子 + 通道 + 配置版本”走已有索引 collection_channel_latest_verified_scan 取这一路的原始行
--        （原函数按盒子 / 基地扫全部通道）；
--     2. 原函数逐行调用的归属判断（collection_managed / collection_pond_assignment / resolve_collection_source /
--        collection_pond_target / screen_pond_actual_history_started / 测点绑定计数）只依赖“读数时间与登记表里若干时间点的先后”，
--        在相邻两个时间点之间结果不变。先收集这些时间点（部署 / 安装期间起止、计划登记时间、配置创建时间、测点绑定起止），
--        把时间范围切成小段；每段每种冻结身份只挑一条真实读数，用原函数原样判断一次，再把结论套回这一段的全部读数；
--     3. 导入清单（LEGACY_CONFIRMED）是逐条事件的，仍逐条判断（只对导入清单里有的事件算身份指纹）；
--     4. 最后照原函数按段 DISTINCT ON 取最新一条，只对选中的 ≤500 行拼装输出（同 collection_telemetry_item 与原函数补名称 / 地址）。
--   不传盒子 / 通道时（锦鲤不会这样调）直接转调原函数。
--   属主、SECURITY DEFINER、search_path 与 farm.iot_unit_telemetry 相同（huahai_farm_iot_read_owner）；只授 EXECUTE 给 huahai_farm_runtime。
--   本函数必须保持 STABLE：函数内的多条语句（受管下界、时间点、取数与判断）共用调用方的同一个快照；
--   改成 VOLATILE 后每条语句各取新快照，中途有登记 / 读数写入时各步看到的数据不一致，会破坏与原函数的等价性。
--   函数内 work_mem=32MB：30 天一路约 9 万行在内存里分组，不写临时盘（单次调用峰值见 docs/DEPLOYMENT.md 10.22）。
-- 不涉及历史投影函数指纹契约（新函数不在 sql/postgresql/farm/150*、159*、160* 的契约清单内，也不重定义清单里的任何函数）。
-- 只加函数、不动数据，可重复执行。回退：sql/baseline/next/rollback/045_koi_fast_series_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE OR REPLACE FUNCTION farm.koi_unit_telemetry(selected_unit uuid, selected_metric integer, since_ms bigint,
  until_ms bigint, selected_gateway uuid, selected_channel text, selected_buckets integer DEFAULT 200)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_custom_plan'
 SET jit TO 'off'
 SET work_mem TO '32MB'
AS $function$
DECLARE target uuid;lower_ms bigint;breaks timestamptz[];identity_count integer;row_count integer;
DECLARE readings jsonb;result jsonb;
BEGIN
 -- 入口校验：与 farm.iot_unit_telemetry(…, latest_only=false, …) 同序同文
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT station_id INTO target FROM farm.production_units
 WHERE unit_id=selected_unit AND organization_id=farm.company();
 IF selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000)
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_gateway IS NULL THEN
  RETURN farm.iot_unit_telemetry(selected_unit,selected_metric,since_ms,until_ms,false,NULL,NULL,selected_buckets);
 END IF;

 -- 受管来源的盒子范围与下界（collection_channel_rows 的 gateway_scope / gateway_bounds 原样）；不在范围内则受管来源为空
 WITH gateway_scope AS MATERIALIZED (
  SELECT g.gateway_id FROM iot.gateways g
  JOIN iot.stations technical ON technical.station_id=g.station_id
  JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
  JOIN iot.organizations org ON org.organization_id=business.organization_id AND org.status='ACTIVE'
  WHERE business.status='ACTIVE'
   AND (business.organization_id=farm.company() OR (farm.company() IS NULL
    AND session_user<>'huahai_farm_runtime'
    AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'))
   AND g.gateway_id=selected_gateway
 )
 SELECT CASE WHEN plan.target_id IS NULL THEN '-9223372036854775808'::bigint
   ELSE greatest('-9223372036854775808'::numeric,least('9223372036854775807'::numeric,
    floor(extract(epoch FROM least(plan.recorded_at,periods.first_from))*1000)))::bigint END
 INTO lower_ms
 FROM gateway_scope g LEFT JOIN farm.gateway_pond_targets plan USING(gateway_id)
 LEFT JOIN LATERAL (
  SELECT min(p.valid_from) first_from FROM farm.gateway_deployment_periods p
  JOIN farm.collection_resources r ON r.kind='GATEWAY' AND r.id=p.gateway_id AND r.timeline_version=p.version
  WHERE p.gateway_id=g.gateway_id
 ) periods ON true;

 -- 归属判断会比较的全部登记时间点（取超集：多切几段不影响结果，只多判断几次）
 WITH assets(id) AS (
  SELECT a.physical_asset_id FROM farm.physical_sensor_assets a WHERE a.origin_gateway_id=selected_gateway
  UNION SELECT p.physical_asset_id FROM farm.sensor_installation_periods p WHERE p.gateway_id=selected_gateway
  UNION SELECT c.physical_asset_id FROM farm.sensor_channel_instances c WHERE c.gateway_id=selected_gateway
 ), gateways(id) AS (
  SELECT selected_gateway
  UNION SELECT p.gateway_id FROM farm.sensor_installation_periods p WHERE p.physical_asset_id IN (SELECT id FROM assets)
 ), points(id) AS (
  SELECT DISTINCT device->>'point_id' FROM iot.sensor_configuration_versions v
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
  WHERE v.gateway_id IN (SELECT id FROM gateways)
 ), moments(at) AS (
  SELECT p.valid_from FROM farm.gateway_deployment_periods p WHERE p.gateway_id IN (SELECT id FROM gateways)
  UNION SELECT p.valid_until FROM farm.gateway_deployment_periods p WHERE p.gateway_id IN (SELECT id FROM gateways)
  UNION SELECT p.valid_from FROM farm.sensor_installation_periods p
   WHERE p.gateway_id IN (SELECT id FROM gateways) OR p.physical_asset_id IN (SELECT id FROM assets)
  UNION SELECT p.valid_until FROM farm.sensor_installation_periods p
   WHERE p.gateway_id IN (SELECT id FROM gateways) OR p.physical_asset_id IN (SELECT id FROM assets)
  UNION SELECT p.recorded_at FROM farm.gateway_pond_targets p WHERE p.gateway_id IN (SELECT id FROM gateways)
  UNION SELECT p.recorded_at FROM farm.sensor_config_pond_targets p
   WHERE p.gateway_id IN (SELECT id FROM gateways) OR p.physical_asset_id IN (SELECT id FROM assets)
  UNION SELECT v.created_at FROM iot.sensor_configuration_versions v WHERE v.gateway_id IN (SELECT id FROM gateways)
  -- 只有规范写法（小写带连字符）的 uuid 文本才可能等于 point_id::text，先按这个筛再转 uuid，结果与按文本比较相同
  UNION SELECT b.valid_from FROM farm.unit_point_bindings b WHERE b.point_id IN (SELECT id::uuid FROM points
   WHERE id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
  UNION SELECT b.valid_until FROM farm.unit_point_bindings b WHERE b.point_id IN (SELECT id::uuid FROM points
   WHERE id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
 )
 SELECT coalesce(array_agg(at ORDER BY at),ARRAY[]::timestamptz[]) INTO breaks FROM moments WHERE at IS NOT NULL;
 breaks:=ARRAY['-infinity'::timestamptz]||breaks;

 WITH raw AS MATERIALIZED (
  -- 这一路在 [since, until) 内的原始行（state/stored_at 条件即索引谓词）；key 是原函数逐行比较会用到的冻结身份
  SELECT e.event_id,e.observed_at_ms,
   ARRAY[e.station_id::text,v.revision::text,e.frozen->>'station_id',e.frozen->>'gateway_id',e.frozen->>'node_id',
    e.frozen->>'asset_id',e.frozen->>'point_id',e.frozen->>'binding_revision',e.frozen->>'metric_code',
    e.frozen->>'unit',e.frozen->>'config_epoch'] AS key,
   width_bucket(to_timestamp(e.observed_at_ms/1000.0),breaks) AS seg,
   (lower_ms IS NOT NULL AND e.observed_at_ms>=lower_ms) AS above
  FROM iot.sensor_configuration_versions v CROSS JOIN LATERAL (
   SELECT e.* FROM iot.channel_ingest e
   WHERE e.gateway_id=selected_gateway AND e.frozen->>'channel_id'=selected_channel
    AND e.frozen->>'config_revision'=v.revision::text
    AND e.state='STORED' AND e.stored_at IS NOT NULL
    AND e.observed_at_ms>=since_ms AND e.observed_at_ms<until_ms
  ) e
  WHERE v.gateway_id=selected_gateway
 ), classes AS MATERIALIZED (
  -- 每段每种冻结身份挑一条真实读数（该段最早一条）做代表；哪一条都行，同段同身份判断结果相同
  SELECT r.key,r.seg,r.above,
   right(min(lpad(r.observed_at_ms::text,20,'0')||r.event_id::text),36)::uuid AS rep
  FROM raw r GROUP BY r.key,r.seg,r.above
 ),
 -- ── 受管来源：collection_channel_rows 的 source_eligible → eligible → candidates → resolved，只对代表行判断 ──
 m_source AS MATERIALIZED (
  SELECT cl.key,cl.seg,cl.above,e.*,g.node_id AS current_node,g.station_id AS current_technical_station,
   g.auth_status,g.gateway_code,to_jsonb(g)->>'display_name' AS gateway_name,v.node_id AS archived_node,
   v.station_id AS archived_station,v.payload_hash AS archived_payload_hash,v.revision,cs.reported_revision,
   cs.reported_hash,d,c,o
  FROM classes cl JOIN iot.channel_ingest e ON e.event_id=cl.rep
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
  WHERE cl.above AND e.state='STORED' AND e.stored_at IS NOT NULL AND business.status='ACTIVE'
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
   AND e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), m_eligible AS MATERIALIZED (
  SELECT e.* FROM m_source e
  WHERE farm.collection_pond_assignment(e.gateway_id,to_timestamp(e.observed_at_ms/1000.0))->>'station_id'=target::text
 ), m_candidates AS MATERIALIZED (
  SELECT e.*,farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.archived_payload_hash::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer) AS attribution
  FROM m_eligible e
 ), m_combos AS MATERIALIZED (
  SELECT row_number() OVER () AS combo,r.key,r.seg,r.above,r.d,r.c,r.archived_node,r.archived_station,r.revision,
   r.o,r.attribution,
   jsonb_build_object('gateway_id',r.gateway_id,'gateway_code',r.gateway_code,
    'gateway_name',coalesce(r.gateway_name,r.gateway_code),'channel_id',r.c->>'channel_id',
    'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','bus_id',r.d->>'bus_id',
    'modbus_address',(r.d->>'modbus_address')::integer,'metric_code',(r.o->>'metric_code')::integer,
    'unit',r.o->>'unit','config_revision',r.revision,'binding_revision',(r.c->>'binding_revision')::bigint,
    'collection_provenance',r.attribution) AS channel
  FROM m_candidates r WHERE attribution->>'managed'='true'
   AND attribution->>'resolution_state'='RESOLVED' AND attribution->>'business_station_id'=target::text
   AND attribution->>'unit_id'=selected_unit::text
 ),
 -- ── 旧路径 / 显式测点绑定来源：screen_pond_channel_rows 的 eligible → evidence → attributed，只对代表行判断 ──
 l_eligible AS MATERIALIZED (
  SELECT cl.key,cl.seg,cl.above,e.*,g.gateway_code,v.revision,d,c,o
  FROM classes cl JOIN iot.channel_ingest e ON e.event_id=cl.rep
  JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations s ON s.station_id=e.station_id AND s.organization_id=farm.company()
  JOIN iot.stations current_station ON current_station.station_id=g.station_id
   AND current_station.organization_id=s.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id'
   AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   -- 同一段同一身份的读数要么全是受管来源、要么全不是（受管判断只依赖段与身份）
   AND NOT EXISTS(SELECT 1 FROM m_combos m WHERE m.key=cl.key AND m.seg=cl.seg AND m.above=cl.above)
 ), l_evidence AS MATERIALIZED (
  SELECT e.*,bindings.unit_count,bindings.only_unit,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then
  FROM l_eligible e
  CROSS JOIN LATERAL (
   SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit
   FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company() AND b.station_id=target
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))
  ) bindings
  WHERE NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
   to_timestamp(e.observed_at_ms/1000.0))
 ), l_combos AS MATERIALIZED (
  SELECT row_number() OVER () AS combo,e.key,e.seg,e.above,e.unit_count,e.only_unit,
   jsonb_build_object('gateway_id',e.gateway_id,'gateway_code',e.gateway_code,
    'gateway_name','历史盒子',
    'channel_id',e.c->>'channel_id','asset_id',e.d->>'asset_id','point_id',e.d->>'point_id',
    'metric_code',CASE WHEN e.o->>'metric_code' ~ '^[1-9][0-9]{4}$' THEN (e.o->>'metric_code')::integer END,
    'unit',e.o->>'unit','config_revision',e.revision,
    'binding_revision',CASE WHEN e.c->>'binding_revision' ~ '^[1-9][0-9]{0,17}$' THEN (e.c->>'binding_revision')::bigint END,
    'point_name',NULL,'bus_id',e.d->>'bus_id') AS channel
  FROM l_evidence e
  WHERE logical_then IS NULL OR logical_then->>'resolution_state'='RESOLVED'
   AND logical_then->>'unit_id'=selected_unit::text
 ), imports AS MATERIALIZED (
  SELECT i.resource_id,CASE WHEN m.manifest_id IS NOT NULL THEN jsonb_build_object(
    'manifest_id',m.manifest_id,'original_identity',i.original_identity,
    'expected_identity_hash',i.original_identity_hash,'cutoff_at',m.cutoff_at) END AS imported
  FROM farm.legacy_pond_import_items i
  LEFT JOIN farm.legacy_pond_imports m ON m.manifest_id=i.manifest_id AND m.organization_id=i.organization_id
   AND m.station_id=i.station_id AND m.unit_id=i.unit_id
  WHERE i.organization_id=farm.company() AND i.station_id=target
   AND i.unit_id=selected_unit AND i.kind='CHANNEL_EVENT'
 ),
 -- ── 套回每一条读数 ──
 combined AS MATERIALIZED (
  SELECT r.event_id,r.observed_at_ms,'M'::text AS source,m.combo,NULL::text AS basis,NULL::jsonb AS imported
  FROM raw r JOIN m_combos m ON m.key=r.key AND m.seg=r.seg AND m.above=r.above
  UNION ALL
  SELECT x.event_id,x.observed_at_ms,'L',x.combo,x.basis,x.imported FROM (
   SELECT r.event_id,r.observed_at_ms,l.combo,i.imported,
    CASE WHEN l.unit_count=1 AND l.only_unit=selected_unit::text THEN 'EXPLICIT_POINT_BINDING'
     WHEN l.unit_count=0 AND i.imported IS NOT NULL THEN (
      -- 导入清单逐条核对（与原函数同式；身份指纹只对清单里的事件计算）
      SELECT CASE WHEN i.imported->'original_identity'=identity.value
        AND i.imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity.value::text,'UTF8'),'sha256'),'hex')
        AND r.observed_at_ms<=extract(epoch FROM (i.imported->>'cutoff_at')::timestamptz)*1000
       THEN 'LEGACY_CONFIRMED' END
      FROM (SELECT farm.screen_pond_channel_identity(r.event_id) AS value) identity)
    END AS basis
   FROM raw r JOIN l_combos l ON l.key=r.key AND l.seg=r.seg AND l.above=r.above
   LEFT JOIN imports i ON i.resource_id=r.event_id::text
  ) x WHERE x.basis IS NOT NULL
 ), identities AS (
  -- screen_pond_telemetry 的身份去重口径（gateway/channel/point/metric/physical_asset/asset/unit）
  SELECT DISTINCT ch->>'gateway_id',ch->>'channel_id',ch->>'point_id',ch->>'metric_code',physical,
   ch->>'asset_id',ch->>'unit'
  FROM (SELECT source,combo FROM combined GROUP BY source,combo) used
  CROSS JOIN LATERAL (
   SELECT m.channel AS ch,m.attribution->>'physical_asset_id' AS physical FROM m_combos m
   WHERE used.source='M' AND m.combo=used.combo
   UNION ALL
   SELECT l.channel,NULL FROM l_combos l WHERE used.source='L' AND l.combo=used.combo
  ) info
 ), chosen AS (
  SELECT DISTINCT ON(floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms))) r.*
  FROM combined r
  ORDER BY floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms)),
   r.observed_at_ms DESC,r.event_id DESC
 ), rows AS (
  -- 选中行按原函数拼装（受管：collection_channel_rows 的输出列；旧路径：screen_pond_channel_rows 的 legacy 列）
  SELECT e.event_id,e.observed_at_ms,e.received_at,
   jsonb_build_object('gateway_id',e.gateway_id,'node_id',m.archived_node,
    'station_id',target,'technical_station_id',m.archived_station,
    'asset_id',m.d->>'asset_id','point_id',m.d->>'point_id','channel_id',m.c->>'channel_id',
    'channel_key',m.c->>'channel_key','metric_code',(m.o->>'metric_code')::integer,'unit',m.o->>'unit',
    'config_epoch',e.frozen->'config_epoch','config_revision',m.revision,
    'binding_revision',(m.c->>'binding_revision')::bigint,'value',e.frozen->'value',
    'quality',e.frozen->'quality','source_type',e.frozen->'source_type',
    'calibration_state',e.frozen->'calibration_state','control_eligible',CASE WHEN m.attribution->>'basis'='ACTUAL_DEPLOYMENT' THEN e.frozen->'control_eligible' ELSE 'false'::jsonb END,
    'interval_seconds',e.frozen->'interval_seconds','observed_at_ms',e.observed_at_ms)
    || coalesce((SELECT jsonb_object_agg(item.key,item.value) FROM jsonb_each(e.frozen) item
     WHERE item.key=ANY(ARRAY['metric_version_id','metric_version','catalog_hash','metric_semantic_hash',
      'metric_name','metric_unit','metric_source_family','rule_sources']::text[])),'{}'::jsonb) AS frozen,
   m.attribution AS provenance,m.channel
  FROM chosen r JOIN m_combos m ON r.source='M' AND m.combo=r.combo
  JOIN iot.channel_ingest e ON e.event_id=r.event_id
  UNION ALL
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
   jsonb_build_object('managed',false,'resolution_state','RESOLVED','unit_id',selected_unit,
    'business_station_id',target,'basis',r.basis,'is_current',false,
    'manifest_id',CASE WHEN r.basis='LEGACY_CONFIRMED' THEN r.imported->'manifest_id' END,
    'control_eligible',false) AS provenance,
   l.channel
  FROM chosen r JOIN l_combos l ON r.source='L' AND l.combo=r.combo
  JOIN iot.channel_ingest e ON e.event_id=r.event_id
 ), projected AS (
  SELECT farm.collection_telemetry_item(target,to_jsonb(r)) ||
   jsonb_build_object('collection_provenance',r.provenance,'unit_id',selected_unit,
    'physical_asset_id',r.provenance->'physical_asset_id','read_only',true) AS item,
   r.observed_at_ms,r.event_id FROM rows r
 )
 SELECT (SELECT count(*) FROM identities),count(*),
  coalesce(jsonb_agg(item ORDER BY observed_at_ms,event_id),'[]'::jsonb)
 INTO identity_count,row_count,readings FROM projected;
 IF identity_count>1 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED'; END IF;
 IF row_count>10000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;

 -- 补名称与地址：farm.iot_unit_telemetry 末段原样
 SELECT coalesce(jsonb_agg(item || jsonb_build_object(
  'point_name',CASE WHEN item#>>'{collection_provenance,basis}'='EXPLICIT_POINT_BINDING'
   THEN to_jsonb(point.name) ELSE item->'point_name' END,
  'gateway_name',CASE WHEN item#>>'{collection_provenance,basis}'='EXPLICIT_POINT_BINDING'
   THEN to_jsonb(coalesce(to_jsonb(gateway)->>'display_name',gateway.gateway_code)) ELSE item->'gateway_name' END,
  'modbus_address',CASE WHEN item ? 'modbus_address' THEN item->'modbus_address' ELSE archived.address END,
  'original',CASE WHEN item#>>'{collection_provenance,basis}'='LEGACY_CONFIRMED'
   THEN (item->'original')||jsonb_build_object('control_eligible',false) ELSE item->'original' END
 ) ORDER BY ordinal),'[]'::jsonb) INTO result
 FROM jsonb_array_elements(readings) WITH ORDINALITY AS reading(item,ordinal)
 LEFT JOIN iot.measurement_points point ON point.point_id::text=item->>'point_id' AND point.station_id=target
 LEFT JOIN iot.gateways gateway ON gateway.gateway_id::text=item->>'gateway_id' AND gateway.station_id=target
 LEFT JOIN LATERAL (
  SELECT CASE WHEN count(*)=1 THEN jsonb_agg(device->'modbus_address')->0 END AS address
  FROM iot.sensor_configuration_versions config
  CROSS JOIN LATERAL jsonb_array_elements(config.canonical_payload::jsonb->'devices') device
  WHERE config.gateway_id::text=item->>'gateway_id' AND config.revision::text=item->>'config_revision'
   AND device->>'asset_id'=item->>'asset_id' AND device->>'point_id'=item->>'point_id'
 ) archived ON NOT (item ? 'modbus_address');
 RETURN result;
END $function$;

ALTER FUNCTION farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer) TO huahai_farm_runtime;

COMMIT;
