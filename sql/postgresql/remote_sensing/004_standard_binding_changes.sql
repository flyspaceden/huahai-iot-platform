-- A retired/rebound measurement is a configuration change, never evidence of recovery.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
CREATE FUNCTION iot.pond_standard_binding_set(readings jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT coalesce(jsonb_agg(binding ORDER BY binding),'[]'::jsonb) FROM (
  SELECT DISTINCT (r#>'{evidence,expected}')-'point_name' binding
  FROM jsonb_array_elements(readings) r) entries;
$$;
ALTER FUNCTION iot.pond_standard_binding_set(jsonb) OWNER TO huahai_schema_owner;
REVOKE ALL ON FUNCTION iot.pond_standard_binding_set(jsonb) FROM PUBLIC,huahai_admin_login;
CREATE OR REPLACE FUNCTION iot.pond_standard_record(payload jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
DECLARE binding_changed boolean;
DECLARE p jsonb; previous jsonb; profile jsonb; at_time timestamptz; signature jsonb; kind_value text; n integer:=0;
BEGIN
 IF jsonb_typeof(payload->'ponds') IS DISTINCT FROM 'array' OR jsonb_array_length(payload->'ponds')>100
 OR octet_length(payload::text)>8000000 THEN RAISE EXCEPTION 'Invalid standard batch'; END IF;
 at_time:=(payload->>'checked_at')::timestamptz;
 IF at_time>now()+interval '1 minute' OR at_time<now()-interval '5 minutes'
 THEN RAISE EXCEPTION 'Stale standard batch'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('remote-pond-standard-record',0));
 FOR p IN SELECT * FROM jsonb_array_elements(payload->'ponds') LOOP
  SELECT coalesce(b.state->'profiles'->(p->>'pond_id'),jsonb_build_object(
   'water_type','UNCONFIRMED','point_id',NULL,'updated_at',entry->>'created_at')) INTO profile
  FROM iot.remote_pond_boundaries b JOIN iot.stations s USING(station_id)
  JOIN iot.organizations o USING(organization_id)
  CROSS JOIN LATERAL jsonb_array_elements(b.state->'entries') entry
  WHERE b.station_id=(p->>'station_id')::uuid AND b.scope_key=p->>'scope_key'
   AND entry->>'pond_id'=p->>'pond_id' AND s.status='ACTIVE' AND o.status='ACTIVE'
   AND ((s.remote_monitoring IS NULL AND ((b.scope_key='pinggang' AND
    s.station_id='8a8f96a4-ca51-409a-8ac2-418db39b3785'::uuid) OR (b.scope_key='maoming' AND
    s.station_id='00000000-0000-0000-0000-000000000016'::uuid))) OR
    (s.remote_monitoring->>'enabled'='true' AND b.scope_key='base-'||replace(s.station_id::text,'-','')||
    '-r'||(s.remote_monitoring->>'revision'))) FOR SHARE OF b,s,o;
  IF profile IS NULL OR profile IS DISTINCT FROM p->'profile' THEN CONTINUE; END IF;
  IF EXISTS(SELECT 1 FROM jsonb_array_elements(p->'readings') r WHERE NOT EXISTS(
   SELECT 1 FROM iot.gateways g JOIN iot.sensor_configuration_state c USING(gateway_id)
   WHERE g.gateway_id=(r#>>'{evidence,expected,gateway_id}')::uuid AND g.station_id=(p->>'station_id')::uuid
    AND g.auth_status='ACTIVE' AND c.reported_revision::text=r#>>'{evidence,expected,config_revision}'
    AND c.reported_hash=r#>>'{evidence,expected,payload_hash}' FOR SHARE OF g,c)) THEN CONTINUE; END IF;
  SELECT snapshot INTO previous FROM iot.remote_pond_standard_checks
   WHERE station_id=(p->>'station_id')::uuid AND scope_key=p->>'scope_key' AND pond_id=(p->>'pond_id')::uuid;
  IF previous IS NOT NULL AND (previous->>'checked_at')::timestamptz>=at_time THEN CONTINUE; END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_array(r->>'channel_id',r->>'status') ORDER BY r->>'channel_id'),'[]'::jsonb)
   INTO signature FROM jsonb_array_elements(p->'readings') r;
  binding_changed:=previous IS NOT NULL AND iot.pond_standard_binding_set(previous->'readings')
   IS DISTINCT FROM iot.pond_standard_binding_set(p->'readings');
  kind_value:=CASE
   WHEN jsonb_path_exists(p,'$.readings[*] ? (@.status == "WARNING")') THEN 'WARNING'
   WHEN jsonb_path_exists(p,'$.readings[*] ? (@.status == "ATTENTION")') THEN 'ATTENTION'
   WHEN jsonb_array_length(p->'readings')=0 OR jsonb_path_exists(p,'$.readings[*] ? (@.status == "INSUFFICIENT")')
    THEN 'INSUFFICIENT' ELSE 'NO_INSTANT_LIMIT_WARNING' END;
  p:=p||jsonb_build_object('checked_at',at_time,'signature',signature,'status',kind_value);
  IF previous IS NULL OR previous->'signature' IS DISTINCT FROM signature OR previous->'profile' IS DISTINCT FROM profile OR binding_changed THEN
   INSERT INTO iot.remote_pond_standard_events(station_id,scope_key,pond_id,checked_at,kind,snapshot)
   VALUES((p->>'station_id')::uuid,p->>'scope_key',(p->>'pond_id')::uuid,at_time,
    CASE WHEN previous IS NOT NULL AND (previous->'profile' IS DISTINCT FROM profile OR binding_changed) THEN 'PROFILE_CHANGED'
     WHEN kind_value='NO_INSTANT_LIMIT_WARNING' AND previous->>'status' IN ('WARNING','ATTENTION') THEN 'RECOVERED'
     ELSE kind_value END,p);
  END IF;
  INSERT INTO iot.remote_pond_standard_checks VALUES((p->>'station_id')::uuid,p->>'scope_key',
   (p->>'pond_id')::uuid,at_time,p) ON CONFLICT(station_id,scope_key,pond_id)
   DO UPDATE SET checked_at=excluded.checked_at,snapshot=excluded.snapshot;
  n:=n+1;
 END LOOP;
 RETURN n;
END $$;

COMMIT;
