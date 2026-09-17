BEGIN;
CREATE TABLE iot.measurement_points (
 point_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 120 AND name=btrim(name)),
 created_by uuid NOT NULL REFERENCES iam.admin_users(user_id),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX point_station_name ON iot.measurement_points(station_id,lower(name));
ALTER TABLE iot.measurement_points ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.measurement_points FORCE ROW LEVEL SECURITY;
CREATE POLICY point_scope ON iot.measurement_points TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_station(station_id)) WITH CHECK(iam.capability_allows_station(station_id));
REVOKE ALL ON iot.measurement_points FROM PUBLIC,huahai_admin_login;
GRANT SELECT,INSERT ON iot.measurement_points TO huahai_admin_data_rpc_owner;
CREATE FUNCTION admin_rpc.measurement_points(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
BEGIN
 PERFORM iam.require_capability('station.read');
 IF NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',point_id,'name',name) ORDER BY name),'[]'::jsonb)
 FROM iot.measurement_points WHERE station_id=target);
END $$;
CREATE FUNCTION admin_rpc.measurement_point_create(target uuid,label text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
DECLARE actor uuid; result jsonb; inserted integer;
BEGIN
 actor:=iam.require_capability('sensor.create');
 IF NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF trace IS NULL OR label IS NULL OR length(btrim(label)) NOT BETWEEN 1 AND 120 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 label:=btrim(label);
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text||lower(label),73412));
 INSERT INTO iot.measurement_points(station_id,name,created_by) VALUES(target,label,actor) ON CONFLICT DO NOTHING;
 GET DIAGNOSTICS inserted=ROW_COUNT;
 SELECT jsonb_build_object('point_id',point_id,'name',name) INTO result FROM iot.measurement_points
 WHERE station_id=target AND lower(name)=lower(label);
 IF inserted=1 THEN
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','measurement.point.create',
   'idempotency_key_hash',encode(public.digest(target::text||lower(label),'sha256'),'hex'),
   'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),
    'organization_id',(SELECT organization_id FROM iot.stations WHERE station_id=target),
    'station_id',target,'reason_code','MEASUREMENT_POINT_CREATED')),
   'measurement_point',result->>'point_id',NULL,result);
 END IF;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.measurement_points(uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.measurement_point_create(uuid,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.measurement_points(uuid),admin_rpc.measurement_point_create(uuid,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.measurement_points(uuid),admin_rpc.measurement_point_create(uuid,text,uuid) TO huahai_admin_login;
COMMIT;
