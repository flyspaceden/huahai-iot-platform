-- Independent five-minute checks/events; no writes to original alerts or statistics.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
CREATE TABLE iot.remote_pond_standard_checks (
 station_id uuid NOT NULL REFERENCES iot.stations(station_id), scope_key text NOT NULL, pond_id uuid NOT NULL,
 checked_at timestamptz NOT NULL, snapshot jsonb NOT NULL, PRIMARY KEY(station_id,scope_key,pond_id)
);
CREATE TABLE iot.remote_pond_standard_events (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 scope_key text NOT NULL, pond_id uuid NOT NULL, checked_at timestamptz NOT NULL, kind text NOT NULL,
 snapshot jsonb NOT NULL
);
CREATE INDEX remote_pond_standard_event_lookup
 ON iot.remote_pond_standard_events(station_id,scope_key,pond_id,checked_at DESC,event_id);
ALTER TABLE iot.remote_pond_standard_checks OWNER TO huahai_schema_owner;
ALTER TABLE iot.remote_pond_standard_events OWNER TO huahai_schema_owner;
ALTER TABLE iot.remote_pond_standard_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.remote_pond_standard_checks FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.remote_pond_standard_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.remote_pond_standard_events FORCE ROW LEVEL SECURITY;
CREATE POLICY pond_standard_check_scope ON iot.remote_pond_standard_checks FOR SELECT
 TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id));
CREATE POLICY pond_standard_event_scope ON iot.remote_pond_standard_events FOR SELECT
 TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id));
GRANT SELECT ON iot.remote_pond_standard_checks,iot.remote_pond_standard_events TO huahai_admin_data_rpc_owner;
REVOKE ALL ON iot.remote_pond_standard_checks,iot.remote_pond_standard_events FROM PUBLIC,huahai_admin_login;

