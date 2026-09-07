\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='021_aquaculture_alerts' AND status='APPLIED'
  AND contract_checksum=encode(public.digest('021_aquaculture_alerts:v1:2026-09-07','sha256'),'hex')) THEN RAISE EXCEPTION '022 requires exact APPLIED 021'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='022_aquaculture_live_configs'
  AND contract_checksum<>encode(public.digest('022_aquaculture_live_configs:v1:2026-09-07','sha256'),'hex')) THEN RAISE EXCEPTION '022 checksum mismatch'; END IF;
END $$;
CREATE TABLE IF NOT EXISTS iot.aquaculture_live_configs(
 config_id UUID PRIMARY KEY,station_id UUID NOT NULL REFERENCES iot.stations(station_id),
 version BIGINT NOT NULL CHECK(version>0),status TEXT NOT NULL DEFAULT 'DRAFT' CHECK(status='DRAFT'),
 document JSONB NOT NULL CHECK(jsonb_typeof(document)='object'),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 UNIQUE(config_id,station_id)
);
CREATE TABLE IF NOT EXISTS iot.aquaculture_live_config_revisions(
 config_id UUID NOT NULL,station_id UUID NOT NULL,version BIGINT NOT NULL,
 document JSONB NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(config_id,version),FOREIGN KEY(config_id,station_id) REFERENCES iot.aquaculture_live_configs(config_id,station_id)
);
DO $$ DECLARE tab TEXT; BEGIN
 FOREACH tab IN ARRAY ARRAY['aquaculture_live_configs','aquaculture_live_config_revisions'] LOOP
  EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY',tab);
  EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY',tab);
  EXECUTE format('DROP POLICY IF EXISTS live_config_admin_scope ON iot.%I',tab);
  EXECUTE format('CREATE POLICY live_config_admin_scope ON iot.%I TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id)) WITH CHECK(iam.capability_allows_station(station_id))',tab);
  EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC,huahai_runtime,huahai_admin_login',tab);
 END LOOP;
END $$;
GRANT SELECT,INSERT,UPDATE ON iot.aquaculture_live_configs TO huahai_admin_data_rpc_owner;
GRANT SELECT,INSERT ON iot.aquaculture_live_config_revisions TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_real_get(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM iam.require_capability('alert.read');
 RETURN (SELECT document FROM iot.aquaculture_live_configs WHERE config_id=identifier);
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_real_snapshot(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE batches JSONB;sensors JSONB;metrics JSONB;
BEGIN
 PERFORM iam.require_capability('alert.read');
 IF NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',batch_id,'code',batch_code,'species',species,'status',status) ORDER BY batch_code),'[]') INTO batches FROM iot.production_batches WHERE station_id=target;
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',s.sensor_id,'code',s.sensor_code,'name',coalesce(s.install_position,s.sensor_code),
   'metric_code',s.metric_code,'unit',d.unit,'gateway_id',g.gateway_id,'status',s.status,'gateway_status',g.auth_status,
   'source_type',st.source_type,'calibration_status',coalesce(c.quality_status,'MISSING'),
   'calibration_due_at',CASE WHEN c.due_at IS NULL OR s.calibration_due_at IS NULL THEN NULL ELSE least(c.due_at,s.calibration_due_at) END) ORDER BY s.sensor_code),'[]')
 INTO sensors FROM iot.sensors s JOIN iot.gateways g ON g.gateway_id=s.gateway_id JOIN iot.stations st ON st.station_id=g.station_id
 JOIN iot.metric_definitions d ON d.code=s.metric_code
 LEFT JOIN LATERAL (SELECT quality_status,due_at FROM iot.sensor_calibrations c WHERE c.sensor_id=s.sensor_id
  AND c.version_label=s.calibration_version AND c.revoked_at IS NULL AND c.valid_from<=now()
  AND c.calibration_purpose='SENSOR_MEASUREMENT' AND c.source_type<>'LEGACY_IMPORT' AND c.quality_status='VERIFIED' AND c.due_at>now() ORDER BY c.created_at DESC LIMIT 1)c ON true
 WHERE g.station_id=target;
 SELECT coalesce(jsonb_agg(jsonb_build_object('code',d.code,'name',d.name,'unit',d.unit) ORDER BY d.code),'[]') INTO metrics
 FROM iot.metric_definitions d JOIN iot.stations st ON st.station_id=target WHERE st.station_type=ANY(d.allowed_station_types) AND d.value_type IN('NUMBER','INTEGER');
 RETURN jsonb_build_object('station_id',target,'configs',coalesce((SELECT jsonb_agg(document ORDER BY created_at,config_id) FROM iot.aquaculture_live_configs WHERE station_id=target),'[]'),
 'candidates',jsonb_build_object('batches',batches,'sensors',sensors,'metrics',metrics),'ingress',jsonb_build_object('verified',false),'checked_at',now());
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_real_write(identifier UUID,target UUID,payload JSONB,expected_version BIGINT,command_value JSONB)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID;cached JSONB;old_value iot.aquaculture_live_configs%ROWTYPE;result JSONB;rule JSONB;rules JSONB:='[]';
 metric iot.metric_definitions%ROWTYPE;field TEXT;lo DOUBLE PRECISION;hi DOUBLE PRECISION;h DOUBLE PRECISION;value DOUBLE PRECISION;
