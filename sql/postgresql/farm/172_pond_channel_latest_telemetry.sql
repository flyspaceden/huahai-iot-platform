-- 独立当前读数入口；旧默认历史入口和既有归属验证管线不变。
BEGIN;
DO $migration$
BEGIN
 IF md5(pg_get_functiondef('admin_rpc.pond_channel_telemetry(uuid,uuid,text,bigint,integer,bigint)'::regprocedure)) IS DISTINCT FROM '4633ee4df708c6b66543d13afcefb6cc' THEN
  RAISE EXCEPTION '172 当前塘读数依赖定义不匹配，停止变更';
 END IF;
 IF md5(pg_get_functiondef('admin_rpc.pond_assert_gateway(uuid,uuid,text)'::regprocedure)) IS DISTINCT FROM '6ef16cc0e94e680ebc70e87cdd001ed9' THEN
  RAISE EXCEPTION '172 当前塘读数依赖定义不匹配，停止变更';
 END IF;
 IF md5(pg_get_functiondef('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM 'b7c3d60720558ad587fceae36ea017ab' THEN
  RAISE EXCEPTION '172 当前塘读数依赖定义不匹配，停止变更';
 END IF;
 IF to_regprocedure('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)') IS NOT NULL THEN
  RAISE EXCEPTION '172 当前读数入口已存在，停止覆盖';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_index i WHERE i.indexrelid=to_regclass('iot.collection_channel_latest_verified_scan')
    AND i.indisvalid AND i.indisready AND i.indislive) THEN
  RAISE EXCEPTION '172 当前通道索引尚未就绪，停止变更';
 END IF;
END $migration$;

CREATE FUNCTION admin_rpc.pond_channel_latest_telemetry(selected_unit uuid, target uuid, selected_channel text, maximum integer)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'admin_rpc', 'farm'
AS $function$
DECLARE item jsonb;rows jsonb;old_actor text;old_org text;
BEGIN
 item:=admin_rpc.pond_assert_gateway(target,selected_unit,'telemetry.read');
 old_actor:=current_setting('farm.actor_id',true);old_org:=current_setting('farm.organization_id',true);
 PERFORM set_config('farm.actor_id',coalesce(item->>'business_user_id',''),true),set_config('farm.organization_id',item->>'organization_id',true);
 SELECT coalesce(jsonb_agg(r.frozen||jsonb_build_object('event_id',r.event_id,'received_at',r.received_at,
  'collection_provenance',r.provenance) ORDER BY r.observed_at_ms DESC,r.event_id DESC),'[]') INTO rows
 FROM (SELECT * FROM farm.collection_channel_rows((item->>'station_id')::uuid,selected_unit,NULL,NULL,true,
  CASE WHEN selected_channel IS NULL THEN NULL ELSE target END,selected_channel,NULL)
  WHERE frozen->>'gateway_id'=target::text ORDER BY observed_at_ms DESC,event_id DESC LIMIT maximum) r;
 PERFORM set_config('farm.actor_id',coalesce(old_actor,''),true),set_config('farm.organization_id',coalesce(old_org,''),true);
 RETURN rows;
END $function$;
ALTER FUNCTION admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer) TO huahai_admin_login;
COMMIT;
