\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='023_disease_demo_control' AND status='APPLIED' AND contract_checksum=encode(public.digest('023_disease_demo_control:v1:2026-09-28','sha256'),'hex')) THEN RAISE EXCEPTION '024 requires exact 023'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='024_water_monitor_commissioning' AND contract_checksum<>encode(public.digest('024_water_monitor_commissioning:v1:2026-09-29','sha256'),'hex')) THEN RAISE EXCEPTION '024 checksum mismatch'; END IF;
END $$;
CREATE TABLE IF NOT EXISTS iot.water_monitor_commissioning(
 station_id UUID PRIMARY KEY REFERENCES iot.stations(station_id),
 version BIGINT NOT NULL CHECK(version>0),state_version BIGINT NOT NULL DEFAULT 0 CHECK(state_version>=0),
 config JSONB NOT NULL CHECK(jsonb_typeof(config)='object'),
 state JSONB NOT NULL DEFAULT '{"channels":{},"events":[]}' CHECK(jsonb_typeof(state)='object'),
 purpose TEXT NOT NULL DEFAULT 'COMMISSIONING' CHECK(purpose='COMMISSIONING'),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE iot.water_monitor_commissioning OWNER TO huahai_schema_owner;
ALTER TABLE iot.water_monitor_commissioning ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.water_monitor_commissioning FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS water_monitor_scope ON iot.water_monitor_commissioning;
CREATE POLICY water_monitor_scope ON iot.water_monitor_commissioning TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_station(station_id)) WITH CHECK(iam.capability_allows_station(station_id));
GRANT SELECT,INSERT,UPDATE ON iot.water_monitor_commissioning TO huahai_admin_data_rpc_owner;
REVOKE ALL ON iot.water_monitor_commissioning FROM PUBLIC,huahai_admin_login,huahai_runtime;

CREATE OR REPLACE FUNCTION admin_rpc.water_monitor_read(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.disease_demo_assert(target,FALSE);
 RETURN coalesce((SELECT jsonb_build_object('version',version,'state_version',state_version,'config',config,'state',state)
  FROM iot.water_monitor_commissioning WHERE station_id=target),
  '{"version":0,"state_version":0,"config":null,"state":{"channels":{},"events":[]}}'::jsonb);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.water_monitor_configure(target UUID,expected BIGINT,proposed JSONB,command_value JSONB)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID;cached JSONB;old_row iot.water_monitor_commissioning%ROWTYPE;rule JSONB;result JSONB;reset_state JSONB;
BEGIN
 actor:=admin_rpc.disease_demo_assert(target,TRUE);
 IF actor IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF length(coalesce(command_value->>'idempotency_key_hash',''))<>64 OR length(coalesce(command_value->>'request_hash',''))<>64 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text||':water-monitor',0));
 cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',(command_value->>'idempotency_key_hash')::char(64),(command_value->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN
  IF cached->>'station_id' IS DISTINCT FROM target::text THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
  RETURN jsonb_build_object('value',cached,'replayed',TRUE);
 END IF;
 SELECT * INTO old_row FROM iot.water_monitor_commissioning WHERE station_id=target FOR UPDATE;
 IF coalesce(old_row.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF jsonb_typeof(proposed) IS DISTINCT FROM 'object' OR length(proposed::text)>32000
  OR jsonb_typeof(proposed->'enabled') IS DISTINCT FROM 'boolean'
  OR btrim(coalesce(proposed->>'unit_name',''))='' OR length(proposed->>'unit_name')>100
  OR jsonb_typeof(proposed->'rules') IS DISTINCT FROM 'array'
  OR jsonb_array_length(proposed->'rules') NOT BETWEEN 1 AND 4
  OR proposed - ARRAY['enabled','unit_name','note','rules','configured_at']<>'{}'::jsonb
 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 FOR rule IN SELECT value FROM jsonb_array_elements(proposed->'rules') LOOP
  IF (rule->>'metric_code')::integer NOT IN(41201,41202,41204,41206)
   OR rule->>'channel_id' IS DISTINCT FROM rule#>>'{binding,channel_id}'
   OR NOT EXISTS(SELECT 1 FROM iot.gateways WHERE station_id=target AND gateway_id=(rule#>>'{binding,gateway_id}')::uuid)
  THEN RAISE EXCEPTION 'HUAI_REASON:CHANNEL_BINDING_INVALID'; END IF;
 END LOOP;
 SELECT jsonb_build_object('channels','{}'::jsonb,'events',coalesce(jsonb_agg(
  CASE WHEN value->>'status'='OPEN' THEN value||jsonb_build_object('status','CLOSED_CONFIG_CHANGE','resolved_at',now()) ELSE value END),'[]'::jsonb))
 INTO reset_state FROM jsonb_array_elements(coalesce(old_row.state->'events','[]'::jsonb));
 INSERT INTO iot.water_monitor_commissioning(station_id,version,config,state,state_version)
 VALUES(target,expected+1,proposed,reset_state,0)
 ON CONFLICT(station_id) DO UPDATE SET version=excluded.version,config=excluded.config,state=excluded.state,state_version=0,updated_at=now();
 result:=jsonb_build_object('station_id',target::text,'version',expected+1,'config',proposed);
 PERFORM admin_rpc.write_success_audit(actor,command_value,'water_monitor',target::text,old_row.config,proposed);
 PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',(command_value->>'idempotency_key_hash')::char(64),result);
 RETURN jsonb_build_object('value',result,'replayed',FALSE);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.water_monitor_state(target UUID,config_version BIGINT,expected BIGINT,proposed JSONB)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.disease_demo_assert(target,FALSE);
 IF jsonb_typeof(proposed) IS DISTINCT FROM 'object' OR jsonb_typeof(proposed->'channels') IS DISTINCT FROM 'object'
  OR jsonb_typeof(proposed->'events') IS DISTINCT FROM 'array' OR jsonb_array_length(proposed->'events')>100
  OR length(proposed::text)>262144 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 UPDATE iot.water_monitor_commissioning SET state=proposed,state_version=state_version+1,updated_at=now()
 WHERE station_id=target AND version=config_version AND state_version=expected;
 RETURN FOUND;
END $$;

ALTER FUNCTION admin_rpc.water_monitor_read(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.water_monitor_configure(UUID,BIGINT,JSONB,JSONB) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.water_monitor_state(UUID,BIGINT,BIGINT,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.water_monitor_read(UUID),admin_rpc.water_monitor_configure(UUID,BIGINT,JSONB,JSONB),admin_rpc.water_monitor_state(UUID,BIGINT,BIGINT,JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.water_monitor_read(UUID),admin_rpc.water_monitor_configure(UUID,BIGINT,JSONB,JSONB),admin_rpc.water_monitor_state(UUID,BIGINT,BIGINT,JSONB) TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('024_water_monitor_commissioning',encode(public.digest('024_water_monitor_commissioning:v1:2026-09-29','sha256'),'hex'),'APPLIED',now(),now(),'{"purpose":"COMMISSIONING","formal_alerts_untouched":true}')
ON CONFLICT(migration_key) DO UPDATE SET last_verified_at=excluded.last_verified_at WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
