\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
-- Independent, persisted exhibition domain. Never inserted into device alerts.
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='020_admin_advice_ingest_visibility' AND status='APPLIED' AND contract_checksum=encode(public.digest('020_admin_advice_ingest_visibility:v1:2026-09-05','sha256'),'hex')) THEN
    RAISE EXCEPTION 'Aquaculture requires exact APPLIED 020 prerequisite';
  END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='021_aquaculture_alerts' AND contract_checksum<>encode(public.digest('021_aquaculture_alerts:v1:2026-09-07','sha256'),'hex')) THEN
    RAISE EXCEPTION '021_aquaculture_alerts checksum mismatch';
  END IF;
  IF to_regprocedure('iam.require_capability(text)') IS NULL OR to_regprocedure('admin_rpc.begin_idempotent_write(uuid,text,character,character)') IS NULL THEN
    RAISE EXCEPTION 'Aquaculture requires admin RPC foundation';
  END IF;
  IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_aquaculture_public_owner') THEN
    CREATE ROLE huahai_aquaculture_public_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS iot.aquaculture_units (
  unit_id UUID PRIMARY KEY,
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  species_id TEXT NOT NULL,
  source_type TEXT NOT NULL DEFAULT 'TEST_GENERATOR' CHECK(source_type='TEST_GENERATOR'),
  data_truth TEXT NOT NULL DEFAULT 'TEST_ONLY' CHECK(data_truth='TEST_ONLY'),
  version BIGINT NOT NULL DEFAULT 1 CHECK(version>0),
  snapshot JSONB NOT NULL CHECK(jsonb_typeof(snapshot)='object'),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(station_id,species_id), UNIQUE(unit_id,station_id)
);
CREATE TABLE IF NOT EXISTS iot.aquaculture_rule_versions (
  unit_id UUID NOT NULL, station_id UUID NOT NULL,
  rule_version BIGINT NOT NULL CHECK(rule_version>0), rule JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(unit_id,rule_version),
  FOREIGN KEY(unit_id,station_id) REFERENCES iot.aquaculture_units(unit_id,station_id)
);
CREATE TABLE IF NOT EXISTS iot.aquaculture_runs (
  run_id UUID PRIMARY KEY, unit_id UUID NOT NULL, station_id UUID NOT NULL,
  snapshot JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY(unit_id,station_id) REFERENCES iot.aquaculture_units(unit_id,station_id)
);
DO $$ DECLARE name TEXT; BEGIN
  FOREACH name IN ARRAY ARRAY['aquaculture_units','aquaculture_rule_versions','aquaculture_runs'] LOOP
    EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY',name);
    EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY',name);
    EXECUTE format('DROP POLICY IF EXISTS aquaculture_admin_scope ON iot.%I',name);
    EXECUTE format('CREATE POLICY aquaculture_admin_scope ON iot.%I TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id)) WITH CHECK(iam.capability_allows_station(station_id))',name);
    EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC,huahai_admin_login,huahai_runtime',name);
    EXECUTE format('GRANT SELECT,INSERT,UPDATE ON iot.%I TO huahai_admin_data_rpc_owner',name);
  END LOOP;
END $$;
GRANT USAGE ON SCHEMA iot TO huahai_aquaculture_public_owner;
GRANT SELECT ON iot.aquaculture_units TO huahai_aquaculture_public_owner;
DROP POLICY IF EXISTS aquaculture_public_projection ON iot.aquaculture_units;
CREATE POLICY aquaculture_public_projection ON iot.aquaculture_units TO huahai_aquaculture_public_owner
  USING(source_type='TEST_GENERATOR' AND data_truth='TEST_ONLY');

CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_unit(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
  PERFORM iam.require_capability('alert.read');
  RETURN (SELECT snapshot FROM iot.aquaculture_units WHERE unit_id=identifier);
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_snapshot(identifier UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
  PERFORM iam.require_capability('alert.read');
  IF NOT iam.capability_allows_station(identifier) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  RETURN jsonb_build_object('station_id',identifier,'source_type','TEST_GENERATOR','data_truth','TEST_ONLY',
    'updated_at',(SELECT max(updated_at) FROM iot.aquaculture_units WHERE station_id=identifier),
    'units',coalesce((SELECT jsonb_agg(snapshot-'fixture_values'-'station_code' ORDER BY species_id) FROM iot.aquaculture_units WHERE station_id=identifier),'[]'::jsonb),
    'scenarios','[{"id":"normal","label":"正常"},{"id":"candidate","label":"首次超限"},{"id":"active","label":"持续预警"},{"id":"critical","label":"严重升级"},{"id":"recovering","label":"恢复观察"},{"id":"recovered","label":"稳定恢复"},{"id":"stale","label":"采样中断"}]'::jsonb);
END $$;


CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_require_manager()
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor UUID; BEGIN
  actor:=iam.require_capability('station.update');
  IF NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id=ur.role_id WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()) AND r.status='ACTIVE' AND r.role_code IN('PLATFORM_SUPER_ADMIN','ORG_ADMIN')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;
  RETURN actor;
END $$;
ALTER FUNCTION admin_rpc.aquaculture_require_manager() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_require_manager() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_require_manager() TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_cached(identifier UUID,operation TEXT,command_value JSONB)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; existing iam.idempotency_requests%ROWTYPE; BEGIN
  IF operation NOT IN('rule','scenario','ack') THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  actor:=CASE WHEN operation='ack' THEN iam.require_capability('alert.ack') ELSE admin_rpc.aquaculture_require_manager() END;
  IF actor IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iot.aquaculture_units WHERE unit_id=identifier) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT * INTO existing FROM iam.idempotency_requests WHERE actor_id=actor AND route_key=command_value->>'route_key' AND idempotency_key_hash=(command_value->>'idempotency_key_hash')::char(64);
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF existing.request_hash IS DISTINCT FROM (command_value->>'request_hash')::char(64) THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
  IF existing.status='SUCCEEDED' THEN
    IF existing.response_ref::jsonb->>'id' IS DISTINCT FROM identifier::text THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
    RETURN existing.response_ref::jsonb;
  END IF;
  RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_REQUEST_IN_PROGRESS';
