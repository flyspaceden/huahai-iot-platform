--159: exact-ID classification, bounded pending lookup and hour-boundary minute ranges.
-- Stop only the independent indexer before applying. Source producers keep running.
-- All original observations, business/media, authorization and metadata rules stay unchanged.
BEGIN;
SET LOCAL lock_timeout='250ms';
SET LOCAL statement_timeout='3s';
DO $migration$
DECLARE original text;definition text;candidate text;changed integer;
BEGIN
 IF NOT farm._history_contract_ok() OR (SELECT count(*) FROM farm.history_projection_contract)<>90 THEN
  RAISE EXCEPTION '159 requires exact approved150 contract90';END IF;

 SELECT prosrc,pg_get_functiondef(oid) INTO original,definition FROM pg_proc WHERE oid=to_regprocedure('farm._history_classify_batch(uuid[])');
 IF md5(original) IS DISTINCT FROM 'c2291a332570ec60bb5ba3cf61aaf383' OR farm._history_function_fingerprint('farm._history_classify_batch(uuid[])') IS DISTINCT FROM 'dad3b2ed113463e9cb7f50f05a0b16e6' THEN
  RAISE EXCEPTION '159 old function/declaration/owner/ACL differs: farm._history_classify_batch(uuid[])';END IF;
 candidate:=$approved_delta$
DECLARE inputs jsonb:='{}';matches jsonb:='{}';results jsonb:='{}';selected_event uuid;value jsonb;group_value record;
DECLARE group_events uuid[];row_value jsonb;match_value jsonb;match_count integer;entry record;error_value text;saved_matches jsonb;
BEGIN
 IF selected_events IS NULL OR cardinality(selected_events)>32 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 FOREACH selected_event IN ARRAY selected_events LOOP
  BEGIN value:=farm._history_event_inputs(selected_event);
  EXCEPTION WHEN OTHERS THEN
   GET STACKED DIAGNOSTICS error_value=RETURNED_SQLSTATE;
   value:=jsonb_build_object('event_id',selected_event,'state','ERROR','reason_code',error_value);
  END;
  inputs:=jsonb_set(inputs,ARRAY[selected_event::text],value,true);
 END LOOP;
 FOR group_value IN SELECT u.unit_id,u.station_id,(e.value->>'gateway_id')::uuid gateway_id,
  floor((e.value->>'observed_at_ms')::numeric/3600000)::bigint hour_index,
  min((e.value->>'observed_at_ms')::bigint) first_ms,max((e.value->>'observed_at_ms')::bigint) last_ms
 FROM jsonb_each(inputs) e
 CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(e.value->'candidates','[]')) candidate
 JOIN farm.production_units u ON u.unit_id=candidate::uuid AND u.organization_id=farm.company()
 JOIN iot.stations st ON st.station_id=u.station_id AND st.organization_id=u.organization_id AND st.status='ACTIVE'
 JOIN iot.organizations org ON org.organization_id=u.organization_id AND org.status='ACTIVE'
 WHERE e.value->>'state'='CANDIDATE'
 GROUP BY u.unit_id,u.station_id,(e.value->>'gateway_id')::uuid,
  floor((e.value->>'observed_at_ms')::numeric/3600000)::bigint LOOP
  SELECT array_agg(e.key::uuid) INTO group_events FROM jsonb_each(inputs) e
  WHERE e.value->>'state'='CANDIDATE' AND e.value->>'gateway_id'=group_value.gateway_id::text
   AND floor((e.value->>'observed_at_ms')::numeric/3600000)::bigint=group_value.hour_index
   AND e.value->'candidates' @> jsonb_build_array(group_value.unit_id::text);
  -- Every original event keeps its own proof. The shared call only reuses a
  -- bounded canonical SQL plan/metadata, never a representative stream proof.
  saved_matches:=matches;
  BEGIN
  FOR row_value IN SELECT to_jsonb(r) FROM farm._history_selected_rows(group_value.unit_id,
   group_value.first_ms,group_value.last_ms+1,false,NULL,NULL,NULL,group_events) r
   WHERE r.event_id=ANY(group_events) AND r.channel->>'gateway_id'=group_value.gateway_id::text LOOP
   selected_event:=(row_value->>'event_id')::uuid;
   match_value:=matches->selected_event::text;
   match_count:=coalesce((match_value->>'count')::integer,0)+1;
   matches:=jsonb_set(matches,ARRAY[selected_event::text],jsonb_build_object('count',match_count,
    'unit_id',group_value.unit_id,'business_station_id',group_value.station_id,
    'row',row_value||jsonb_build_object('resolved_unit_id',group_value.unit_id)),true);
  END LOOP;
  EXCEPTION WHEN OTHERS THEN
   matches:=saved_matches;
   FOREACH selected_event IN ARRAY group_events LOOP
    BEGIN
     value:=inputs->selected_event::text;
     FOR row_value IN SELECT to_jsonb(r) FROM farm._history_canonical_rows(group_value.unit_id,
      (value->>'observed_at_ms')::bigint,(value->>'observed_at_ms')::bigint+1,false,
      group_value.gateway_id,value->>'channel_id',(value->>'metric_code')::integer) r
      WHERE r.event_id=selected_event LOOP
      match_value:=matches->selected_event::text;match_count:=coalesce((match_value->>'count')::integer,0)+1;
      matches:=jsonb_set(matches,ARRAY[selected_event::text],jsonb_build_object('count',match_count,
       'unit_id',group_value.unit_id,'business_station_id',group_value.station_id,
       'row',row_value||jsonb_build_object('resolved_unit_id',group_value.unit_id)),true);
     END LOOP;
    EXCEPTION WHEN OTHERS THEN
     GET STACKED DIAGNOSTICS error_value=RETURNED_SQLSTATE;
     inputs:=jsonb_set(inputs,ARRAY[selected_event::text],value||jsonb_build_object('state','ERROR','reason_code',error_value),true);
    END;
   END LOOP;
  END;
 END LOOP;
 FOR entry IN SELECT * FROM jsonb_each(inputs) LOOP
  value:=entry.value;
  IF value->>'state'='CANDIDATE' THEN
   match_value:=matches->entry.key;match_count:=coalesce((match_value->>'count')::integer,0);
   IF match_count=0 THEN value:=value||jsonb_build_object('state','UNPROVEN');
   ELSIF match_count=1 THEN value:=value||jsonb_build_object('state','RESOLVED','reason_code',NULL,
    'unit_id',match_value->'unit_id','business_station_id',match_value->'business_station_id',
    'row',match_value->'row','source_identity',farm._history_source_identity(match_value->'row'));
   ELSE value:=value||jsonb_build_object('state','ERROR','reason_code','HISTORY_CANONICAL_AMBIGUOUS'); END IF;
  END IF;
  results:=jsonb_set(results,ARRAY[entry.key],value,true);
 END LOOP;
 RETURN results;
