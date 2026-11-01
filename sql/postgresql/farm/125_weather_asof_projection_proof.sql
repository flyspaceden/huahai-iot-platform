-- 共享气象仅补公司和采样归属有效期，不暴露源塘或实物设备标识。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$
DECLARE
 signatures text[]:=ARRAY[
  'farm.alert_weather_observations(uuid,uuid,timestamptz,timestamptz,integer)',
  'farm.alert_weather_history_observations(uuid,uuid,bigint,timestamptz,timestamptz,integer)'];
 before_hashes text[]:=ARRAY['a973fb0b696cba890798e922720e642d','507039087ea93d3a0988d2ef4c58e09c'];
 after_hashes text[]:=ARRAY['6c826f7d3c58a30bffaa8dedbed09fd4','4facf03402724b3a2c5f67b5a24cd9ee'];
 marker text:=$m$   'resolution_state',item#>'{collection_provenance,resolution_state}',
   'business_station_id',selected_station,$m$;
 replacement text:=$m$   'resolution_state',item#>'{collection_provenance,resolution_state}',
   'organization_id',item#>'{collection_provenance,organization_id}',
   'effective_from',item#>'{collection_provenance,effective_from}',
   'effective_until',item#>'{collection_provenance,effective_until}',
   'business_station_id',selected_station,$m$;
 target regprocedure; definition text; body text; before_attributes jsonb; after_attributes jsonb; i integer;
BEGIN
 FOR i IN 1..array_length(signatures,1) LOOP
  target:=to_regprocedure(signatures[i]);
  SELECT p.prosrc,
   (to_jsonb(p)-'prosrc'-'prosqlbody'-'proargdefaults')||jsonb_build_object(
    'arguments',pg_get_function_arguments(p.oid),'result',pg_get_function_result(p.oid))
  INTO body,before_attributes FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
  WHERE p.oid=target AND l.lanname='plpgsql' AND p.prosecdef AND p.provolatile='v'
   AND pg_get_userbyid(p.proowner)='huahai_farm_iot_read_owner'
   AND replace(array_to_string(p.proconfig,'|'),' ','')=
    'search_path=pg_catalog,farm,iot|plan_cache_mode=force_generic_plan|jit=off'
   AND has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE')
   AND NOT EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
    WHERE a.grantee=0 AND a.privilege_type='EXECUTE');
  IF body IS NULL OR md5(body)<>before_hashes[i]
   OR (length(body)-length(replace(body,marker,'')))/length(marker)<>1 THEN
   RAISE EXCEPTION '125 气象归属投影基线、权限或唯一标记不匹配，已停止更新：%',signatures[i];
  END IF;
  definition:=pg_get_functiondef(target);
  EXECUTE replace(definition,marker,replacement);
  SELECT p.prosrc,
   (to_jsonb(p)-'prosrc'-'prosqlbody'-'proargdefaults')||jsonb_build_object(
    'arguments',pg_get_function_arguments(p.oid),'result',pg_get_function_result(p.oid))
  INTO body,after_attributes FROM pg_proc p WHERE p.oid=target;
  IF md5(body)<>after_hashes[i] OR before_attributes IS DISTINCT FROM after_attributes THEN
   RAISE EXCEPTION '125 气象归属投影正文或属性校验失败，已停止更新：%',signatures[i];
  END IF;
 END LOOP;
END $$;
COMMIT;