BEGIN
 actor:=admin_rpc.aquaculture_require_manager();
 IF actor IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF length(coalesce(command_value->>'idempotency_key_hash',''))<>64 OR length(coalesce(command_value->>'request_hash',''))<>64 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',(command_value->>'idempotency_key_hash')::char(64),(command_value->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN
  IF cached->>'station_id' IS DISTINCT FROM target::text OR (expected_version IS NOT NULL AND cached->>'id' IS DISTINCT FROM identifier::text) THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
  RETURN jsonb_build_object('value',cached,'replayed',true);
 END IF;
 IF expected_version IS NOT NULL THEN
  SELECT * INTO old_value FROM iot.aquaculture_live_configs WHERE config_id=identifier AND station_id=target FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF old_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 END IF;
 IF jsonb_typeof(payload) IS DISTINCT FROM 'object' OR payload - ARRAY['unit_name','species_name','scientific_name','species_confirmed','growth_stage','batch_id','responsible_note','rules']<>'{}'::jsonb
  OR btrim(coalesce(payload->>'unit_name',''))='' OR btrim(coalesce(payload->>'species_name',''))=''
  OR jsonb_typeof(payload->'species_confirmed') IS DISTINCT FROM 'boolean'
  OR jsonb_typeof(payload->'rules') IS DISTINCT FROM 'array' OR jsonb_array_length(payload->'rules')>100 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 FOREACH field IN ARRAY ARRAY['unit_name','species_name','scientific_name','growth_stage','responsible_note'] LOOP
  IF jsonb_typeof(payload->field) IS DISTINCT FROM 'string' OR length(payload->>field)>2000 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 END LOOP;
 IF NOT payload ?& ARRAY['unit_name','species_name','scientific_name','species_confirmed','growth_stage','batch_id','responsible_note','rules'] THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 FOREACH field IN ARRAY ARRAY['unit_name','species_name','scientific_name','growth_stage','responsible_note'] LOOP
  IF jsonb_typeof(payload->field) IS DISTINCT FROM 'string'
   OR length(payload->>field)>(CASE WHEN field='responsible_note' THEN 2000 ELSE 256 END) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 END LOOP;
 IF payload->'batch_id'<>'null'::jsonb AND jsonb_typeof(payload->'batch_id') IS DISTINCT FROM 'string' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF payload->>'batch_id' IS NOT NULL THEN
  PERFORM 1 FROM iot.production_batches WHERE batch_id=(payload->>'batch_id')::uuid AND station_id=target FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 END IF;
 IF (SELECT count(*)<>count(DISTINCT r->>'metric_code') FROM jsonb_array_elements(payload->'rules') r) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 FOR rule IN SELECT * FROM jsonb_array_elements(payload->'rules') LOOP
  IF jsonb_typeof(rule) IS DISTINCT FROM 'object' OR rule - ARRAY['metric_code','sensor_id','minimum','maximum','critical_minimum','critical_maximum','ideal_minimum','ideal_maximum','min_samples','duration_seconds','recovery_seconds','max_gap_seconds','freshness_seconds','hysteresis','standard_name','standard_number','standard_clause','standard_scope','standard_url']<>'{}'::jsonb THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  FOREACH field IN ARRAY ARRAY['standard_name','standard_number','standard_clause','standard_scope','standard_url'] LOOP
   IF jsonb_typeof(rule->field) IS DISTINCT FROM 'string' OR length(rule->>field)>2000 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  END LOOP;
  IF jsonb_typeof(rule) IS DISTINCT FROM 'object'
   OR NOT rule ?& ARRAY['metric_code','sensor_id','minimum','maximum','critical_minimum','critical_maximum','ideal_minimum','ideal_maximum','min_samples','duration_seconds','recovery_seconds','max_gap_seconds','freshness_seconds','hysteresis','standard_name','standard_number','standard_clause','standard_scope','standard_url']
   OR rule - ARRAY['metric_code','sensor_id','minimum','maximum','critical_minimum','critical_maximum','ideal_minimum','ideal_maximum','min_samples','duration_seconds','recovery_seconds','max_gap_seconds','freshness_seconds','hysteresis','standard_name','standard_number','standard_clause','standard_scope','standard_url']<>'{}'::jsonb
   OR jsonb_typeof(rule->'metric_code') IS DISTINCT FROM 'number'
   OR (rule->>'metric_code')::numeric<>trunc((rule->>'metric_code')::numeric)
   OR (rule->'sensor_id'<>'null'::jsonb AND jsonb_typeof(rule->'sensor_id') IS DISTINCT FROM 'string') THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  FOREACH field IN ARRAY ARRAY['standard_name','standard_number','standard_clause','standard_scope','standard_url'] LOOP
   IF jsonb_typeof(rule->field) IS DISTINCT FROM 'string' OR length(rule->>field)>
    (CASE WHEN field='standard_number' THEN 256 WHEN field IN('standard_name','standard_clause') THEN 1000 ELSE 2000 END) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  END LOOP;
  IF rule->>'standard_url'<>'' AND rule->>'standard_url'!~'^https?://[^[:space:]]+$' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF rule ? 'unit' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  SELECT d.* INTO metric FROM iot.metric_definitions d JOIN iot.stations st ON st.station_id=target
   WHERE d.code=(rule->>'metric_code')::integer AND st.station_type=ANY(d.allowed_station_types) AND d.value_type IN('NUMBER','INTEGER') FOR SHARE OF d;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF rule->>'sensor_id' IS NOT NULL THEN
   PERFORM 1 FROM iot.sensors s JOIN iot.gateways g ON g.gateway_id=s.gateway_id WHERE s.sensor_id=(rule->>'sensor_id')::uuid AND g.station_id=target AND s.metric_code=metric.code FOR SHARE OF s,g;
   IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  END IF;
  FOREACH field IN ARRAY ARRAY['minimum','maximum','critical_minimum','critical_maximum','ideal_minimum','ideal_maximum'] LOOP
   IF rule->field IS NOT NULL AND rule->field<>'null'::jsonb AND jsonb_typeof(rule->field)<>'number' THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  END LOOP;
  FOREACH field IN ARRAY ARRAY['min_samples','duration_seconds','recovery_seconds','max_gap_seconds','freshness_seconds','hysteresis'] LOOP
   IF jsonb_typeof(rule->field) IS DISTINCT FROM 'number' OR (rule->>field)::double precision<0 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  END LOOP;
  FOREACH field IN ARRAY ARRAY['duration_seconds','recovery_seconds','max_gap_seconds','freshness_seconds'] LOOP
   IF (rule->>field)::numeric>86400 OR (rule->>field)::numeric<>trunc((rule->>field)::numeric) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  END LOOP;
  IF (rule->>'min_samples')::numeric>100 OR (rule->>'min_samples')::numeric<2 OR (rule->>'min_samples')::numeric<>trunc((rule->>'min_samples')::numeric)
   OR (rule->>'max_gap_seconds')::double precision<=0 OR (rule->>'freshness_seconds')::double precision<=0 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  lo:=(rule->>'minimum')::double precision;hi:=(rule->>'maximum')::double precision;h:=(rule->>'hysteresis')::double precision;
  IF (lo IS NULL AND hi IS NULL) OR (lo IS NOT NULL AND hi IS NOT NULL AND lo+h>hi-h) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF (rule->>'critical_minimum' IS NOT NULL AND (lo IS NULL OR (rule->>'critical_minimum')::double precision>=lo))
   OR (rule->>'critical_maximum' IS NOT NULL AND (hi IS NULL OR (rule->>'critical_maximum')::double precision<=hi)) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  FOREACH field IN ARRAY ARRAY['ideal_minimum','ideal_maximum'] LOOP
   value:=(rule->>field)::double precision;
   IF (lo IS NOT NULL AND value<lo) OR (hi IS NOT NULL AND value>hi) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  END LOOP;
  IF (rule->>'ideal_minimum')::double precision>(rule->>'ideal_maximum')::double precision THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  rules:=rules||jsonb_build_array(rule||jsonb_build_object('unit',metric.unit));
 END LOOP;
 result:=payload||jsonb_build_object('id',identifier,'station_id',target,'version',coalesce(expected_version,0)+1,'status','DRAFT','rules',rules);
 IF expected_version IS NULL THEN
  INSERT INTO iot.aquaculture_live_configs(config_id,station_id,version,document) VALUES(identifier,target,1,result);
 ELSE
  UPDATE iot.aquaculture_live_configs SET document=result,version=version+1,updated_at=clock_timestamp() WHERE config_id=identifier;
 END IF;
 INSERT INTO iot.aquaculture_live_config_revisions(config_id,station_id,version,document) VALUES(identifier,target,coalesce(expected_version,0)+1,result);
 PERFORM admin_rpc.write_success_audit(actor,command_value,'aquaculture_live_config',identifier::text,old_value.document,result);
 PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',(command_value->>'idempotency_key_hash')::char(64),result);
 RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

