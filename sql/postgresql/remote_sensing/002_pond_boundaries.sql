-- Append-only confirmed boundaries; no existing screen/telemetry/permission changes.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
CREATE TABLE iot.remote_pond_boundaries (
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 scope_key text NOT NULL CHECK(length(scope_key) BETWEEN 7 AND 96),
 version bigint NOT NULL CHECK(version>0),
 state jsonb NOT NULL CHECK(jsonb_typeof(state)='object'),
 PRIMARY KEY(station_id,scope_key)
);
ALTER TABLE iot.remote_pond_boundaries OWNER TO huahai_schema_owner;
ALTER TABLE iot.remote_pond_boundaries ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.remote_pond_boundaries FORCE ROW LEVEL SECURITY;
CREATE POLICY remote_pond_station_scope ON iot.remote_pond_boundaries
 FOR ALL TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_station(station_id))
 WITH CHECK(iam.capability_allows_station(station_id));
GRANT SELECT,INSERT,UPDATE ON iot.remote_pond_boundaries TO huahai_admin_data_rpc_owner;
REVOKE ALL ON iot.remote_pond_boundaries FROM PUBLIC,huahai_admin_login;

CREATE FUNCTION admin_rpc.pond_scope_assert(target uuid,scope_value text,writing boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor uuid; station iot.stations; bbox jsonb; platform boolean; cfg jsonb;
BEGIN
 actor:=admin_rpc.screen_assert('station',target,writing);
 SELECT * INTO station FROM iot.stations WHERE station_id=target;
 SELECT EXISTS(SELECT 1 FROM iam.user_roles u JOIN iam.roles r USING(role_id)
  WHERE u.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
  AND u.valid_from<=now() AND (u.valid_until IS NULL OR u.valid_until>now())) INTO platform;
 cfg:=station.remote_monitoring;
 IF cfg IS NULL AND scope_value='pinggang' AND target='8a8f96a4-ca51-409a-8ac2-418db39b3785'::uuid THEN
  IF NOT platform THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  bbox:='[111.85,21.68,111.95,21.78]'::jsonb;
 ELSIF cfg IS NULL AND scope_value='maoming' AND target='00000000-0000-0000-0000-000000000016'::uuid THEN
  IF NOT platform THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  bbox:='[111.01,21.4,111.11,21.5]'::jsonb;
 ELSIF cfg IS NOT NULL AND cfg->>'enabled'='true'
  AND scope_value='base-'||replace(target::text,'-','')||'-r'||(cfg->>'revision') THEN
  IF cfg->>'ownership_status' IS DISTINCT FROM 'CONFIRMED' AND NOT platform THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  bbox:=cfg->'bbox_wgs84';
 ELSE RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN jsonb_build_object('actor',actor,'bbox',bbox,'organization_id',station.organization_id);
END $$;

CREATE FUNCTION admin_rpc.pond_boundaries_get(target uuid,scope_value text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE result jsonb;
BEGIN
 PERFORM admin_rpc.pond_scope_assert(target,scope_value,false);
 SELECT state INTO result FROM iot.remote_pond_boundaries WHERE station_id=target AND scope_key=scope_value;
 RETURN result;
END $$;

CREATE FUNCTION admin_rpc.pond_boundaries_save(target uuid,scope_value text,expected bigint,payload jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE context jsonb; old_row iot.remote_pond_boundaries; previous jsonb; result jsonb;
DECLARE n integer; entry jsonb; ring jsonb; point jsonb; bbox jsonb; x double precision; y double precision;
DECLARE profile jsonb; identifier text; target_pond text;
BEGIN
 context:=admin_rpc.pond_scope_assert(target,scope_value,true); bbox:=context->'bbox';
 IF expected IS NULL OR expected<0 OR payload IS NULL OR jsonb_typeof(payload) IS DISTINCT FROM 'object'
 OR octet_length(payload::text)>2000000 OR jsonb_typeof(payload->'entries') IS DISTINCT FROM 'array'
 OR jsonb_typeof(payload->'idempotency') IS DISTINCT FROM 'object'
 OR jsonb_typeof(payload->'profiles') IS DISTINCT FROM 'object'
 THEN RAISE EXCEPTION 'HUAI_REASON:POND_BOUNDARY_INVALID'; END IF;
 -- 同一基地范围的首写也必须串行；空表上FOR UPDATE不能保护并发插入。
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text||':'||scope_value,0));
 SELECT * INTO old_row FROM iot.remote_pond_boundaries
 WHERE station_id=target AND scope_key=scope_value FOR UPDATE;
 IF coalesce(old_row.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 previous:=old_row.state; n:=coalesce(jsonb_array_length(previous->'entries'),0);
 IF jsonb_array_length(payload->'entries') NOT BETWEEN n AND least(n+1,2000) OR
  EXISTS(SELECT 1 FROM generate_series(0,n-1) i WHERE payload->'entries'->i IS DISTINCT FROM previous->'entries'->i)
 THEN RAISE EXCEPTION 'HUAI_REASON:POND_BOUNDARY_IMMUTABLE'; END IF;
 IF jsonb_array_length(payload->'entries')=n+1 THEN
 entry:=payload->'entries'->n;
 IF entry->>'source' NOT IN ('MANUAL','SATELLITE_CONFIRMED') OR entry->>'source' IS NULL
 OR entry->>'created_by' IS DISTINCT FROM context->>'actor'
 OR length(btrim(entry->>'label')) NOT BETWEEN 1 AND 80 OR entry->>'label' IS NULL
 OR (entry->>'pond_id')::uuid IS NULL OR entry->>'created_at' IS NULL
 OR (entry->>'created_at')::timestamptz>now()+interval '5 minutes'
 OR jsonb_typeof(entry->'boundary') IS DISTINCT FROM 'object'
 OR entry#>>'{boundary,type}' IS DISTINCT FROM 'Polygon'
 OR jsonb_typeof(entry#>'{boundary,coordinates}') IS DISTINCT FROM 'array'
 OR jsonb_array_length(entry#>'{boundary,coordinates}') NOT BETWEEN 1 AND 16
 OR EXISTS(SELECT 1 FROM jsonb_array_elements(coalesce(previous->'entries','[]'::jsonb)) p
  WHERE p->>'pond_id'=entry->>'pond_id')
 THEN RAISE EXCEPTION 'HUAI_REASON:POND_BOUNDARY_INVALID'; END IF;
 FOR ring IN SELECT * FROM jsonb_array_elements(entry#>'{boundary,coordinates}') LOOP
  IF jsonb_typeof(ring) IS DISTINCT FROM 'array' OR jsonb_array_length(ring) NOT BETWEEN 4 AND 1024
    OR ring->0 IS DISTINCT FROM ring->(jsonb_array_length(ring)-1)
  THEN RAISE EXCEPTION 'HUAI_REASON:POND_BOUNDARY_INVALID'; END IF;
  FOR point IN SELECT * FROM jsonb_array_elements(ring) LOOP
   IF jsonb_typeof(point) IS DISTINCT FROM 'array' OR jsonb_array_length(point)<>2
    OR jsonb_typeof(point->0) IS DISTINCT FROM 'number' OR jsonb_typeof(point->1) IS DISTINCT FROM 'number'
   THEN RAISE EXCEPTION 'HUAI_REASON:POND_BOUNDARY_INVALID'; END IF;
   x:=(point->>0)::double precision; y:=(point->>1)::double precision;
   IF NOT(x BETWEEN (bbox->>0)::double precision AND (bbox->>2)::double precision
      AND y BETWEEN (bbox->>1)::double precision AND (bbox->>3)::double precision)
   THEN RAISE EXCEPTION 'HUAI_REASON:POND_BOUNDARY_OUTSIDE_RANGE'; END IF;
  END LOOP;
 END LOOP;
 target_pond:=entry->>'pond_id';
 ELSE
 target_pond:=payload->>'profile_pond_id';
 IF target_pond IS NULL OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(payload->'entries') p
  WHERE p->>'pond_id'=target_pond) THEN RAISE EXCEPTION 'HUAI_REASON:POND_CONFIRMATION_REQUIRED'; END IF;
 END IF;
 FOR identifier,profile IN SELECT * FROM jsonb_each(payload->'profiles') LOOP
  IF NOT EXISTS(SELECT 1 FROM jsonb_array_elements(payload->'entries') p WHERE p->>'pond_id'=identifier)
   OR jsonb_typeof(profile) IS DISTINCT FROM 'object'
   OR profile->>'water_type' IS NULL OR profile->>'water_type' NOT IN ('UNCONFIRMED','FRESH','BRACKISH')
   OR profile->>'updated_at' IS NULL OR (profile->>'updated_at')::timestamptz>now()+interval '5 minutes'
   OR NOT profile ? 'point_id' OR (profile->>'point_id' IS NOT NULL AND NOT EXISTS(
     SELECT 1 FROM iot.measurement_points p WHERE p.station_id=target AND p.point_id=(profile->>'point_id')::uuid))
  THEN RAISE EXCEPTION 'HUAI_REASON:POND_PROFILE_INVALID'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM jsonb_each(coalesce(previous->'profiles','{}'::jsonb)) q
  WHERE q.key<>target_pond AND payload->'profiles'->q.key IS DISTINCT FROM q.value)
 THEN RAISE EXCEPTION 'HUAI_REASON:POND_PROFILE_INVALID'; END IF;
 result:=jsonb_set(payload,'{storage_version}',to_jsonb(expected+1));
 INSERT INTO iot.remote_pond_boundaries(station_id,scope_key,version,state)
 VALUES(target,scope_value,expected+1,result)
 ON CONFLICT(station_id,scope_key) DO UPDATE SET version=excluded.version,state=excluded.state;
 PERFORM admin_rpc.write_success_audit((context->>'actor')::uuid,
  jsonb_build_object('route_key','screen.configure','audit_event',jsonb_build_object(
   'trace_id',gen_random_uuid(),'organization_id',context->>'organization_id','station_id',target,
   'reason_code',CASE WHEN jsonb_array_length(payload->'entries')=n+1
      THEN 'POND_BOUNDARY_CONFIRMED' ELSE 'POND_PROFILE_UPDATED' END,'occurred_at',now())),
  'remote_pond_boundary',target_pond,previous,result);
 RETURN result;
END $$;

ALTER FUNCTION admin_rpc.pond_scope_assert(uuid,text,boolean) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.pond_boundaries_get(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.pond_boundaries_save(uuid,text,bigint,jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_scope_assert(uuid,text,boolean),
 admin_rpc.pond_boundaries_get(uuid,text),admin_rpc.pond_boundaries_save(uuid,text,bigint,jsonb)
 FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_boundaries_get(uuid,text),
 admin_rpc.pond_boundaries_save(uuid,text,bigint,jsonb) TO huahai_admin_login;
COMMIT;
