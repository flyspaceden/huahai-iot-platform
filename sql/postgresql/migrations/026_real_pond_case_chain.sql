\set ON_ERROR_STOP on
-- Additive real-only pond/batch analysis. No demo, telemetry, medication or sales rewrite.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='026_real_pond_case_chain' AND contract_checksum<>encode(public.digest('026_real_pond_case_chain:v1:2026-10-09','sha256'),'hex')) THEN RAISE EXCEPTION '026 checksum mismatch'; END IF;
 IF to_regclass('iot.channel_ingest') IS NULL OR to_regclass('iot.measurement_points') IS NULL THEN
  RAISE EXCEPTION '026 requires durable V2 telemetry and measurement points'; END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_case_service_owner') THEN
  CREATE ROLE huahai_case_service_owner NOLOGIN NOINHERIT NOBYPASSRLS; END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS service_rpc;
GRANT USAGE ON SCHEMA service_rpc TO huahai_worker;
GRANT USAGE ON SCHEMA iot,iam,admin_rpc,service_rpc,public TO huahai_case_service_owner;
CREATE TABLE IF NOT EXISTS iot.real_ponds(
 pond_id uuid PRIMARY KEY, station_id uuid NOT NULL REFERENCES iot.stations,
 name text NOT NULL CHECK(length(btrim(name)) BETWEEN 1 AND 100),
 created_by uuid NOT NULL REFERENCES iam.admin_users, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(station_id,name), UNIQUE(pond_id,station_id)
);
CREATE TABLE IF NOT EXISTS iot.pond_case_profiles(
 profile_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), station_id uuid NOT NULL REFERENCES iot.stations,
 batch_id uuid NOT NULL REFERENCES iot.production_batches, pond_id uuid NOT NULL REFERENCES iot.real_ponds, pond_name text NOT NULL,
 config jsonb NOT NULL, version bigint NOT NULL CHECK(version>0), enabled boolean NOT NULL DEFAULT true,
 effective_at timestamptz NOT NULL DEFAULT now(), state_version bigint NOT NULL DEFAULT 0,
 latest_analysis jsonb, last_checked_at timestamptz, created_by uuid NOT NULL REFERENCES iam.admin_users,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(station_id,batch_id,pond_name),
 FOREIGN KEY(pond_id,station_id) REFERENCES iot.real_ponds(pond_id,station_id),
 CHECK(jsonb_typeof(config)='object'), CHECK(length(pond_name) BETWEEN 1 AND 100)
);
CREATE UNIQUE INDEX IF NOT EXISTS pond_case_one_enabled_pond_uq ON iot.pond_case_profiles(pond_id) WHERE enabled;
CREATE TABLE IF NOT EXISTS iot.pond_case_profile_versions(
 profile_id uuid NOT NULL REFERENCES iot.pond_case_profiles, version bigint NOT NULL,
 station_id uuid NOT NULL REFERENCES iot.stations, snapshot jsonb NOT NULL, created_at timestamptz DEFAULT now(),
 PRIMARY KEY(profile_id,version)
);
CREATE TABLE IF NOT EXISTS iot.pond_case_evaluations(
 evaluation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), profile_id uuid NOT NULL REFERENCES iot.pond_case_profiles,
 station_id uuid NOT NULL REFERENCES iot.stations, profile_version bigint NOT NULL,
 content_hash char(64) NOT NULL, snapshot jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(profile_id,profile_version,content_hash), CHECK(snapshot->>'source_type'='DEVICE'),
 CHECK(snapshot->>'mode'='ENVIRONMENT_REFERENCE')
);
CREATE TABLE IF NOT EXISTS iot.pond_disease_cases(
 case_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), station_id uuid NOT NULL REFERENCES iot.stations,
 batch_id uuid NOT NULL REFERENCES iot.production_batches, profile_id uuid NOT NULL REFERENCES iot.pond_case_profiles,
 profile_version bigint NOT NULL, context_snapshot jsonb NOT NULL, episode_key char(64) NOT NULL,
 case_kind text NOT NULL CHECK(case_kind IN('ENVIRONMENT','DATA_REVIEW')),
 source_type text NOT NULL DEFAULT 'DEVICE' CHECK(source_type='DEVICE'),
 evidence_state text NOT NULL DEFAULT 'ENVIRONMENT_REFERENCE' CHECK(evidence_state='ENVIRONMENT_REFERENCE'),
 status text NOT NULL DEFAULT 'OPEN' CHECK(status IN('OPEN','ACKNOWLEDGED','CLOSED_REVIEWED')),
 version bigint NOT NULL DEFAULT 1, first_evaluation_id uuid NOT NULL REFERENCES iot.pond_case_evaluations,
 latest_evaluation_id uuid NOT NULL REFERENCES iot.pond_case_evaluations,
 opened_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(profile_id,profile_version,episode_key)
);
CREATE TABLE IF NOT EXISTS iot.pond_case_notes(
 note_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), case_id uuid NOT NULL REFERENCES iot.pond_disease_cases,
 station_id uuid NOT NULL REFERENCES iot.stations, actor_id uuid NOT NULL REFERENCES iam.admin_users,
 action text NOT NULL CHECK(action IN('ACKNOWLEDGE','NOTE','CLOSE_REVIEW')),
 note text NOT NULL CHECK(length(btrim(note)) BETWEEN 1 AND 2000), created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS iot.pond_case_worker_health(
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), checked_at timestamptz NOT NULL
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['real_ponds','pond_case_profiles','pond_case_profile_versions','pond_case_evaluations','pond_disease_cases','pond_case_notes'] LOOP
  EXECUTE format('ALTER TABLE iot.%I OWNER TO huahai_schema_owner',t);
  EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC,huahai_admin_login,huahai_worker',t);
  EXECUTE format('DROP POLICY IF EXISTS case_admin_scope ON iot.%I',t);
  EXECUTE format('CREATE POLICY case_admin_scope ON iot.%I TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id)) WITH CHECK(iam.capability_allows_station(station_id))',t);
  EXECUTE format('DROP POLICY IF EXISTS case_service_scope ON iot.%I',t);
  EXECUTE format('CREATE POLICY case_service_scope ON iot.%I TO huahai_case_service_owner USING(true) WITH CHECK(true)',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['stations','organizations','gateways','production_batches','measurement_points','sensor_configuration_state','sensor_configuration_versions','channel_ingest'] LOOP
  EXECUTE format('GRANT SELECT ON iot.%I TO huahai_case_service_owner',t);
  EXECUTE format('DROP POLICY IF EXISTS case_service_read ON iot.%I',t);
  EXECUTE format('CREATE POLICY case_service_read ON iot.%I FOR SELECT TO huahai_case_service_owner USING(true)',t);
 END LOOP;
END $$;
GRANT SELECT,INSERT,UPDATE ON iot.pond_case_profiles,iot.pond_disease_cases TO huahai_admin_data_rpc_owner;
GRANT SELECT,INSERT ON iot.real_ponds TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.real_ponds TO huahai_case_service_owner;
GRANT SELECT,INSERT ON iot.pond_case_profile_versions,iot.pond_case_notes TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.pond_case_evaluations TO huahai_admin_data_rpc_owner;
GRANT SELECT,UPDATE ON iot.pond_case_profiles TO huahai_case_service_owner;
GRANT SELECT,INSERT,UPDATE ON iot.pond_disease_cases TO huahai_case_service_owner;
GRANT SELECT,INSERT ON iot.pond_case_evaluations TO huahai_case_service_owner;
REVOKE ALL ON iot.pond_case_worker_health FROM PUBLIC,huahai_admin_login,huahai_worker;
GRANT SELECT,INSERT,UPDATE ON iot.pond_case_worker_health TO huahai_case_service_owner;
GRANT SELECT ON iot.pond_case_worker_health TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION iot.case_channel_catalog(target uuid) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',g.gateway_id,'channel_id',ch->>'channel_id',
 'asset_id',d->>'asset_id','point_id',d->>'point_id','point_name',p.name,
 'metric_code',(o->>'metric_code')::int,'unit',o->>'unit','config_revision',v.revision,
 'binding_revision',(ch->>'binding_revision')::bigint) ORDER BY g.gateway_id,ch->>'channel_id'),'[]'::jsonb)
 FROM iot.gateways g JOIN iot.sensor_configuration_state st USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=st.reported_revision
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 CROSS JOIN LATERAL jsonb_array_elements(d->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(d->'template'->'outputs') o
 JOIN iot.measurement_points p ON p.point_id::text=d->>'point_id' AND p.station_id=g.station_id
 WHERE g.station_id=target AND g.auth_status='ACTIVE' AND v.station_id=target AND v.node_id=g.node_id
 AND st.reported_hash=v.payload_hash AND d->>'enabled'='true' AND ch->>'enabled'='true'
 AND o->>'channel_key'=ch->>'channel_key' AND o->>'unit'=CASE (o->>'metric_code')::int WHEN 41201 THEN '℃' WHEN 41202 THEN '—' WHEN 41204 THEN 'μS/cm' WHEN 41206 THEN 'mg/L' END
$$;
ALTER FUNCTION iot.case_channel_catalog(uuid) OWNER TO huahai_case_service_owner;
REVOKE ALL ON FUNCTION iot.case_channel_catalog(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.case_channel_catalog(uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.pond_case_assert(target uuid, action_value text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor uuid;
BEGIN
 actor:=iam.require_capability(action_value);
 IF NOT iam.capability_allows_station(target) OR NOT EXISTS(
 SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
 WHERE s.station_id=target AND s.status='ACTIVE' AND o.status='ACTIVE' AND s.source_type<>'TEST_GENERATOR' AND s.data_truth<>'TEST_ONLY') THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN actor;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.pond_case_profiles(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.pond_case_assert(target,'station.read');
 RETURN jsonb_build_object('station_id',target,'source_type','DEVICE','purpose','REAL_CASE_CHAIN',
 'profiles',coalesce((SELECT jsonb_agg(to_jsonb(p) ORDER BY p.created_at) FROM iot.pond_case_profiles p WHERE station_id=target),'[]'::jsonb),
 'ponds',coalesce((SELECT jsonb_agg(to_jsonb(p) ORDER BY p.name) FROM iot.real_ponds p WHERE station_id=target),'[]'::jsonb),
 'channels',iot.case_channel_catalog(target),
 'batches',coalesce((SELECT jsonb_agg(jsonb_build_object('batch_id',batch_id,'batch_code',batch_code,'commodity',species,'status',status))
 FROM iot.production_batches WHERE station_id=target AND status='ACTIVE' AND coalesce(traceability->>'source_type','ADMIN_MANAGED')<>'TEST_GENERATOR' AND coalesce(traceability->>'data_truth','FIELD_UNVERIFIED')<>'TEST_ONLY' AND coalesce(traceability->>'not_field_batch','false')='false'),'[]'::jsonb),
 'worker_checked_at',(SELECT checked_at FROM iot.pond_case_worker_health WHERE singleton));
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.pond_case_configure(target uuid,id uuid,expected bigint,proposed jsonb,cmd jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor uuid; old iot.pond_case_profiles%ROWTYPE; cached jsonb; selected jsonb; ch jsonb; binding jsonb;
 bindings jsonb:='[]'; result jsonb; b uuid; pond uuid;
BEGIN
 actor:=admin_rpc.pond_case_assert(target,'station.update');
 IF actor IS DISTINCT FROM (cmd->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF proposed - ARRAY['pond_id','pond_name','batch_id','species_name','scientific_name','growth_stage','confirmed_same_pond','enabled','channels','water_type','age_days','estimated_fish_count','average_weight_g','water_volume_m3','husbandry_observed_on']<>'{}'::jsonb
 OR NOT proposed ?& ARRAY['pond_id','pond_name','batch_id','species_name','scientific_name','growth_stage','confirmed_same_pond','enabled','channels']
 OR jsonb_typeof(proposed->'channels') IS DISTINCT FROM 'array' OR jsonb_array_length(proposed->'channels') NOT BETWEEN 1 AND 4
 OR jsonb_typeof(proposed->'enabled') IS DISTINCT FROM 'boolean'
 OR proposed->'confirmed_same_pond' IS DISTINCT FROM 'true'::jsonb
 OR btrim(coalesce(proposed->>'pond_name',''))='' OR length(proposed->>'pond_name')>100
 OR btrim(coalesce(proposed->>'species_name',''))='' OR length(proposed->>'species_name')>100
 OR btrim(coalesce(proposed->>'growth_stage',''))='' OR length(proposed->>'growth_stage')>100
 OR length(coalesce(proposed->>'scientific_name',''))>100 OR length(proposed::text)>16000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF coalesce(proposed->>'water_type','UNKNOWN') NOT IN('FRESHWATER','BRACKISH','MARINE','UNKNOWN')
 OR (proposed->>'age_days')::integer NOT BETWEEN 0 AND 3650
 OR (proposed->>'estimated_fish_count')::bigint NOT BETWEEN 0 AND 1000000000
 OR ((proposed->>'average_weight_g')::numeric<=0 OR (proposed->>'average_weight_g')::numeric>1000000)
 OR ((proposed->>'water_volume_m3')::numeric<=0 OR (proposed->>'water_volume_m3')::numeric>1000000000)
 OR (proposed->>'husbandry_observed_on')::date>(now() AT TIME ZONE 'Asia/Shanghai')::date
 OR (EXISTS(SELECT 1 FROM unnest(ARRAY['age_days','estimated_fish_count','average_weight_g','water_volume_m3']) k WHERE proposed->>k IS NOT NULL) AND proposed->>'husbandry_observed_on' IS NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 b:=(proposed->>'batch_id')::uuid;
 pond:=(proposed->>'pond_id')::uuid;
 PERFORM 1 FROM iot.production_batches WHERE batch_id=b AND station_id=target AND status='ACTIVE' AND coalesce(traceability->>'source_type','ADMIN_MANAGED')<>'TEST_GENERATOR' AND coalesce(traceability->>'data_truth','FIELD_UNVERIFIED')<>'TEST_ONLY' AND coalesce(traceability->>'not_field_batch','false')='false' FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text||':pond-case-bindings',0));
 cached:=admin_rpc.begin_idempotent_write(actor,cmd->>'route_key',(cmd->>'idempotency_key_hash')::char(64),(cmd->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 SELECT * INTO old FROM iot.pond_case_profiles WHERE profile_id=id AND station_id=target FOR UPDATE;
 IF coalesce(old.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF EXISTS(SELECT 1 FROM iot.pond_case_profiles WHERE profile_id=id AND station_id<>target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF old.pond_id IS NOT NULL AND old.pond_id<>pond THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF EXISTS(SELECT 1 FROM iot.real_ponds WHERE pond_id=pond AND (station_id<>target OR name<>proposed->>'pond_name')) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 INSERT INTO iot.real_ponds(pond_id,station_id,name,created_by) VALUES(pond,target,proposed->>'pond_name',actor) ON CONFLICT(pond_id) DO NOTHING;
 IF NOT EXISTS(SELECT 1 FROM iot.real_ponds WHERE pond_id=pond AND station_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF proposed->'enabled'='true'::jsonb AND EXISTS(SELECT 1 FROM iot.pond_case_profiles WHERE pond_id=pond AND enabled AND profile_id<>id) THEN RAISE EXCEPTION 'HUAI_REASON:POND_BINDING_CONFLICT'; END IF;
 selected:=iot.case_channel_catalog(target);
 FOR ch IN SELECT value FROM jsonb_array_elements(proposed->'channels') LOOP
  IF ch-ARRAY['gateway_id','channel_id']<>'{}'::jsonb THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  SELECT value INTO binding FROM jsonb_array_elements(selected) WHERE value->>'gateway_id'=ch->>'gateway_id' AND value->>'channel_id'=ch->>'channel_id';
  IF binding IS NULL OR EXISTS(SELECT 1 FROM jsonb_array_elements(bindings) x WHERE x->>'metric_code'=binding->>'metric_code') THEN
   RAISE EXCEPTION 'HUAI_REASON:CHANNEL_BINDING_INVALID'; END IF;
  IF proposed->'enabled'='true'::jsonb AND EXISTS(SELECT 1 FROM iot.pond_case_profiles p CROSS JOIN LATERAL jsonb_array_elements(p.config->'channels') c
   WHERE p.station_id=target AND p.profile_id<>id AND p.enabled AND c->>'gateway_id'=binding->>'gateway_id' AND c->>'channel_id'=binding->>'channel_id') THEN
   RAISE EXCEPTION 'HUAI_REASON:CHANNEL_BINDING_CONFLICT'; END IF;
  bindings:=bindings||jsonb_build_array(binding);
 END LOOP;
 proposed:=jsonb_set(proposed,'{channels}',bindings);
 INSERT INTO iot.pond_case_profiles(profile_id,station_id,batch_id,pond_id,pond_name,config,version,enabled,created_by)
 VALUES(id,target,b,pond,proposed->>'pond_name',proposed,expected+1,(proposed->>'enabled')::boolean,actor)
 ON CONFLICT(profile_id) DO UPDATE SET batch_id=b,pond_name=excluded.pond_name,config=proposed,version=expected+1,
 enabled=excluded.enabled,effective_at=now(),state_version=0,latest_analysis=NULL,last_checked_at=NULL;
 SELECT to_jsonb(p) INTO result FROM iot.pond_case_profiles p WHERE profile_id=id;
 INSERT INTO iot.pond_case_profile_versions(profile_id,version,station_id,snapshot) VALUES(id,expected+1,target,result);
 PERFORM admin_rpc.write_success_audit(actor,cmd,'pond_case_profile',id::text,to_jsonb(old),result);
 PERFORM admin_rpc.finish_idempotent_write(actor,cmd->>'route_key',(cmd->>'idempotency_key_hash')::char(64),result);
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.pond_case_pause(target uuid,id uuid,expected bigint,cmd jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor uuid; p iot.pond_case_profiles%ROWTYPE; cached jsonb; result jsonb;
BEGIN
 actor:=admin_rpc.pond_case_assert(target,'station.update');
 IF actor IS DISTINCT FROM (cmd->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 cached:=admin_rpc.begin_idempotent_write(actor,cmd->>'route_key',(cmd->>'idempotency_key_hash')::char(64),(cmd->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 SELECT * INTO p FROM iot.pond_case_profiles WHERE profile_id=id AND station_id=target FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF p.version<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 UPDATE iot.pond_case_profiles SET enabled=false,config=jsonb_set(config,'{enabled}','false'),version=version+1,effective_at=now(),state_version=0,latest_analysis=NULL,last_checked_at=NULL WHERE profile_id=id;
 SELECT to_jsonb(x) INTO result FROM iot.pond_case_profiles x WHERE profile_id=id;
 INSERT INTO iot.pond_case_profile_versions(profile_id,version,station_id,snapshot) VALUES(id,p.version+1,target,result);
 PERFORM admin_rpc.write_success_audit(actor,cmd,'pond_case_profile',id::text,to_jsonb(p),result);
 PERFORM admin_rpc.finish_idempotent_write(actor,cmd->>'route_key',(cmd->>'idempotency_key_hash')::char(64),result);
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.pond_cases(target uuid,selected uuid DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE result jsonb;
BEGIN
 PERFORM admin_rpc.pond_case_assert(target,'alert.read');
 IF selected IS NULL THEN
  RETURN coalesce((SELECT jsonb_agg(to_jsonb(c)||jsonb_build_object('summary',e.snapshot->>'summary','pond_name',c.context_snapshot->>'pond_name') ORDER BY c.opened_at DESC)
   FROM (SELECT * FROM iot.pond_disease_cases WHERE station_id=target ORDER BY opened_at DESC LIMIT 100) c
   JOIN iot.pond_case_evaluations e ON e.evaluation_id=c.latest_evaluation_id),'[]'::jsonb);
 END IF;
 SELECT to_jsonb(c)||jsonb_build_object('first_analysis',first_e.snapshot,'latest_analysis',last_e.snapshot,
  'notes',coalesce((SELECT jsonb_agg(to_jsonb(n) ORDER BY created_at) FROM iot.pond_case_notes n WHERE n.case_id=c.case_id),'[]'::jsonb)) INTO result
 FROM iot.pond_disease_cases c JOIN iot.pond_case_evaluations first_e ON first_e.evaluation_id=c.first_evaluation_id
 JOIN iot.pond_case_evaluations last_e ON last_e.evaluation_id=c.latest_evaluation_id
 WHERE c.station_id=target AND c.case_id=selected;
 IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN result;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.pond_case_note(target uuid,id uuid,expected bigint,action_value text,note_value text,cmd jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor uuid; c iot.pond_disease_cases%ROWTYPE; cached jsonb; result jsonb;
BEGIN
 actor:=admin_rpc.pond_case_assert(target,'alert.ack');
 IF actor IS DISTINCT FROM (cmd->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF action_value NOT IN('ACKNOWLEDGE','NOTE','CLOSE_REVIEW') OR length(btrim(note_value)) NOT BETWEEN 1 AND 2000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 cached:=admin_rpc.begin_idempotent_write(actor,cmd->>'route_key',(cmd->>'idempotency_key_hash')::char(64),(cmd->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 SELECT * INTO c FROM iot.pond_disease_cases WHERE case_id=id AND station_id=target FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF c.version<>expected OR c.status='CLOSED_REVIEWED' THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 UPDATE iot.pond_disease_cases SET status=CASE action_value WHEN 'ACKNOWLEDGE' THEN 'ACKNOWLEDGED' WHEN 'CLOSE_REVIEW' THEN 'CLOSED_REVIEWED' ELSE status END,
 version=version+1,updated_at=now() WHERE case_id=id;
 INSERT INTO iot.pond_case_notes(case_id,station_id,actor_id,action,note) VALUES(id,target,actor,action_value,note_value);
 SELECT to_jsonb(x) INTO result FROM iot.pond_disease_cases x WHERE case_id=id;
 PERFORM admin_rpc.write_success_audit(actor,cmd,'pond_disease_case',id::text,to_jsonb(c),result);
 PERFORM admin_rpc.finish_idempotent_write(actor,cmd->>'route_key',(cmd->>'idempotency_key_hash')::char(64),result);
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION service_rpc.pond_case_jobs(after_id uuid DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN
 IF NOT pg_has_role(session_user,'huahai_worker','MEMBER') THEN RAISE EXCEPTION 'Worker required'; END IF;
 INSERT INTO iot.pond_case_worker_health(singleton,checked_at) VALUES(true,now()) ON CONFLICT(singleton) DO UPDATE SET checked_at=excluded.checked_at;
 RETURN coalesce((SELECT jsonb_agg(profile_id ORDER BY profile_id) FROM (SELECT p.profile_id
 FROM iot.pond_case_profiles p JOIN iot.production_batches b USING(batch_id) JOIN iot.stations s ON s.station_id=p.station_id
 JOIN iot.organizations o USING(organization_id) WHERE p.enabled AND b.status='ACTIVE' AND b.station_id=p.station_id
 AND coalesce(b.traceability->>'source_type','ADMIN_MANAGED')<>'TEST_GENERATOR' AND coalesce(b.traceability->>'data_truth','FIELD_UNVERIFIED')<>'TEST_ONLY' AND coalesce(b.traceability->>'not_field_batch','false')='false' AND s.source_type<>'TEST_GENERATOR' AND s.data_truth<>'TEST_ONLY' AND s.status='ACTIVE' AND o.status='ACTIVE'
 AND (after_id IS NULL OR p.profile_id>after_id) ORDER BY profile_id LIMIT 50) x),'[]'::jsonb);
END $$;
CREATE OR REPLACE FUNCTION service_rpc.pond_case_job(id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE p iot.pond_case_profiles%ROWTYPE; catalog jsonb; ok boolean; rows jsonb; count_value integer;
BEGIN
 IF NOT pg_has_role(session_user,'huahai_worker','MEMBER') THEN RAISE EXCEPTION 'Worker required'; END IF;
 SELECT * INTO p FROM iot.pond_case_profiles WHERE profile_id=id AND enabled;
 IF NOT FOUND THEN RETURN NULL; END IF;
 catalog:=iot.case_channel_catalog(p.station_id);
 SELECT NOT EXISTS(SELECT 1 FROM jsonb_array_elements(p.config->'channels') x WHERE NOT catalog @> jsonb_build_array(x-'point_name')) INTO ok;
 SELECT count(*),coalesce(jsonb_agg(item ORDER BY observed_at_ms,event_id),'[]'::jsonb) INTO count_value,rows FROM (
 SELECT e.event_id,e.observed_at_ms,jsonb_build_object('event_id',e.event_id,'station_id',e.station_id,'gateway_id',e.gateway_id,
 'channel_id',e.frozen->>'channel_id','asset_id',e.frozen->>'asset_id','point_id',e.frozen->>'point_id',
 'metric_code',(e.frozen->>'metric_code')::int,'unit',e.frozen->>'unit','value',e.frozen->'value','quality',e.frozen->>'quality',
 'calibration_state',e.frozen->>'calibration_state','source_type',e.frozen->>'source_type','state',e.state,
 'observed_at',to_timestamp(e.observed_at_ms/1000.0),'stored_at',e.stored_at,
 'config_revision',(e.frozen->>'config_revision')::bigint,'binding_revision',(e.frozen->>'binding_revision')::bigint) item
 FROM iot.channel_ingest e WHERE ok AND e.station_id=p.station_id AND e.state='STORED' AND e.stored_at IS NOT NULL
 AND e.frozen->>'source_type'='DEVICE' AND e.observed_at_ms>=greatest(extract(epoch FROM p.effective_at)*1000,extract(epoch FROM now()-interval '5 minutes')*1000)
 AND e.observed_at_ms<=extract(epoch FROM now())*1000 AND e.stored_at<=now()
 AND EXISTS(SELECT 1 FROM jsonb_array_elements(p.config->'channels') x WHERE x->>'gateway_id'=e.gateway_id::text
 AND x->>'channel_id'=e.frozen->>'channel_id' AND x->>'asset_id'=e.frozen->>'asset_id' AND x->>'point_id'=e.frozen->>'point_id'
 AND x->>'config_revision'=e.frozen->>'config_revision' AND x->>'binding_revision'=e.frozen->>'binding_revision'
 AND x->>'metric_code'=e.frozen->>'metric_code' AND x->>'unit'=e.frozen->>'unit')
 ORDER BY e.observed_at_ms DESC,e.event_id LIMIT 2001) evidence;
 RETURN jsonb_build_object('profile',p.config||jsonb_build_object('profile_id',p.profile_id,'station_id',p.station_id,'version',p.version,'effective_at',p.effective_at),
 'state_version',p.state_version,'previous',p.latest_analysis,'checked_at',now(),'binding_valid',ok,'truncated',count_value>2000,'readings',rows);
END $$;
CREATE OR REPLACE FUNCTION service_rpc.pond_case_commit(id uuid,v bigint,expected bigint,analysis jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE p iot.pond_case_profiles%ROWTYPE; e uuid; fingerprint char(64); existing uuid; sample jsonb;
BEGIN
 IF NOT pg_has_role(session_user,'huahai_worker','MEMBER') THEN RAISE EXCEPTION 'Worker required'; END IF;
 SELECT * INTO p FROM iot.pond_case_profiles WHERE profile_id=id AND enabled FOR UPDATE;
 IF NOT FOUND OR p.version<>v OR p.state_version<>expected THEN RETURN false; END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.production_batches b JOIN iot.stations s ON s.station_id=b.station_id JOIN iot.organizations o USING(organization_id)
 WHERE b.batch_id=p.batch_id AND b.station_id=p.station_id AND b.status='ACTIVE' AND coalesce(b.traceability->>'source_type','ADMIN_MANAGED')<>'TEST_GENERATOR' AND coalesce(b.traceability->>'data_truth','FIELD_UNVERIFIED')<>'TEST_ONLY' AND coalesce(b.traceability->>'not_field_batch','false')='false'
 AND s.status='ACTIVE' AND o.status='ACTIVE' AND s.source_type<>'TEST_GENERATOR' AND s.data_truth<>'TEST_ONLY') THEN RETURN false; END IF;
 IF analysis->>'source_type' IS DISTINCT FROM 'DEVICE' OR analysis->>'mode' IS DISTINCT FROM 'ENVIRONMENT_REFERENCE'
 OR analysis->>'data_truth' IS DISTINCT FROM 'FIELD_UNVERIFIED'
 OR analysis->>'checked_at' IS NULL
 OR jsonb_typeof(analysis->'evidence_ids') IS DISTINCT FROM 'array'
 OR jsonb_typeof(coalesce(analysis->'evidence','[]'::jsonb)) IS DISTINCT FROM 'array'
 OR jsonb_typeof(analysis->'findings') IS DISTINCT FROM 'array'
 OR analysis->>'status' IS NULL OR analysis->>'status' NOT IN('INSUFFICIENT','REVIEW','OBSERVING') OR length(analysis::text)>1000000
 OR (analysis->>'checked_at')::timestamptz>now()+interval '5 seconds' OR (analysis->>'checked_at')::timestamptz<now()-interval '2 minutes' THEN
  RAISE EXCEPTION 'Invalid reference assessment'; END IF;
 IF analysis->>'case_kind'='ENVIRONMENT' AND (analysis->>'status'<>'REVIEW' OR jsonb_array_length(analysis->'findings')=0 OR jsonb_array_length(analysis->'evidence_ids')<2)
 OR analysis->>'case_kind'='DATA_REVIEW' AND (analysis->>'status'<>'INSUFFICIENT' OR jsonb_array_length(analysis->'findings')<>0)
 OR analysis->>'status'='REVIEW' AND coalesce(analysis->>'case_kind','')<>'ENVIRONMENT'
 OR analysis->>'case_kind' IS NOT NULL AND analysis->>'case_kind' NOT IN('ENVIRONMENT','DATA_REVIEW')
 OR analysis->>'case_kind' IS NOT NULL AND coalesce(analysis->>'episode_key','')!~'^[a-f0-9]{64}$' THEN RAISE EXCEPTION 'Invalid reference case'; END IF;
 IF EXISTS((SELECT jsonb_array_elements_text(analysis->'evidence_ids')) EXCEPT (SELECT x->>'event_id' FROM jsonb_array_elements(coalesce(analysis->'evidence','[]')) x))
 OR EXISTS((SELECT x->>'event_id' FROM jsonb_array_elements(coalesce(analysis->'evidence','[]')) x) EXCEPT (SELECT jsonb_array_elements_text(analysis->'evidence_ids')))
 OR jsonb_array_length(analysis->'evidence_ids')<>(SELECT count(DISTINCT x) FROM jsonb_array_elements_text(analysis->'evidence_ids') x)
 OR jsonb_array_length(coalesce(analysis->'evidence','[]'))<>jsonb_array_length(analysis->'evidence_ids') THEN RAISE EXCEPTION 'Evidence reference mismatch'; END IF;
 FOR sample IN SELECT value FROM jsonb_array_elements(coalesce(analysis->'evidence','[]')) LOOP
  IF sample->>'source_type' IS DISTINCT FROM 'DEVICE' OR sample->>'state' IS DISTINCT FROM 'STORED'
  OR NOT EXISTS(SELECT 1 FROM iot.channel_ingest x WHERE x.event_id=(sample->>'event_id')::uuid AND x.station_id=p.station_id
   AND sample->>'station_id'=x.station_id::text AND sample->>'gateway_id'=x.gateway_id::text
   AND x.state='STORED' AND x.stored_at IS NOT NULL AND x.frozen->>'source_type'='DEVICE'
   AND x.frozen->'value'=sample->'value' AND x.frozen->>'quality'=sample->>'quality'
   AND x.frozen->>'calibration_state'=sample->>'calibration_state'
   AND (sample->>'observed_at')::timestamptz=to_timestamp(x.observed_at_ms/1000.0)
   AND (sample->>'stored_at')::timestamptz=x.stored_at
   AND x.observed_at_ms>=greatest(extract(epoch FROM p.effective_at)*1000,extract(epoch FROM (analysis->>'checked_at')::timestamptz-interval '5 minutes')*1000)
   AND x.observed_at_ms<=extract(epoch FROM (analysis->>'checked_at')::timestamptz)*1000 AND x.stored_at<=(analysis->>'checked_at')::timestamptz
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(p.config->'channels') b WHERE b->>'gateway_id'=x.gateway_id::text
    AND b->>'channel_id'=x.frozen->>'channel_id' AND b->>'binding_revision'=x.frozen->>'binding_revision'
    AND b->>'config_revision'=x.frozen->>'config_revision' AND b->>'asset_id'=x.frozen->>'asset_id' AND b->>'point_id'=x.frozen->>'point_id'
    AND b->>'metric_code'=x.frozen->>'metric_code' AND b->>'unit'=x.frozen->>'unit'
    AND sample->>'channel_id'=b->>'channel_id' AND sample->>'asset_id'=b->>'asset_id' AND sample->>'point_id'=b->>'point_id'
    AND sample->>'config_revision'=b->>'config_revision' AND sample->>'binding_revision'=b->>'binding_revision'
    AND sample->>'metric_code'=b->>'metric_code' AND sample->>'unit'=b->>'unit')) THEN RAISE EXCEPTION 'Invalid DEVICE evidence'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(analysis->'findings') f WHERE jsonb_typeof(f->'evidence_ids') IS DISTINCT FROM 'array'
  OR jsonb_array_length(f->'evidence_ids')=0 OR NOT ((analysis->'evidence_ids') @> (f->'evidence_ids'))) THEN RAISE EXCEPTION 'Invalid finding references'; END IF;
 -- If device configuration changed while calculation ran, discard stale calculation.
 IF analysis->>'status'<>'INSUFFICIENT' AND EXISTS(SELECT 1 FROM jsonb_array_elements(p.config->'channels') x
 WHERE NOT iot.case_channel_catalog(p.station_id) @> jsonb_build_array(x-'point_name')) THEN RETURN false; END IF;
 fingerprint:=encode(public.digest((analysis-ARRAY['checked_at','summary_hash'])::text,'sha256'),'hex');
 SELECT evaluation_id INTO e FROM iot.pond_case_evaluations WHERE profile_id=id AND profile_version=v AND content_hash=fingerprint;
 IF e IS NULL THEN
  INSERT INTO iot.pond_case_evaluations(profile_id,station_id,profile_version,content_hash,snapshot) VALUES(id,p.station_id,v,fingerprint,analysis) RETURNING evaluation_id INTO e;
 END IF;
 IF analysis->>'case_kind' IN('ENVIRONMENT','DATA_REVIEW') THEN
  INSERT INTO iot.pond_disease_cases(station_id,batch_id,profile_id,profile_version,context_snapshot,episode_key,case_kind,first_evaluation_id,latest_evaluation_id)
  VALUES(p.station_id,p.batch_id,id,v,p.config,(analysis->>'episode_key')::char(64),analysis->>'case_kind',e,e)
  ON CONFLICT(profile_id,profile_version,episode_key) DO UPDATE SET
 version=iot.pond_disease_cases.version+CASE WHEN iot.pond_disease_cases.latest_evaluation_id<>excluded.latest_evaluation_id THEN 1 ELSE 0 END,
 latest_evaluation_id=excluded.latest_evaluation_id,updated_at=now();
 END IF;
 UPDATE iot.pond_case_profiles SET latest_analysis=analysis,last_checked_at=now(),state_version=state_version+1 WHERE profile_id=id;
 RETURN true;
END $$;
DO $$ DECLARE signature text; BEGIN
 FOREACH signature IN ARRAY ARRAY['admin_rpc.pond_case_assert(uuid,text)','admin_rpc.pond_case_profiles(uuid)',
 'admin_rpc.pond_case_pause(uuid,uuid,bigint,jsonb)','admin_rpc.pond_case_configure(uuid,uuid,bigint,jsonb,jsonb)','admin_rpc.pond_cases(uuid,uuid)',
 'admin_rpc.pond_case_note(uuid,uuid,bigint,text,text,jsonb)'] LOOP
  EXECUTE 'ALTER FUNCTION '||signature||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION '||signature||' FROM PUBLIC,huahai_worker';
 END LOOP;
 FOREACH signature IN ARRAY ARRAY['service_rpc.pond_case_jobs(uuid)','service_rpc.pond_case_job(uuid)',
 'service_rpc.pond_case_commit(uuid,bigint,bigint,jsonb)'] LOOP
  EXECUTE 'ALTER FUNCTION '||signature||' OWNER TO huahai_case_service_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION '||signature||' FROM PUBLIC,huahai_admin_login';
  EXECUTE 'GRANT EXECUTE ON FUNCTION '||signature||' TO huahai_worker';
 END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_case_pause(uuid,uuid,bigint,jsonb),admin_rpc.pond_case_profiles(uuid),admin_rpc.pond_case_configure(uuid,uuid,bigint,jsonb,jsonb),
 admin_rpc.pond_cases(uuid,uuid),admin_rpc.pond_case_note(uuid,uuid,bigint,text,text,jsonb) TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('026_real_pond_case_chain',encode(public.digest('026_real_pond_case_chain:v1:2026-10-09','sha256'),'hex'),'APPLIED',now(),now(),'{"real_only":true,"medication_and_sales_untouched":true}')
ON CONFLICT(migration_key) DO UPDATE SET last_verified_at=now() WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