-- Fixed root-only reader: raw immutable event plus the currently applied configuration, never display defaults.
CREATE FUNCTION iot.pond_standard_inputs() RETURNS jsonb LANGUAGE sql SET search_path=pg_catalog,iot AS $$
 WITH profiles AS (
 SELECT b.station_id,b.scope_key,(entry->>'pond_id')::uuid pond_id,
 coalesce(b.state->'profiles'->(entry->>'pond_id'),jsonb_build_object(
  'water_type','UNCONFIRMED','point_id',NULL,'updated_at',entry->>'created_at')) profile,
 c.checked_at last_checked,c.snapshot->'profile' last_profile
 FROM iot.remote_pond_boundaries b JOIN iot.stations s USING(station_id)
 JOIN iot.organizations o USING(organization_id)
 CROSS JOIN LATERAL jsonb_array_elements(b.state->'entries') entry
 LEFT JOIN iot.remote_pond_standard_checks c ON c.station_id=b.station_id AND c.scope_key=b.scope_key
  AND c.pond_id=(entry->>'pond_id')::uuid
 WHERE s.status='ACTIVE' AND o.status='ACTIVE' AND ((s.remote_monitoring IS NULL AND
  ((b.scope_key='pinggang' AND b.station_id='8a8f96a4-ca51-409a-8ac2-418db39b3785'::uuid)
   OR (b.scope_key='maoming' AND b.station_id='00000000-0000-0000-0000-000000000016'::uuid)))
  OR (s.remote_monitoring->>'enabled'='true' AND b.scope_key=
   'base-'||replace(s.station_id::text,'-','')||'-r'||(s.remote_monitoring->>'revision')))
 ), due_profiles AS (
 SELECT * FROM profiles WHERE last_checked IS NULL OR last_checked<now()-interval '4 minutes'
  OR last_profile IS DISTINCT FROM profile
 ORDER BY last_checked NULLS FIRST,station_id,scope_key,pond_id LIMIT 100
 ), prepared AS (
 SELECT p.*,coalesce((SELECT jsonb_agg(jsonb_build_object('expected',jsonb_build_object(
  'station_id',p.station_id,'gateway_id',g.gateway_id,'node_id',g.node_id,
  'channel_id',ch->>'channel_id','asset_id',d->>'asset_id','point_id',d->>'point_id',
  'point_name',mp.name,'metric_code',(out->>'metric_code')::integer,'unit',out->>'unit',
  'config_revision',v.revision,'binding_revision',(ch->>'binding_revision')::bigint,
  'payload_hash',v.payload_hash), 'original',e.frozen||jsonb_build_object('event_id',e.event_id)))
 FROM iot.gateways g JOIN iot.sensor_configuration_state cs USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 CROSS JOIN LATERAL jsonb_array_elements(d->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(d->'template'->'outputs') out
 JOIN iot.measurement_points mp ON mp.point_id::text=d->>'point_id' AND mp.station_id=p.station_id
 LEFT JOIN iot.channel_public_latest latest ON latest.gateway_id=g.gateway_id
  AND latest.station_id=p.station_id AND latest.channel_id=ch->>'channel_id'
  AND latest.config_revision=v.revision
 LEFT JOIN iot.channel_ingest e ON e.event_id=latest.event_id AND e.state='STORED'
  AND e.station_id=p.station_id AND e.gateway_id=g.gateway_id AND e.stored_at IS NOT NULL
 WHERE g.station_id=p.station_id AND g.auth_status='ACTIVE' AND v.station_id=p.station_id
  AND v.node_id=g.node_id AND cs.reported_hash=v.payload_hash
  AND d->>'enabled'='true' AND ch->>'enabled'='true' AND out->>'channel_key'=ch->>'channel_key'
  AND d->>'point_id'=p.profile->>'point_id' AND out->>'metric_code' IN ('41202','41206')),'[]'::jsonb) readings
 FROM due_profiles p)
 SELECT jsonb_build_object('checked_at',now(),'ponds',coalesce(jsonb_agg(jsonb_build_object(
 'station_id',station_id,'scope_key',scope_key,'pond_id',pond_id,'profile',profile,'readings',readings)),
 '[]'::jsonb)) FROM prepared;
$$;

CREATE FUNCTION iot.pond_standard_record(payload jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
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
  kind_value:=CASE
   WHEN jsonb_path_exists(p,'$.readings[*] ? (@.status == "WARNING")') THEN 'WARNING'
   WHEN jsonb_path_exists(p,'$.readings[*] ? (@.status == "ATTENTION")') THEN 'ATTENTION'
   WHEN jsonb_array_length(p->'readings')=0 OR jsonb_path_exists(p,'$.readings[*] ? (@.status == "INSUFFICIENT")')
    THEN 'INSUFFICIENT' ELSE 'NO_INSTANT_LIMIT_WARNING' END;
  p:=p||jsonb_build_object('checked_at',at_time,'signature',signature,'status',kind_value);
  IF previous IS NULL OR previous->'signature' IS DISTINCT FROM signature OR previous->'profile' IS DISTINCT FROM profile THEN
   INSERT INTO iot.remote_pond_standard_events(station_id,scope_key,pond_id,checked_at,kind,snapshot)
   VALUES((p->>'station_id')::uuid,p->>'scope_key',(p->>'pond_id')::uuid,at_time,
    CASE WHEN previous IS NOT NULL AND previous->'profile' IS DISTINCT FROM profile THEN 'PROFILE_CHANGED'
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

CREATE FUNCTION admin_rpc.pond_standard_checks(target uuid,scope_value text,pond uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE latest jsonb; events jsonb;
BEGIN
 PERFORM admin_rpc.pond_scope_assert(target,scope_value,false);
 SELECT snapshot-ARRAY['signature'] INTO latest FROM iot.remote_pond_standard_checks
  WHERE station_id=target AND scope_key=scope_value AND pond_id=pond;
 SELECT coalesce(jsonb_agg(item ORDER BY checked_at DESC,event_id),'[]'::jsonb) INTO events FROM (
 SELECT checked_at,event_id,jsonb_build_object('event_id',event_id,'checked_at',checked_at,'kind',kind,
  'status',snapshot->'status','profile',snapshot->'profile','readings',snapshot->'readings') item
 FROM iot.remote_pond_standard_events WHERE station_id=target AND scope_key=scope_value AND pond_id=pond
 ORDER BY checked_at DESC,event_id LIMIT 20) recent;
 RETURN jsonb_build_object('latest',latest,'events',events);
END $$;
ALTER FUNCTION iot.pond_standard_inputs() OWNER TO huahai_schema_owner;
ALTER FUNCTION iot.pond_standard_record(jsonb) OWNER TO huahai_schema_owner;
REVOKE ALL ON FUNCTION iot.pond_standard_inputs(),iot.pond_standard_record(jsonb) FROM PUBLIC,huahai_admin_login;
ALTER FUNCTION admin_rpc.pond_standard_checks(uuid,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_standard_checks(uuid,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_standard_checks(uuid,text,uuid) TO huahai_admin_login;
COMMIT;
