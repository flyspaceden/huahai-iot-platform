-- 139之后：先以裸bigint时间范围读取候选，禁止泛型计划先展开整段历史配置。
-- 保留原NULL/排他上界过滤；新增的包含式必要上界避免bigint极值运算溢出。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $migration$
DECLARE item record;definition text;previous_body text;replacement text;marker text;fragment text;matches integer;
BEGIN
 FOR item IN SELECT * FROM (VALUES
  ('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)',
   '5531a523076fce523567ce6e99b8a543','sql',2),
  ('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)',
   'bf24573ec8905b4fdbb88244c56be0e3','plpgsql',2),
  ('farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint)',
   '6b8c2cac9ed2646848a6af8c2de11139','plpgsql',1)
 ) AS expected(signature,source_hash,language_name,time_filters) LOOP
  SELECT pg_get_functiondef(p.oid),p.prosrc INTO definition,previous_body
  FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
  WHERE p.oid=to_regprocedure(item.signature) AND p.prosecdef
   AND l.lanname=item.language_name AND r.rolname='huahai_farm_iot_read_owner';
  IF definition IS NULL OR md5(previous_body)<>item.source_hash THEN
   RAISE EXCEPTION '141 读取函数与核验快照不一致: %，未修改',item.signature; END IF;
  marker:='(since_ms IS NULL OR e.observed_at_ms>=since_ms)';
  matches:=(length(previous_body)-length(replace(previous_body,marker,'')))/length(marker);
  IF matches<>item.time_filters THEN RAISE EXCEPTION '141 时间过滤匹配数量异常'; END IF;
  replacement:=replace(previous_body,marker,$bounds$(since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
   AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)$bounds$);
  IF item.language_name='sql' THEN
   marker:='FROM gateway_bounds bounds JOIN iot.channel_ingest e ON e.gateway_id=bounds.gateway_id';
   fragment:=$events$FROM gateway_bounds bounds CROSS JOIN LATERAL (
   SELECT e.* FROM iot.channel_ingest e
   WHERE latest_only IS FALSE AND e.gateway_id=bounds.gateway_id
    AND e.state='STORED' AND e.stored_at IS NOT NULL AND e.observed_at_ms>=bounds.lower_ms
    AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
    AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
    AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
    AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   OFFSET 0
  ) e$events$;
   IF (length(replacement)-length(replace(replacement,marker,'')))/length(marker)<>1 THEN
    RAISE EXCEPTION '141 managed事件入口匹配数量异常'; END IF;
   replacement:=replace(replacement,marker,fragment);
   marker:=' ), latest_rows AS (';
   fragment:=$current$ ), current_period_channels AS MATERIALIZED (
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
 ), latest_rows AS ($current$;
   IF (length(replacement)-length(replace(replacement,marker,'')))/length(marker)<>1 THEN
    RAISE EXCEPTION '141 latest入口匹配数量异常'; END IF;
   replacement:=replace(replacement,marker,fragment);
   marker:='FROM current_channels cc CROSS JOIN LATERAL (';
   -- 首次出现是上面的当前证明；只替换紧随latest_rows的事件入口。
   fragment:='SELECT accepted.* '||marker;
   IF (length(replacement)-length(replace(replacement,fragment,'')))/length(fragment)<>1 THEN
    RAISE EXCEPTION '141 latest当前通道匹配数量异常'; END IF;
   replacement:=replace(replacement,fragment,'SELECT accepted.* FROM current_period_channels cc CROSS JOIN LATERAL (');
   marker:='AND e.state=''STORED'' AND e.stored_at IS NOT NULL AND e.observed_at_ms>=cc.lower_ms';
   IF (length(replacement)-length(replace(replacement,marker,'')))/length(marker)<>1 THEN
    RAISE EXCEPTION '141 latest时间下界匹配数量异常'; END IF;
   replacement:=replace(replacement,marker,marker||E'\n      AND e.observed_at_ms>=cc.current_lower_ms');
  ELSE
   marker:='FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)';
   fragment:=$station$FROM (
   SELECT e.* FROM iot.channel_ingest e
   WHERE NOT latest_only AND e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
    AND e.observed_at_ms>=coalesce(since_ms,'-9223372036854775808'::bigint)
    AND e.observed_at_ms<=coalesce(until_ms,'9223372036854775807'::bigint)
    AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
    AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   OFFSET 0
  ) e JOIN iot.gateways g USING(gateway_id)$station$;
   IF (length(replacement)-length(replace(replacement,marker,'')))/length(marker)<>1 THEN
    RAISE EXCEPTION '141 基地历史事件入口匹配数量异常'; END IF;
   replacement:=replace(replacement,marker,fragment);
  END IF;
  IF (length(definition)-length(replace(definition,previous_body,'')))/length(previous_body)<>1 THEN
   RAISE EXCEPTION '141 函数体匹配数量异常'; END IF;
  EXECUTE replace(definition,previous_body,replacement);
 END LOOP;
END $migration$;
COMMIT;