END $approved_delta$;
 IF md5(candidate)<>'31e9cfcabbbf50b3b451cc4c7b354eeb' THEN RAISE EXCEPTION '159 approved body differs';END IF;
 EXECUTE replace(definition,original,candidate);
 IF farm._history_function_fingerprint('farm._history_classify_batch(uuid[])') IS DISTINCT FROM 'fafe76f248a01f8984e2a8230645e55a' THEN
  RAISE EXCEPTION '159 new fixed footprint differs';END IF;
 UPDATE farm.history_projection_contract SET expected_fingerprint='fafe76f248a01f8984e2a8230645e55a'
  WHERE signature='farm._history_classify_batch(uuid[])' AND expected_fingerprint='dad3b2ed113463e9cb7f50f05a0b16e6';
 GET DIAGNOSTICS changed=ROW_COUNT;
 IF changed<>1 THEN RAISE EXCEPTION '159 fixed contract row changed concurrently';END IF;

 SELECT prosrc,pg_get_functiondef(oid) INTO original,definition FROM pg_proc WHERE oid=to_regprocedure('farm._history_ready(uuid,bigint,bigint)');
 IF md5(original) IS DISTINCT FROM '6f5f514cae76b780a3b3b38635d1f25f' OR farm._history_function_fingerprint('farm._history_ready(uuid,bigint,bigint)') IS DISTINCT FROM '5bedb203943f1d01ebd9a418392b0758' THEN
  RAISE EXCEPTION '159 old function/declaration/owner/ACL differs: farm._history_ready(uuid,bigint,bigint)';END IF;
 candidate:=$approved_delta$
