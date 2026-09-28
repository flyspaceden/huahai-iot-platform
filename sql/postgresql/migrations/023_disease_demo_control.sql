\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$ BEGIN
 IF NOT EXISTS(
   SELECT 1 FROM iam.schema_migrations
   WHERE migration_key='022_aquaculture_live_configs' AND status='APPLIED'
     AND contract_checksum=encode(public.digest('022_aquaculture_live_configs:v1:2026-09-07','sha256'),'hex')
 ) THEN RAISE EXCEPTION '023 requires exact APPLIED 022'; END IF;
 IF EXISTS(
   SELECT 1 FROM iam.schema_migrations
   WHERE migration_key='023_disease_demo_control'
     AND contract_checksum<>encode(public.digest('023_disease_demo_control:v1:2026-09-28','sha256'),'hex')
 ) THEN RAISE EXCEPTION '023 checksum mismatch'; END IF;
END $$;

-- Persisted synthetic previews are isolated from real telemetry and alerts.
CREATE TABLE IF NOT EXISTS iot.disease_demo_runs (
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  sector TEXT NOT NULL CHECK(sector IN ('aquaculture','plant')),
  version BIGINT NOT NULL CHECK(version>0),
  scenario_id TEXT NOT NULL,
  run_id TEXT NOT NULL CHECK(run_id ~ '^[0-9a-f]{32}$'),
  seed INTEGER NOT NULL CHECK(seed BETWEEN 0 AND 1000000),
  step INTEGER NOT NULL CHECK(step BETWEEN 0 AND 36),
  source_type TEXT NOT NULL CHECK(source_type='TEST_GENERATOR'),
  data_truth TEXT NOT NULL CHECK(data_truth='TEST_ONLY'),
  snapshot JSONB NOT NULL CHECK(
    jsonb_typeof(snapshot)='object'
    AND snapshot->>'source_type'='TEST_GENERATOR'
    AND snapshot->>'data_truth'='TEST_ONLY'
  ),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(station_id,sector)
);
ALTER TABLE iot.disease_demo_runs OWNER TO huahai_schema_owner;
ALTER TABLE iot.disease_demo_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.disease_demo_runs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS disease_demo_station_scope ON iot.disease_demo_runs;
CREATE POLICY disease_demo_station_scope ON iot.disease_demo_runs
  FOR ALL TO huahai_admin_data_rpc_owner
  USING(iam.capability_allows_station(station_id))
  WITH CHECK(iam.capability_allows_station(station_id));
GRANT SELECT,INSERT,UPDATE ON iot.disease_demo_runs TO huahai_admin_data_rpc_owner;
REVOKE ALL ON iot.disease_demo_runs FROM PUBLIC,huahai_admin_login,huahai_runtime;

CREATE OR REPLACE FUNCTION admin_rpc.disease_demo_assert(target UUID, writing BOOLEAN)
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID;
BEGIN
 actor:=iam.require_capability(CASE WHEN writing THEN 'station.update' ELSE 'station.read' END);
 IF NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF NOT EXISTS(
   SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
   WHERE s.station_id=target AND s.status='ACTIVE' AND o.status='ACTIVE'
 ) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF writing AND NOT EXISTS(
   SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
     AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')
 ) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 RETURN actor;