ALTER FUNCTION admin_rpc.aquaculture_real_get(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.aquaculture_real_snapshot(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.aquaculture_real_write(UUID,UUID,JSONB,BIGINT,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_real_get(UUID),admin_rpc.aquaculture_real_snapshot(UUID),admin_rpc.aquaculture_real_write(UUID,UUID,JSONB,BIGINT,JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_real_get(UUID),admin_rpc.aquaculture_real_snapshot(UUID),admin_rpc.aquaculture_real_write(UUID,UUID,JSONB,BIGINT,JSONB) TO huahai_admin_login;
CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_real_contract_status()
RETURNS JSONB LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
 SELECT jsonb_build_object('state',(SELECT status FROM iam.schema_migrations WHERE migration_key='022_aquaculture_live_configs'),
 'applied',EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='022_aquaculture_live_configs' AND status='APPLIED' AND contract_checksum=encode(public.digest('022_aquaculture_live_configs:v1:2026-09-07','sha256'),'hex')),
 'force_rls',(SELECT count(*)=2 AND bool_and(relrowsecurity AND relforcerowsecurity) FROM pg_class WHERE oid IN('iot.aquaculture_live_configs'::regclass,'iot.aquaculture_live_config_revisions'::regclass)),
 'no_direct_access',NOT EXISTS(SELECT 1 FROM (VALUES('huahai_admin_login'),('huahai_runtime'))roles(name) CROSS JOIN (VALUES('iot.aquaculture_live_configs'),('iot.aquaculture_live_config_revisions'))tables(name)
  WHERE has_table_privilege(roles.name,tables.name,'SELECT,INSERT,UPDATE,DELETE')))
$$;
ALTER FUNCTION admin_rpc.aquaculture_real_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_real_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_real_contract_status() TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('022_aquaculture_live_configs',encode(public.digest('022_aquaculture_live_configs:v1:2026-09-07','sha256'),'hex'),'APPLIED',now(),now(),'{"draft_only":true,"activation":false}')
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=now();
COMMIT;