DECLARE gateways uuid[];pending uuid[];approved_contract text;missing boolean;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_since IS NULL OR selected_until IS NULL OR selected_since<0 OR selected_until>4102444800000
  OR selected_since>=selected_until OR selected_until-selected_since>2678400000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF NOT farm._history_contract_ok() THEN RETURN jsonb_build_object('state','CONTRACT_MISMATCH'); END IF;
 approved_contract:=farm._history_contract_hash();
 SELECT coalesce(array_agg(value),'{}'::uuid[]) INTO gateways
 FROM farm._history_unit_gateways(selected_unit,selected_since,selected_until) value;
 IF EXISTS(SELECT 1 FROM farm.history_projection_tasks t WHERE t.organization_id=farm.company()
  AND t.gateway_id=ANY(gateways) AND t.kind='RANGE' AND t.phase<>'DONE'
  AND t.since_ms<selected_until AND t.until_ms>selected_since) THEN
  RETURN jsonb_build_object('state','BUILDING','reason_code','HISTORY_INDEX_METADATA_DIRTY','contract_hash',approved_contract); END IF;
 WITH missing_hours AS MATERIALIZED(
  SELECT gateway,greatest(selected_since,hour_value*3600000) first_ms,
   least(selected_until,(hour_value+1)*3600000) last_ms FROM unnest(gateways) gateway
  CROSS JOIN generate_series(floor(selected_since::numeric/3600000)::bigint,
   floor((selected_until-1)::numeric/3600000)::bigint) hour_value
  LEFT JOIN farm.history_projection_coverage c ON c.organization_id=farm.company()
   AND c.gateway_id=gateway AND c.utc_hour_index=hour_value
  WHERE c.bootstrap_complete IS DISTINCT FROM true OR c.contract_hash IS DISTINCT FROM approved_contract
 ) SELECT EXISTS(SELECT 1 FROM missing_hours m CROSS JOIN LATERAL(
   SELECT 1 FROM iot.channel_ingest e JOIN iot.stations s USING(station_id)
   WHERE e.gateway_id=m.gateway AND s.organization_id=farm.company() AND e.state='STORED' AND e.stored_at IS NOT NULL
    AND e.observed_at_ms>=m.first_ms AND e.observed_at_ms<m.last_ms LIMIT 1 OFFSET 0
  ) actual_stored) INTO missing;
 IF missing THEN RETURN jsonb_build_object('state','BUILDING','reason_code','HISTORY_INDEX_MISSING_COVERAGE',
  'contract_hash',approved_contract); END IF;
 SELECT coalesce(array_agg(event_id),'{}'::uuid[]) INTO pending FROM(
  SELECT t.event_id FROM farm.history_projection_tasks t WHERE t.organization_id=farm.company()
   AND t.gateway_id=ANY(gateways) AND t.kind='EVENT' AND t.phase<>'DONE'
   AND t.since_ms>=selected_since AND t.since_ms<selected_until LIMIT 33) candidates;
 IF cardinality(pending)>32 THEN RETURN jsonb_build_object('state','BUILDING','reason_code','HISTORY_INDEX_BACKLOG',
  'contract_hash',approved_contract); END IF;
 RETURN jsonb_build_object('state','READY','contract_hash',approved_contract,'gateways',gateways,'pending',pending);
