-- Nullable configuration only; no historical base fill, telemetry or statistic changes.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
ALTER TABLE iot.stations ADD COLUMN remote_monitoring jsonb;

CREATE FUNCTION admin_rpc.remote_monitoring_config(previous jsonb, requested jsonb,
 longitude_value double precision, latitude_value double precision, actor uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
DECLARE west double precision; south double precision; east double precision; north double precision;
DECLARE width_m double precision; height_m double precision; same_range boolean;
BEGIN
 IF requested IS NULL OR jsonb_typeof(requested) IS DISTINCT FROM 'object'
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_MONITORING_INVALID'; END IF;
 IF (SELECT array_agg(key ORDER BY key) FROM jsonb_object_keys(requested) key) IS DISTINCT FROM
    ARRAY['bbox_wgs84','enabled','ownership_status']::text[] OR
   jsonb_typeof(requested->'enabled') IS DISTINCT FROM 'boolean' OR
   jsonb_typeof(requested->'ownership_status') IS DISTINCT FROM 'string' OR
   requested->>'ownership_status' NOT IN ('CONFIRMED','UNCONFIRMED') OR
   jsonb_typeof(requested->'bbox_wgs84') IS DISTINCT FROM 'array'
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_MONITORING_INVALID'; END IF;
 IF jsonb_array_length(requested->'bbox_wgs84')<>4 OR
   EXISTS(SELECT 1 FROM jsonb_array_elements(requested->'bbox_wgs84') n WHERE jsonb_typeof(n) IS DISTINCT FROM 'number')
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_MONITORING_INVALID'; END IF;
 west:=(requested->'bbox_wgs84'->>0)::double precision;
 south:=(requested->'bbox_wgs84'->>1)::double precision;
 east:=(requested->'bbox_wgs84'->>2)::double precision;
 north:=(requested->'bbox_wgs84'->>3)::double precision;
 IF NOT(west>=-180 AND west<east AND east<=180 AND south>=-55 AND south<north AND north<=83)
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_RANGE_INVALID'; END IF;
 width_m:=(east-west)*111320*cos(radians((north+south)/2)); height_m:=(north-south)*111320;
 IF NOT(width_m BETWEEN 199 AND 20001 AND height_m BETWEEN 199 AND 20001)
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_RANGE_SIZE_INVALID'; END IF;
 -- stations stores six decimal places; validate the value that is actually persisted.
 longitude_value:=round(longitude_value::numeric,6)::double precision;
 latitude_value:=round(latitude_value::numeric,6)::double precision;
 IF longitude_value IS NULL OR latitude_value IS NULL OR
    NOT(longitude_value BETWEEN west AND east AND latitude_value BETWEEN south AND north)
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_LOCATION_OUTSIDE_RANGE'; END IF;
 same_range:=coalesce(previous->'bbox_wgs84'=requested->'bbox_wgs84',false);
 IF requested->>'ownership_status'='CONFIRMED' AND NOT
    (same_range AND previous->>'ownership_status'='CONFIRMED') AND NOT EXISTS(
      SELECT 1 FROM iam.user_roles b JOIN iam.roles r USING(role_id)
      WHERE b.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN'
        AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now()))
 THEN RAISE EXCEPTION 'HUAI_REASON:REMOTE_CONFIRMATION_FORBIDDEN'; END IF;
 IF previous-ARRAY['revision','updated_at']::text[]=requested THEN RETURN previous; END IF;
 RETURN requested||jsonb_build_object('revision',coalesce((previous->>'revision')::integer,0)+1,
                                    'updated_at',now());
END $$;
ALTER FUNCTION admin_rpc.remote_monitoring_config(jsonb,jsonb,double precision,double precision,uuid)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.remote_monitoring_config(jsonb,jsonb,double precision,double precision,uuid) FROM PUBLIC;

ALTER FUNCTION admin_rpc.station_json(iot.stations) RENAME TO station_json_before_remote_monitoring;
CREATE FUNCTION admin_rpc.station_json(row_value iot.stations) RETURNS jsonb
LANGUAGE SQL STABLE SET search_path=pg_catalog,admin_rpc AS $$
 SELECT admin_rpc.station_json_before_remote_monitoring(row_value)||CASE
 WHEN row_value.remote_monitoring IS NULL THEN '{}'::jsonb
 ELSE jsonb_build_object('remote_monitoring',row_value.remote_monitoring) END
$$;
ALTER FUNCTION admin_rpc.station_json(iot.stations) OWNER TO huahai_admin_data_rpc_owner;

DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb)'::regprocedure);
 marker:='command_value jsonb)';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'monitor create signature baseline mismatch'; END IF;
 definition:=replace(definition,marker,'remote_monitoring_value jsonb, command_value jsonb)');
 marker:='address_detail, latitude, longitude, status, source_type, data_truth,';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'monitor create columns baseline mismatch'; END IF;
 definition:=replace(definition,marker,'address_detail, latitude, longitude, remote_monitoring, status, source_type, data_truth,');
 marker:='longitude_value, ''INACTIVE''';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'monitor create values baseline mismatch'; END IF;
 definition:=replace(definition,marker,'longitude_value, admin_rpc.remote_monitoring_config(NULL, remote_monitoring_value, longitude_value, latitude_value, actor), ''INACTIVE''');
 EXECUTE definition;

 definition:=pg_get_functiondef('admin_rpc.update_station(text,bigint,jsonb,jsonb)'::regprocedure);
 marker:='  WHERE station_id = before_item.station_id RETURNING * INTO item;';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'monitor patch baseline mismatch'; END IF;
 definition:=replace(definition,marker,', remote_monitoring = CASE WHEN changes ? ''remote_monitoring'' OR (before_item.remote_monitoring IS NOT NULL AND (changes ? ''longitude'' OR changes ? ''latitude'')) THEN admin_rpc.remote_monitoring_config(before_item.remote_monitoring, CASE WHEN changes ? ''remote_monitoring'' THEN changes->''remote_monitoring'' ELSE before_item.remote_monitoring-ARRAY[''revision'',''updated_at'']::text[] END, CASE WHEN changes ? ''longitude'' THEN (changes->>''longitude'')::double precision ELSE before_item.longitude END, CASE WHEN changes ? ''latitude'' THEN (changes->>''latitude'')::double precision ELSE before_item.latitude END, actor) ELSE before_item.remote_monitoring END'||E'\n'||marker);
 EXECUTE definition;
END $$;
ALTER FUNCTION admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb,jsonb)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb,jsonb) TO huahai_admin_login;
COMMIT;