END $$;
ALTER FUNCTION admin_rpc.aquaculture_cached(UUID,TEXT,JSONB) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_cached(UUID,TEXT,JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_cached(UUID,TEXT,JSONB) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_write(identifier UUID,operation TEXT,expected_version BIGINT,payload JSONB,proposed JSONB,command_value JSONB)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; current_row iot.aquaculture_units%ROWTYPE; cached JSONB; result JSONB; snapshot_value JSONB;
BEGIN
  IF operation NOT IN ('rule','scenario','ack') THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  actor:=CASE WHEN operation='ack' THEN iam.require_capability('alert.ack') ELSE admin_rpc.aquaculture_require_manager() END;
  IF actor IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  IF length(coalesce(command_value->>'idempotency_key_hash',''))<>64 OR length(coalesce(command_value->>'request_hash',''))<>64 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  SELECT * INTO current_row FROM iot.aquaculture_units WHERE unit_id=identifier FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN
    IF cached->>'id' IS DISTINCT FROM identifier::text THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
    RETURN jsonb_build_object('value',cached,'replayed',true);
  END IF;
  IF current_row.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF operation='ack' THEN
    IF current_row.snapshot#>>'{evaluation,event_id}' IS DISTINCT FROM payload->>'event_id'
       OR current_row.snapshot#>>'{evaluation,risk_status}' NOT IN ('active','critical','recovering')
       OR current_row.snapshot#>>'{evaluation,event_id}' IS NULL
       OR length(coalesce(payload->>'note',''))>2000 THEN RAISE EXCEPTION 'HUAI_REASON:ALERT_STATE_TRANSITION_INVALID'; END IF;
    IF current_row.snapshot->'ack'<>'null'::jsonb THEN RAISE EXCEPTION 'HUAI_REASON:ALERT_STATE_TRANSITION_INVALID'; END IF;
    snapshot_value:=jsonb_set(current_row.snapshot,'{ack}',jsonb_build_object('at',clock_timestamp(),'note',coalesce(payload->>'note','')));
  ELSE
    IF proposed IS NULL OR proposed->>'id' IS DISTINCT FROM identifier::text
       OR proposed->>'station_id' IS DISTINCT FROM current_row.station_id::text
       OR proposed->>'source_type' IS DISTINCT FROM 'TEST_GENERATOR'
       OR proposed->>'data_truth' IS DISTINCT FROM 'TEST_ONLY'
       OR proposed->'fixture_values' IS DISTINCT FROM current_row.snapshot->'fixture_values'
       OR proposed->>'run_id' IS NULL OR proposed->>'run_id'=current_row.snapshot->>'run_id'
       OR proposed->>'scenario_id' IS NULL OR proposed->>'scenario_id' NOT IN ('normal','candidate','active','critical','recovering','recovered','stale')
       OR proposed->'ack' IS DISTINCT FROM 'null'::jsonb
       OR jsonb_typeof(proposed->'evaluation') IS DISTINCT FROM 'object'
       OR jsonb_typeof(proposed->'readings') IS DISTINCT FROM 'array'
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
    IF operation='scenario' AND (proposed->'rule' IS DISTINCT FROM current_row.snapshot->'rule'
        OR proposed->'rule_version' IS DISTINCT FROM current_row.snapshot->'rule_version'
        OR proposed->>'scenario_id' IS DISTINCT FROM payload->>'scenario_id') THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
    IF operation='rule' AND ((proposed->>'rule_version')::bigint<>(current_row.snapshot->>'rule_version')::bigint+1
      OR proposed->>'scenario_id' IS DISTINCT FROM current_row.snapshot->>'scenario_id') THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
    IF (proposed->'rule') - ARRAY['min','max','critical_min','critical_max','ideal_min','ideal_max','duration_seconds','recovery_seconds','margin','basis_note'] IS DISTINCT FROM
       (current_row.snapshot->'rule') - ARRAY['min','max','critical_min','critical_max','ideal_min','ideal_max','duration_seconds','recovery_seconds','margin','basis_note'] THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
    snapshot_value:=current_row.snapshot || jsonb_build_object('rule',proposed->'rule','rule_version',proposed->'rule_version',
      'run_id',proposed->'run_id','scenario_id',proposed->'scenario_id','readings',proposed->'readings',
      'evaluation',proposed->'evaluation','metrics',proposed->'metrics','ack',NULL);
  END IF;
  snapshot_value:=jsonb_set(snapshot_value,'{version}',to_jsonb(current_row.version+1));
  UPDATE iot.aquaculture_units SET snapshot=snapshot_value,version=version+1,updated_at=clock_timestamp() WHERE unit_id=identifier;
  IF operation='rule' THEN
    INSERT INTO iot.aquaculture_rule_versions(unit_id,station_id,rule_version,rule)
    VALUES(identifier,current_row.station_id,(snapshot_value->>'rule_version')::bigint,snapshot_value->'rule');
  END IF;
  IF operation='ack' THEN
    UPDATE iot.aquaculture_runs SET snapshot=snapshot_value WHERE run_id=(snapshot_value->>'run_id')::uuid AND unit_id=identifier;
    IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  ELSE
    INSERT INTO iot.aquaculture_runs(run_id,unit_id,station_id,snapshot)
      VALUES((snapshot_value->>'run_id')::uuid,identifier,current_row.station_id,snapshot_value);
  END IF;
  PERFORM admin_rpc.write_success_audit(actor,command_value,'aquaculture',identifier::text,current_row.snapshot,snapshot_value);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),snapshot_value);
  RETURN jsonb_build_object('value',snapshot_value,'replayed',false);
END $$;

