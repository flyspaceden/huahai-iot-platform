-- 品质／建议只校验清单中的批次身份，不借用生产批次查看权限。
BEGIN;
SET LOCAL lock_timeout='10s';
GRANT SELECT ON iot.production_batches,farm.batch_profiles TO huahai_farm_iot_read_owner;
CREATE POLICY screen_legacy_batch ON iot.production_batches FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY screen_legacy_batch_profile ON farm.batch_profiles FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE FUNCTION farm.screen_legacy_batch(selected_unit uuid,kind text,resource_id text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE imported jsonb;result jsonb;
BEGIN
 IF kind IS NULL OR kind NOT IN('INSPECTION','ADVICE') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 imported:=farm.legacy_pond_target(selected_unit,kind,resource_id);
 IF imported IS NULL OR imported#>>'{original_identity,batch,batch_id}' IS NULL THEN RETURN NULL; END IF;
 SELECT jsonb_build_object('batch_id',b.batch_id,'station_id',b.station_id,'farm_managed',false) INTO result
 FROM iot.production_batches b JOIN farm.production_units u ON u.unit_id=selected_unit
  AND u.organization_id=farm.company() AND b.station_id=u.station_id
 WHERE b.batch_id::text=imported#>>'{original_identity,batch,batch_id}'
  AND b.station_id::text=imported#>>'{original_identity,batch,station_id}'
  AND NOT EXISTS(SELECT 1 FROM farm.batch_profiles p WHERE p.batch_id=b.batch_id);
 RETURN result;
END $$;
ALTER FUNCTION farm.screen_legacy_batch(uuid,text,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_legacy_batch(uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_legacy_batch(uuid,text,text) TO huahai_farm_runtime;
ALTER FUNCTION farm.screen_legacy_batch(uuid,text,text) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.screen_legacy_batch(uuid,text,text) SET jit=off;
COMMIT;
