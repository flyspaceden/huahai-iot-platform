-- 101真实首次保存回读发现PL/pgSQL变量c与通道别名c冲突；只消除该歧义。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ DECLARE definition text;marker text;replacement text;BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
  WHERE p.oid=to_regprocedure('admin_rpc.sensor_initial_job(uuid)') AND p.prosecdef AND r.rolname='huahai_admin_data_rpc_owner')
 THEN RAISE EXCEPTION '103 baseline owner/signature mismatch'; END IF;
 definition:=pg_get_functiondef('admin_rpc.sensor_initial_job(uuid)'::regprocedure);
 marker:=$m$(SELECT jsonb_object_agg(c->>'channel_key',c->>'channel_id') FROM jsonb_array_elements(current_device->'channels') c)$m$;
 replacement:=$m$(SELECT jsonb_object_agg(current_channel->>'channel_key',current_channel->>'channel_id') FROM jsonb_array_elements(current_device->'channels') current_channel)$m$;
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '103 exact alias baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,replacement);
END $$;
COMMIT;
