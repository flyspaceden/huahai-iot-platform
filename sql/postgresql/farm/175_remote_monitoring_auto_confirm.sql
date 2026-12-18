-- 175 遥感监测范围不再需要平台确认归属：函数一律按已确认保存；现有待确认范围改为已确认（修订号 +1，重新排队取影像）。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
DO $guard$ BEGIN
 IF md5(pg_get_functiondef('admin_rpc.remote_monitoring_config(jsonb,jsonb,double precision,double precision,uuid)'::regprocedure))
    IS DISTINCT FROM 'f0d0343c25be17567821121ebf481d44' THEN
  RAISE EXCEPTION '175 遥感范围函数版本不匹配';
 END IF;
 -- 塘口边界与标准记录挂在“基地+修订号”上；改修订号会让它们失效，有记录就停下来人工处理。
 IF to_regclass('iot.remote_pond_boundaries') IS NOT NULL THEN
  IF EXISTS(SELECT 1 FROM iot.remote_pond_boundaries WHERE scope_key LIKE 'base-%') THEN
   RAISE EXCEPTION '175 已有基地塘口边界，需人工处理后再执行';
  END IF;
 END IF;
 IF to_regclass('iot.remote_pond_standard_checks') IS NOT NULL THEN
  IF EXISTS(SELECT 1 FROM iot.remote_pond_standard_checks WHERE scope_key LIKE 'base-%') THEN
   RAISE EXCEPTION '175 已有基地塘口标准记录，需人工处理后再执行';
  END IF;
 END IF;
END $guard$;
CREATE OR REPLACE FUNCTION admin_rpc.remote_monitoring_config(previous jsonb, requested jsonb,
 longitude_value double precision, latitude_value double precision, actor uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
DECLARE west double precision; south double precision; east double precision; north double precision;
DECLARE width_m double precision; height_m double precision;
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
 -- 基地属于所在公司：任何人保存的范围都按已确认归属保存，不再需要平台另行确认。
 requested:=jsonb_set(requested,'{ownership_status}','"CONFIRMED"');
 IF previous-ARRAY['revision','updated_at']::text[]=requested THEN RETURN previous; END IF;
 RETURN requested||jsonb_build_object('revision',coalesce((previous->>'revision')::integer,0)+1,
                                    'updated_at',now());
END $$;
ALTER FUNCTION admin_rpc.remote_monitoring_config(jsonb,jsonb,double precision,double precision,uuid)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.remote_monitoring_config(jsonb,jsonb,double precision,double precision,uuid) FROM PUBLIC;

UPDATE iot.stations
   SET remote_monitoring=remote_monitoring||jsonb_build_object(
         'ownership_status','CONFIRMED',
         'revision',coalesce((remote_monitoring->>'revision')::integer,0)+1,
         'updated_at',now())
 WHERE remote_monitoring->>'ownership_status'='UNCONFIRMED';
COMMIT;
