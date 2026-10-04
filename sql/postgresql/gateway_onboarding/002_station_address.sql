-- Nullable address metadata only. No historical fill, source/status or device changes.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
ALTER TABLE iot.stations ADD COLUMN address_detail varchar(512);

-- Preserve the deployed station JSON additions (including demo capabilities).
ALTER FUNCTION admin_rpc.station_json(iot.stations) RENAME TO station_json_before_address;
CREATE FUNCTION admin_rpc.station_json(row_value iot.stations) RETURNS jsonb
LANGUAGE SQL STABLE SET search_path=pg_catalog,admin_rpc AS $$
 SELECT admin_rpc.station_json_before_address(row_value) || CASE
 WHEN row_value.address_detail IS NULL THEN '{}'::jsonb
 ELSE jsonb_build_object('address_detail',row_value.address_detail) END
$$;
ALTER FUNCTION admin_rpc.station_json(iot.stations) OWNER TO huahai_admin_data_rpc_owner;

DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,jsonb)'::regprocedure);
 marker:='command_value jsonb)';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'station address create signature baseline mismatch'; END IF;
 definition:=replace(definition,marker,'address_detail_value text, command_value jsonb)');
 marker:='city, district, latitude, longitude, status, source_type, data_truth,';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'station address create columns baseline mismatch'; END IF;
 definition:=replace(definition,marker,'city, district, address_detail, latitude, longitude, status, source_type, data_truth,');
 marker:='district_value, latitude_value,';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'station address create values baseline mismatch'; END IF;
 definition:=replace(definition,marker,'district_value, address_detail_value, latitude_value,');
 EXECUTE definition;

 definition:=pg_get_functiondef('admin_rpc.update_station(text,bigint,jsonb,jsonb)'::regprocedure);
 marker:='district = CASE WHEN changes ? ''district'' THEN changes ->> ''district'' ELSE district END,';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'station address patch baseline mismatch'; END IF;
 definition:=replace(definition,marker,marker||E'\n    address_detail = CASE WHEN changes ? ''address_detail'' THEN changes ->> ''address_detail'' ELSE address_detail END,');
 EXECUTE definition;
END $$;
ALTER FUNCTION admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_station(uuid,text,text,text,text,text,text,text,double precision,double precision,text,jsonb) TO huahai_admin_login;
COMMIT;