END $approved_delta$;
 IF md5(candidate)<>'2006816240096f42e941e935e847fae9' THEN RAISE EXCEPTION '159 approved body differs';END IF;
 EXECUTE replace(definition,original,candidate);
 IF farm._history_function_fingerprint('farm._history_ready(uuid,bigint,bigint)') IS DISTINCT FROM 'eedec2f072df4bf2b0a9da079491527c' THEN
  RAISE EXCEPTION '159 new fixed footprint differs';END IF;
 UPDATE farm.history_projection_contract SET expected_fingerprint='eedec2f072df4bf2b0a9da079491527c'
  WHERE signature='farm._history_ready(uuid,bigint,bigint)' AND expected_fingerprint='5bedb203943f1d01ebd9a418392b0758';
 GET DIAGNOSTICS changed=ROW_COUNT;
 IF changed<>1 THEN RAISE EXCEPTION '159 fixed contract row changed concurrently';END IF;

 SELECT prosrc,pg_get_functiondef(oid) INTO original,definition FROM pg_proc WHERE oid=to_regprocedure('farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text)');
 IF md5(original) IS DISTINCT FROM '9e9cd06c51adc3d151b0ae4428ab718c' OR farm._history_function_fingerprint('farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text)') IS DISTINCT FROM 'b252dac4bd294d7c0acd48130d71de68' THEN
  RAISE EXCEPTION '159 old function/declaration/owner/ACL differs: farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text)';END IF;
 candidate:=$approved_delta$
 WITH pending AS MATERIALIZED(
  SELECT t.gateway_id,t.since_ms FROM farm.history_projection_tasks t
  WHERE t.organization_id=farm.company() AND t.kind='EVENT' AND t.event_id=ANY(pending_events)
 ), changed_hours AS MATERIALIZED(
  SELECT DISTINCT gateway_id,floor(since_ms::numeric/3600000)::bigint bucket FROM pending
 ), changed_minutes AS MATERIALIZED(
  SELECT DISTINCT gateway_id,floor(since_ms::numeric/60000)::bigint bucket FROM pending
 ), fragments AS MATERIALIZED(
  SELECT b.source_key,b.source_identity,b.first_ms,b.last_ms,b.source_types FROM farm.history_source_buckets b
  WHERE b.organization_id=farm.company() AND b.unit_id=selected_unit AND b.gateway_id=ANY(selected_gateways)
   AND b.contract_hash=approved_contract AND b.bucket_seconds=3600
   AND b.bucket_index>=ceil(selected_since::numeric/3600000)::bigint
   AND b.bucket_index<floor(selected_until::numeric/3600000)::bigint
   AND NOT EXISTS(SELECT 1 FROM changed_hours c WHERE c.gateway_id=b.gateway_id AND c.bucket=b.bucket_index)
  UNION ALL
  SELECT b.source_key,b.source_identity,b.first_ms,b.last_ms,b.source_types FROM farm.history_source_buckets b
  WHERE b.organization_id=farm.company() AND b.unit_id=selected_unit AND b.gateway_id=ANY(selected_gateways)
   AND b.contract_hash=approved_contract AND b.bucket_seconds=60
   AND b.bucket_index>=ceil(selected_since::numeric/60000)::bigint
   AND b.bucket_index<least(floor(selected_until::numeric/60000)::bigint,ceil(selected_since::numeric/3600000)::bigint*60)
   AND NOT EXISTS(SELECT 1 FROM changed_minutes c WHERE c.gateway_id=b.gateway_id AND c.bucket=b.bucket_index)
  UNION ALL
  SELECT b.source_key,b.source_identity,b.first_ms,b.last_ms,b.source_types FROM farm.history_source_buckets b
  WHERE b.organization_id=farm.company() AND b.unit_id=selected_unit AND b.gateway_id=ANY(selected_gateways)
   AND b.contract_hash=approved_contract AND b.bucket_seconds=60
   AND b.bucket_index>=greatest(ceil(selected_since::numeric/60000)::bigint,ceil(selected_since::numeric/3600000)::bigint*60,floor(selected_until::numeric/3600000)::bigint*60)
   AND b.bucket_index<floor(selected_until::numeric/60000)::bigint
   AND NOT EXISTS(SELECT 1 FROM changed_minutes c WHERE c.gateway_id=b.gateway_id AND c.bucket=b.bucket_index)
  UNION ALL
  SELECT b.source_key,b.source_identity,b.first_ms,b.last_ms,b.source_types FROM changed_hours c
  CROSS JOIN LATERAL(SELECT b.* FROM farm.history_source_buckets b
   WHERE b.organization_id=farm.company() AND b.unit_id=selected_unit AND b.gateway_id=c.gateway_id
    AND b.gateway_id=ANY(selected_gateways)
    AND b.contract_hash=approved_contract AND b.bucket_seconds=60
    AND b.bucket_index>=greatest(ceil(selected_since::numeric/60000)::bigint,ceil(selected_since::numeric/3600000)::bigint*60,c.bucket*60)
    AND b.bucket_index<least(floor(selected_until::numeric/60000)::bigint,floor(selected_until::numeric/3600000)::bigint*60,(c.bucket+1)*60)
    AND NOT EXISTS(SELECT 1 FROM changed_minutes m WHERE m.gateway_id=b.gateway_id AND m.bucket=b.bucket_index)) b
  UNION ALL
  SELECT e.source_key,e.source_identity,min(e.observed_at_ms),max(e.observed_at_ms),jsonb_agg(DISTINCT e.source_type)
  FROM(
   SELECT p.source_key,p.source_identity,p.observed_at_ms,p.source_type FROM farm.history_sample_projection p
   WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.gateway_id=ANY(selected_gateways)
    AND p.state='RESOLVED' AND p.contract_hash=approved_contract AND NOT(p.event_id=ANY(pending_events))
    AND p.observed_at_ms>=selected_since
    AND p.observed_at_ms<least(selected_until,ceil(selected_since::numeric/60000)::bigint*60000)
   UNION ALL
   SELECT p.source_key,p.source_identity,p.observed_at_ms,p.source_type FROM farm.history_sample_projection p
   WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.gateway_id=ANY(selected_gateways)
    AND p.state='RESOLVED' AND p.contract_hash=approved_contract AND NOT(p.event_id=ANY(pending_events))
    AND p.observed_at_ms>=greatest(selected_since,floor(selected_until::numeric/60000)::bigint*60000)
    AND p.observed_at_ms<selected_until
   UNION ALL
   SELECT p.source_key,p.source_identity,p.observed_at_ms,p.source_type FROM changed_minutes c
   CROSS JOIN LATERAL(SELECT p.* FROM farm.history_sample_projection p
    WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.gateway_id=c.gateway_id
     AND p.state='RESOLVED' AND p.contract_hash=approved_contract AND NOT(p.event_id=ANY(pending_events))
     AND p.observed_at_ms>=greatest(selected_since,c.bucket*60000)
     AND p.observed_at_ms<least(selected_until,(c.bucket+1)*60000)) p
   UNION ALL SELECT d.source_key,d.source_identity,d.observed_at_ms,d.source_type
   FROM farm._history_pending_projection(selected_unit,pending_events) d
   WHERE d.observed_at_ms>=selected_since AND d.observed_at_ms<selected_until
  ) e GROUP BY e.source_key,e.source_identity
 ), stats AS(
  SELECT source_key,source_identity,min(first_ms) first_ms,max(last_ms) last_ms
  FROM fragments GROUP BY source_key,source_identity
 ), types AS(
  SELECT source_key,jsonb_agg(DISTINCT value) source_types FROM fragments
  CROSS JOIN LATERAL jsonb_array_elements_text(source_types) value GROUP BY source_key
 ), labeled AS(
  SELECT jsonb_build_object('gateway_id',s.source_identity->>'gateway_id','channel_id',s.source_identity->>'channel_id',
   'point_id',s.source_identity->>'point_id','metric_code',(s.source_identity->>'metric_code')::integer,
   'unit',s.source_identity->>'unit','name',coalesce(m.name,'指标待核对'),'point_name',NULL,
   'physical_asset_id',s.source_identity->>'physical_asset_id','asset_id',s.source_identity->>'asset_id',
   'first_observed_at',to_timestamp(s.first_ms/1000.0),'last_observed_at',to_timestamp(s.last_ms/1000.0),
   'source_types',t.source_types,'read_only',true) item
  FROM stats s JOIN types t USING(source_key)
  LEFT JOIN iot.metric_definitions m ON m.code=(s.source_identity->>'metric_code')::integer
 ) SELECT coalesce(jsonb_agg(item ORDER BY item->>'gateway_id',item->>'channel_id',item->>'point_id',
  item->>'physical_asset_id',item->>'asset_id',item->>'unit'),'[]'::jsonb) FROM labeled