CREATE OR REPLACE FUNCTION iot.aquaculture_public_snapshot(station_code TEXT)
RETURNS JSONB LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
  SELECT jsonb_build_object('station_id',min(station_id::text),'station_code',station_code,
    'source_type','TEST_GENERATOR','data_truth','TEST_ONLY','updated_at',max(updated_at),
    'units',coalesce(jsonb_agg(
      CASE WHEN snapshot->'ack' IS NOT NULL AND snapshot->'ack'<>'null'::jsonb
        THEN jsonb_set(snapshot-'fixture_values'-'station_code','{ack}',jsonb_build_object('at',snapshot#>'{ack,at}'))
        ELSE snapshot-'fixture_values'-'station_code' END ORDER BY species_id),'[]'::jsonb),
    'scenarios','[{"id":"normal","label":"正常"},{"id":"candidate","label":"首次超限"},{"id":"active","label":"持续预警"},{"id":"critical","label":"严重升级"},{"id":"recovering","label":"恢复观察"},{"id":"recovered","label":"稳定恢复"},{"id":"stale","label":"采样中断"}]'::jsonb)
  FROM iot.aquaculture_units WHERE snapshot->>'station_code'=station_code
$$;
ALTER FUNCTION admin_rpc.aquaculture_unit(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.aquaculture_snapshot(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.aquaculture_write(UUID,TEXT,BIGINT,JSONB,JSONB,JSONB) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION iot.aquaculture_public_snapshot(TEXT) OWNER TO huahai_aquaculture_public_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_unit(UUID),admin_rpc.aquaculture_snapshot(UUID),admin_rpc.aquaculture_write(UUID,TEXT,BIGINT,JSONB,JSONB,JSONB),iot.aquaculture_public_snapshot(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_unit(UUID),admin_rpc.aquaculture_snapshot(UUID),admin_rpc.aquaculture_write(UUID,TEXT,BIGINT,JSONB,JSONB,JSONB) TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION iot.aquaculture_public_snapshot(TEXT) TO huahai_runtime;

CREATE OR REPLACE FUNCTION admin_rpc.aquaculture_contract_status()
RETURNS JSONB LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
 SELECT jsonb_build_object(
   'state',(SELECT status FROM iam.schema_migrations WHERE migration_key='021_aquaculture_alerts'),
   'applied',EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='021_aquaculture_alerts' AND status='APPLIED' AND contract_checksum=encode(public.digest('021_aquaculture_alerts:v1:2026-09-07','sha256'),'hex')),
   'force_rls',(SELECT count(*)=3 AND bool_and(relrowsecurity AND relforcerowsecurity) FROM pg_class WHERE oid IN('iot.aquaculture_units'::regclass,'iot.aquaculture_rule_versions'::regclass,'iot.aquaculture_runs'::regclass)),
   'login_no_table_access',NOT EXISTS(SELECT 1 FROM (VALUES('iot.aquaculture_units'),('iot.aquaculture_rule_versions'),('iot.aquaculture_runs')) AS tables(name) WHERE has_table_privilege('huahai_admin_login',name,'SELECT,INSERT,UPDATE,DELETE')),
   'runtime_no_write',NOT EXISTS(SELECT 1 FROM (VALUES('iot.aquaculture_units'),('iot.aquaculture_rule_versions'),('iot.aquaculture_runs')) AS tables(name) WHERE has_table_privilege('huahai_runtime',name,'INSERT,UPDATE,DELETE')))
$$;
ALTER FUNCTION admin_rpc.aquaculture_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.aquaculture_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.aquaculture_contract_status() TO huahai_admin_login;

-- Idempotent seeds never replace user configuration.
INSERT INTO iot.aquaculture_units(unit_id,station_id,species_id,snapshot)
SELECT (v->>'id')::uuid,s.station_id,v->>'species_id',v||jsonb_build_object('station_id',s.station_id)
FROM iot.stations s CROSS JOIN (SELECT '{"id": "aab91f14-513f-498d-9981-4266b55d1b00", "station_code": "aquaculture_station_01", "species_id": "eel", "species_name": "黄鳝", "unit_name": "黄鳝 A01 池", "growth_stage": "成鱼养殖", "version": 1, "rule_version": 1, "source_type": "TEST_GENERATOR", "data_truth": "TEST_ONLY", "rule": {"metric_key": "ph", "metric_name": "pH", "unit": "", "min": 6.5, "max": 8, "critical_min": null, "critical_max": 8.4, "ideal_min": 7, "ideal_max": 7.5, "duration_seconds": 300, "recovery_seconds": 600, "margin": 0.1, "basis_note": "用户 pH 参数草稿；严重线为演示值，生产使用前须审核"}, "metrics": [{"key": "temp", "name": "水温", "unit": "℃", "value": 28, "min": 26, "max": 30}, {"key": "ph", "name": "pH", "unit": "", "value": 8.3, "min": 6.5, "max": 8}, {"key": "do", "name": "溶解氧", "unit": "mg/L", "value": 5.6, "min": 5, "max": null}, {"key": "tan", "name": "氨氮", "unit": "mg/L", "value": 0.32, "min": null, "max": 1}, {"key": "nitrite", "name": "亚硝酸盐", "unit": "mg/L", "value": 0.08, "min": null, "max": 0.5}], "fixture_values": [7.3, 7.4, 8.1, 8.2, 8.3, 8.4, 7.7, 7.6, 7.4], "run_id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0", "scenario_id": "active", "readings": [{"id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0:0", "offset_seconds": 0, "value": 7.3, "unit": "", "quality": "GOOD"}, {"id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0:1", "offset_seconds": 300, "value": 7.4, "unit": "", "quality": "GOOD"}, {"id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0:2", "offset_seconds": 600, "value": 8.1, "unit": "", "quality": "GOOD"}, {"id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0:3", "offset_seconds": 900, "value": 8.2, "unit": "", "quality": "GOOD"}, {"id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0:4", "offset_seconds": 1200, "value": 8.3, "unit": "", "quality": "GOOD"}], "evaluation": {"status": "active", "risk_status": "active", "event_id": "ef8d8514-6ff5-4c4c-be52-f49ae30935d0:high:600", "opened_at_seconds": 600, "triggered_at_seconds": 900, "recovered_at_seconds": null, "last_value": 8.3, "elapsed_seconds": 600, "transitions": [{"type": "candidate", "at_seconds": 600}, {"type": "triggered", "at_seconds": 900}]}, "ack": null}'::jsonb AS v) seed
WHERE s.station_code=v->>'station_code' ON CONFLICT(station_id,species_id) DO NOTHING;
INSERT INTO iot.aquaculture_units(unit_id,station_id,species_id,snapshot)
SELECT (v->>'id')::uuid,s.station_id,v->>'species_id',v||jsonb_build_object('station_id',s.station_id)
FROM iot.stations s CROSS JOIN (SELECT '{"id": "4750b2f6-b1d5-48c1-967a-979b11010b90", "station_code": "yangjiang_station_01", "species_id": "pompano", "species_name": "黄特鲳", "unit_name": "黄特鲳 B02 网箱", "growth_stage": "海水养殖", "version": 1, "rule_version": 1, "source_type": "TEST_GENERATOR", "data_truth": "TEST_ONLY", "rule": {"metric_key": "do", "metric_name": "溶解氧", "unit": "mg/L", "min": 5, "max": null, "critical_min": 3.5, "critical_max": null, "ideal_min": null, "ideal_max": null, "duration_seconds": 300, "recovery_seconds": 600, "margin": 0.1, "basis_note": "按卵形鲳鲹展演；学名与生产阈值待确认"}, "metrics": [{"key": "temp", "name": "水温", "unit": "℃", "value": 27, "min": 24, "max": 30}, {"key": "ph", "name": "pH", "unit": "", "value": 8, "min": 7.5, "max": 8.5}, {"key": "do", "name": "溶解氧", "unit": "mg/L", "value": 3.4, "min": 5, "max": null}, {"key": "salinity", "name": "盐度", "unit": "‰", "value": 25, "min": 20, "max": 30}, {"key": "tan", "name": "氨氮", "unit": "mg/L", "value": 0.16, "min": null, "max": 0.5}], "fixture_values": [6.2, 6, 4.9, 4.7, 4.4, 3.4, 5.3, 5.5, 5.8], "run_id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5", "scenario_id": "critical", "readings": [{"id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:0", "offset_seconds": 0, "value": 6.2, "unit": "mg/L", "quality": "GOOD"}, {"id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:1", "offset_seconds": 300, "value": 6, "unit": "mg/L", "quality": "GOOD"}, {"id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:2", "offset_seconds": 600, "value": 4.9, "unit": "mg/L", "quality": "GOOD"}, {"id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:3", "offset_seconds": 900, "value": 4.7, "unit": "mg/L", "quality": "GOOD"}, {"id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:4", "offset_seconds": 1200, "value": 4.4, "unit": "mg/L", "quality": "GOOD"}, {"id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:5", "offset_seconds": 1500, "value": 3.4, "unit": "mg/L", "quality": "GOOD"}], "evaluation": {"status": "critical", "risk_status": "critical", "event_id": "e068d3ac-d44a-41e7-bf11-f2765bbd70d5:low:600", "opened_at_seconds": 600, "triggered_at_seconds": 900, "recovered_at_seconds": null, "last_value": 3.4, "elapsed_seconds": 900, "transitions": [{"type": "candidate", "at_seconds": 600}, {"type": "triggered", "at_seconds": 900}, {"type": "escalated", "at_seconds": 1500}]}, "ack": null}'::jsonb AS v) seed
WHERE s.station_code=v->>'station_code' ON CONFLICT(station_id,species_id) DO NOTHING;
INSERT INTO iot.aquaculture_units(unit_id,station_id,species_id,snapshot)
SELECT (v->>'id')::uuid,s.station_id,v->>'species_id',v||jsonb_build_object('station_id',s.station_id)
FROM iot.stations s CROSS JOIN (SELECT '{"id": "677fa9f9-5969-48f8-96f0-96dcb24e3726", "station_code": "aquaculture_station_01", "species_id": "mandarin", "species_name": "鳜鱼", "unit_name": "鳜鱼 C03 池", "growth_stage": "池塘养殖", "version": 1, "rule_version": 1, "source_type": "TEST_GENERATOR", "data_truth": "TEST_ONLY", "rule": {"metric_key": "do", "metric_name": "溶解氧", "unit": "mg/L", "min": 6, "max": null, "critical_min": 4.5, "critical_max": null, "ideal_min": null, "ideal_max": null, "duration_seconds": 300, "recovery_seconds": 600, "margin": 0.1, "basis_note": "DB3406/T 020—2023 池塘溶氧候选范围；严重线仅供展演"}, "metrics": [{"key": "temp", "name": "水温", "unit": "℃", "value": 27, "min": 24, "max": 30}, {"key": "ph", "name": "pH", "unit": "", "value": 7.4, "min": 6.5, "max": 8.5}, {"key": "do", "name": "溶解氧", "unit": "mg/L", "value": 5.1, "min": 6, "max": null}, {"key": "tan", "name": "氨氮", "unit": "mg/L", "value": 0.12, "min": null, "max": 0.5}, {"key": "nitrite", "name": "亚硝酸盐", "unit": "mg/L", "value": 0.04, "min": null, "max": 0.1}], "fixture_values": [7.1, 6.8, 5.8, 5.5, 5.1, 4.2, 6.3, 6.5, 6.8], "run_id": "ac31a54c-3f83-485e-b4dd-d1aad041475b", "scenario_id": "active", "readings": [{"id": "ac31a54c-3f83-485e-b4dd-d1aad041475b:0", "offset_seconds": 0, "value": 7.1, "unit": "mg/L", "quality": "GOOD"}, {"id": "ac31a54c-3f83-485e-b4dd-d1aad041475b:1", "offset_seconds": 300, "value": 6.8, "unit": "mg/L", "quality": "GOOD"}, {"id": "ac31a54c-3f83-485e-b4dd-d1aad041475b:2", "offset_seconds": 600, "value": 5.8, "unit": "mg/L", "quality": "GOOD"}, {"id": "ac31a54c-3f83-485e-b4dd-d1aad041475b:3", "offset_seconds": 900, "value": 5.5, "unit": "mg/L", "quality": "GOOD"}, {"id": "ac31a54c-3f83-485e-b4dd-d1aad041475b:4", "offset_seconds": 1200, "value": 5.1, "unit": "mg/L", "quality": "GOOD"}], "evaluation": {"status": "active", "risk_status": "active", "event_id": "ac31a54c-3f83-485e-b4dd-d1aad041475b:low:600", "opened_at_seconds": 600, "triggered_at_seconds": 900, "recovered_at_seconds": null, "last_value": 5.1, "elapsed_seconds": 600, "transitions": [{"type": "candidate", "at_seconds": 600}, {"type": "triggered", "at_seconds": 900}]}, "ack": null}'::jsonb AS v) seed
WHERE s.station_code=v->>'station_code' ON CONFLICT(station_id,species_id) DO NOTHING;
INSERT INTO iot.aquaculture_units(unit_id,station_id,species_id,snapshot)
SELECT (v->>'id')::uuid,s.station_id,v->>'species_id',v||jsonb_build_object('station_id',s.station_id)
FROM iot.stations s CROSS JOIN (SELECT '{"id": "9952f6a6-b9d8-43c8-9075-be9e8dc5b366", "station_code": "guilin_station_01", "species_id": "mahseer", "species_name": "忘不了鱼", "unit_name": "忘不了鱼 D01 池", "growth_stage": "养殖展示", "version": 1, "rule_version": 1, "source_type": "TEST_GENERATOR", "data_truth": "TEST_ONLY", "rule": {"metric_key": "temp", "metric_name": "水温", "unit": "℃", "min": 24, "max": 30, "critical_min": null, "critical_max": 32, "ideal_min": null, "ideal_max": null, "duration_seconds": 300, "recovery_seconds": 600, "margin": 0.1, "basis_note": "物种待确认；温度为展演参数，不是国家标准或养殖指导"}, "metrics": [{"key": "temp", "name": "水温", "unit": "℃", "value": 28, "min": 24, "max": 30}, {"key": "ph", "name": "pH", "unit": "", "value": 7.2, "min": 6.5, "max": 8}, {"key": "do", "name": "溶解氧", "unit": "mg/L", "value": 6.5, "min": 5, "max": null}, {"key": "tan", "name": "氨氮", "unit": "mg/L", "value": 0.15, "min": null, "max": 0.5}, {"key": "nitrite", "name": "亚硝酸盐", "unit": "mg/L", "value": 0.03, "min": null, "max": 0.1}], "fixture_values": [27, 28, 30.4, 30.8, 31.2, 32.2, 29.5, 29.2, 28.7], "run_id": "2b8cddfa-ba59-4bfb-a413-81f6af8d0da6", "scenario_id": "normal", "readings": [{"id": "2b8cddfa-ba59-4bfb-a413-81f6af8d0da6:0", "offset_seconds": 0, "value": 27, "unit": "℃", "quality": "GOOD"}, {"id": "2b8cddfa-ba59-4bfb-a413-81f6af8d0da6:1", "offset_seconds": 300, "value": 28, "unit": "℃", "quality": "GOOD"}], "evaluation": {"status": "normal", "risk_status": "normal", "event_id": null, "opened_at_seconds": null, "triggered_at_seconds": null, "recovered_at_seconds": null, "last_value": 28, "elapsed_seconds": 0, "transitions": []}, "ack": null}'::jsonb AS v) seed
WHERE s.station_code=v->>'station_code' ON CONFLICT(station_id,species_id) DO NOTHING;
INSERT INTO iot.aquaculture_rule_versions(unit_id,station_id,rule_version,rule)
SELECT unit_id,station_id,(snapshot->>'rule_version')::bigint,snapshot->'rule' FROM iot.aquaculture_units
ON CONFLICT DO NOTHING;
INSERT INTO iot.aquaculture_runs(run_id,unit_id,station_id,snapshot)
SELECT (snapshot->>'run_id')::uuid,unit_id,station_id,snapshot FROM iot.aquaculture_units
ON CONFLICT DO NOTHING;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('021_aquaculture_alerts',encode(public.digest('021_aquaculture_alerts:v1:2026-09-07','sha256'),'hex'),
'APPLIED',now(),now(),'{"source_type":"TEST_GENERATOR","data_truth":"TEST_ONLY","public_readonly":true}'::jsonb)
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at
WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
