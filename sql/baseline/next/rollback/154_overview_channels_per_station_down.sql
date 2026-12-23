-- 回退 154：farm.overview_iot_pre_legacy_alert_102 换回老编号 174（sql/postgresql/farm/174_current_outer_readers.sql）的原文，
-- 也就是每口塘重算一遍整个基地的采集通道。
-- 不改数据，和代码谁先谁后都行，不用重启服务。154 没执行过时重跑也只是原样再建一遍。可重复执行。
-- 要接着回退 174（sql/postgresql/farm/rollback/174_current_outer_readers.sql）时先执行本脚本：那个脚本只认 174 的原文。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m154_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 前置核对
DO $guard$
DECLARE
  definition text;
  owner_and_acl text;
BEGIN
  SELECT md5(pg_get_functiondef(p.oid)), p.proowner::regrole::text || ' ' || p.proacl::text INTO definition, owner_and_acl
  FROM pg_catalog.pg_proc p
  WHERE p.oid = to_regprocedure('farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])');
  IF definition IS NULL OR definition NOT IN
     ('0f52900476514ad88947d731ff33f45c',   -- 174 的原文
      '1727c9185f04627733e13e98244159cc') THEN  -- 154 执行后
    RAISE EXCEPTION '154 回退被拒绝：farm.overview_iot_pre_legacy_alert_102 的定义和核对过的不一致（%），先查清是谁改的',
      coalesce(definition, '函数不存在') USING ERRCODE = '55000';
  END IF;
  IF owner_and_acl IS DISTINCT FROM
     'huahai_farm_iot_read_owner {huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}' THEN
    RAISE EXCEPTION '154 回退被拒绝：farm.overview_iot_pre_legacy_alert_102 的属主或授权和核对过的不一致（%）', owner_and_acl
      USING ERRCODE = '55000';
  END IF;
END $guard$;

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
END $function$;

DO $post$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p
                 WHERE p.oid = to_regprocedure('farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])')
                   AND md5(pg_get_functiondef(p.oid)) = '0f52900476514ad88947d731ff33f45c'
                   AND p.proowner = 'huahai_farm_iot_read_owner'::regrole
                   AND p.proacl::text = '{huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}') THEN
    RAISE EXCEPTION '154 回退被拒绝：重建后的定义、属主或授权不对'; END IF;
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m154_contract) THEN
    RAISE EXCEPTION '154 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