$approved_delta$;
 IF md5(candidate)<>'d4e13e4a84971097d3c332b0a108a6fc' THEN RAISE EXCEPTION '159 approved body differs';END IF;
 EXECUTE replace(definition,original,candidate);
 IF farm._history_function_fingerprint('farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text)') IS DISTINCT FROM 'bcbe6e1ad77ff0135ae8a894941415a8' THEN
  RAISE EXCEPTION '159 new fixed footprint differs';END IF;
 UPDATE farm.history_projection_contract SET expected_fingerprint='bcbe6e1ad77ff0135ae8a894941415a8'
  WHERE signature='farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text)' AND expected_fingerprint='b252dac4bd294d7c0acd48130d71de68';
 GET DIAGNOSTICS changed=ROW_COUNT;
 IF changed<>1 THEN RAISE EXCEPTION '159 fixed contract row changed concurrently';END IF;

 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION '159 fixed contract verification failed';END IF;
 IF EXISTS(SELECT 1 FROM pg_constraint WHERE contype='f' AND confrelid=ANY(ARRAY[
  'farm.history_sample_projection'::regclass,'farm.history_source_buckets'::regclass,
  'farm.history_projection_tasks'::regclass,'farm.history_projection_coverage'::regclass,
  'farm.history_projection_heads'::regclass]) AND NOT(conrelid=ANY(ARRAY[
  'farm.history_sample_projection'::regclass,'farm.history_source_buckets'::regclass,
  'farm.history_projection_tasks'::regclass,'farm.history_projection_coverage'::regclass,
  'farm.history_projection_heads'::regclass]))) THEN
  RAISE EXCEPTION '159 unexpected external dependency; no CASCADE allowed';END IF;
END $migration$;
-- No hash relabel: discard only the five explicitly disposable derived caches.
TRUNCATE TABLE farm.history_sample_projection,farm.history_source_buckets,
 farm.history_projection_tasks,farm.history_projection_coverage,farm.history_projection_heads;
COMMIT;