END $$;
ALTER FUNCTION admin_rpc.disease_demo_assert(UUID,BOOLEAN) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.disease_demo_assert(UUID,BOOLEAN) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.disease_demo_assert(UUID,BOOLEAN) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.disease_demo_snapshot(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.disease_demo_assert(target,FALSE);
 RETURN jsonb_build_object(
   'station_id',target::text,'source_type','TEST_GENERATOR','data_truth','TEST_ONLY',
   'states',coalesce((
     SELECT jsonb_object_agg(sector,jsonb_build_object('version',version,'snapshot',snapshot))
     FROM iot.disease_demo_runs WHERE station_id=target
   ),'{}'::jsonb)
 );
END $$;
ALTER FUNCTION admin_rpc.disease_demo_snapshot(UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.disease_demo_snapshot(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.disease_demo_snapshot(UUID) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.disease_demo_write(
 target UUID, sector_value TEXT, operation_value TEXT, expected_version BIGINT,
 proposed JSONB, command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; current_row iot.disease_demo_runs%ROWTYPE; cached JSONB; current_version BIGINT;
        scenario_value TEXT; seed_value INTEGER; step_value INTEGER; next_value JSONB; result JSONB;
BEGIN
 IF sector_value NOT IN ('aquaculture','plant') OR operation_value NOT IN ('reset','advance','ack','task') THEN
   RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
 END IF;
 actor:=admin_rpc.disease_demo_assert(target,TRUE);
 IF actor IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF length(coalesce(command_value->>'idempotency_key_hash',''))<>64
    OR length(coalesce(command_value->>'request_hash',''))<>64 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text||':'||sector_value,0));
 SELECT * INTO current_row FROM iot.disease_demo_runs
   WHERE station_id=target AND sector=sector_value FOR UPDATE;
 cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
   nullif(command_value->>'idempotency_key_hash','')::char(64),
   (command_value->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN
   IF cached->>'station_id' IS DISTINCT FROM target::text OR cached->>'sector' IS DISTINCT FROM sector_value THEN
     RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED';
   END IF;
   RETURN jsonb_build_object('value',cached,'replayed',TRUE);
 END IF;
 current_version:=coalesce(current_row.version,0);
 IF current_version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF jsonb_typeof(proposed) IS DISTINCT FROM 'object'
    OR proposed->>'source_type' IS DISTINCT FROM 'TEST_GENERATOR'
    OR proposed->>'data_truth' IS DISTINCT FROM 'TEST_ONLY'
    OR proposed->>'sector' IS DISTINCT FROM sector_value
    OR jsonb_typeof(proposed->'scenario') IS DISTINCT FROM 'object'
    OR jsonb_typeof(proposed->'seed') IS DISTINCT FROM 'number'
    OR jsonb_typeof(proposed->'step') IS DISTINCT FROM 'number'
    OR jsonb_typeof(proposed->'events') IS DISTINCT FROM 'array'
    OR jsonb_typeof(proposed->'rules') IS DISTINCT FROM 'array'
    OR jsonb_typeof(proposed->'signals') IS DISTINCT FROM 'array'
 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 scenario_value:=proposed#>>'{scenario,id}';
 seed_value:=(proposed->>'seed')::integer;
 step_value:=(proposed->>'step')::integer;
 IF seed_value<0 OR seed_value>1000000 OR step_value<0 OR step_value>36
    OR (sector_value='aquaculture' AND scenario_value NOT IN
      ('water_baseline','water_decline','water_pathogen','water_parasite','water_gap'))
    OR (sector_value='plant' AND scenario_value NOT IN
      ('plant_baseline','plant_warm_wet','plant_pathogen','plant_irrigation','plant_gap'))
 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF current_row.version IS NOT NULL AND operation_value<>'reset' AND (
   proposed->>'run_id' IS DISTINCT FROM current_row.run_id
   OR scenario_value IS DISTINCT FROM current_row.scenario_id
   OR seed_value IS DISTINCT FROM current_row.seed
 ) THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF current_row.version IS NOT NULL AND operation_value='reset'
    AND proposed->>'run_id' IS NOT DISTINCT FROM current_row.run_id THEN
   RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
 END IF;
 IF operation_value='reset' AND step_value<>0 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF operation_value='advance' AND step_value<=current_row.step THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF operation_value IN ('ack','task') AND current_row.version IS NOT NULL AND step_value<>current_row.step THEN
   RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID';
 END IF;
 next_value:=proposed;
 result:=jsonb_build_object('station_id',target::text,'sector',sector_value,
   'version',current_version+1,'snapshot',next_value);
 IF current_row.version IS NULL THEN
   INSERT INTO iot.disease_demo_runs(station_id,sector,version,scenario_id,run_id,seed,step,
     source_type,data_truth,snapshot,updated_at)
   VALUES(target,sector_value,current_version+1,scenario_value,proposed->>'run_id',seed_value,step_value,
     'TEST_GENERATOR','TEST_ONLY',next_value,clock_timestamp());
 ELSE
   UPDATE iot.disease_demo_runs SET version=current_version+1,scenario_id=scenario_value,
     run_id=proposed->>'run_id',seed=seed_value,step=step_value,snapshot=next_value,
     updated_at=clock_timestamp()
   WHERE station_id=target AND sector=sector_value;
 END IF;
 PERFORM admin_rpc.write_success_audit(actor,command_value,'disease_demo',target::text||':'||sector_value,
   CASE WHEN current_row.version IS NULL THEN NULL ELSE current_row.snapshot END,next_value);
 PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
   nullif(command_value->>'idempotency_key_hash','')::char(64),result);
 RETURN jsonb_build_object('value',result,'replayed',FALSE);
END $$;
ALTER FUNCTION admin_rpc.disease_demo_write(UUID,TEXT,TEXT,BIGINT,JSONB,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.disease_demo_write(UUID,TEXT,TEXT,BIGINT,JSONB,JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.disease_demo_write(UUID,TEXT,TEXT,BIGINT,JSONB,JSONB) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.disease_demo_contract_status()
RETURNS JSONB LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
 SELECT jsonb_build_object(
   'applied',EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='023_disease_demo_control'
     AND status='APPLIED' AND contract_checksum=encode(public.digest('023_disease_demo_control:v1:2026-09-28','sha256'),'hex')),
   'force_rls',(SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='iot.disease_demo_runs'::regclass),
   'login_no_table_access',NOT has_table_privilege('huahai_admin_login','iot.disease_demo_runs','SELECT,INSERT,UPDATE,DELETE'),
   'runtime_no_write',NOT has_table_privilege('huahai_runtime','iot.disease_demo_runs','INSERT,UPDATE,DELETE'),
   'rpc_complete',to_regprocedure('admin_rpc.disease_demo_snapshot(uuid)') IS NOT NULL
     AND to_regprocedure('admin_rpc.disease_demo_write(uuid,text,text,bigint,jsonb,jsonb)') IS NOT NULL
 )
$$;
ALTER FUNCTION admin_rpc.disease_demo_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.disease_demo_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.disease_demo_contract_status() TO huahai_admin_login;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('023_disease_demo_control',encode(public.digest('023_disease_demo_control:v1:2026-09-28','sha256'),'hex'),
  'APPLIED',now(),now(),'{"source_type":"TEST_GENERATOR","data_truth":"TEST_ONLY","real_alerts_untouched":true}'::jsonb)
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at
WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
