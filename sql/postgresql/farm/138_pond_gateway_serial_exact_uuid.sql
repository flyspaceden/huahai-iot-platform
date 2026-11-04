-- 已按塘口确认的网关 UUID 不再回退匹配业务编号。
BEGIN;
SET LOCAL lock_timeout='10s';

DO $$ DECLARE change_row record;definition text;BEGIN
 FOR change_row IN SELECT * FROM (VALUES
  ('admin_rpc.update_gateway(text,bigint,jsonb,jsonb)',
   $m$WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1 FOR UPDATE;$m$,
   $m$WHERE gateway_id::text = identifier OR (
    nullif(current_setting('huai.pond_serial_gateway',true),'') IS NULL AND gateway_code = identifier
  ) LIMIT 1 FOR UPDATE;$m$),
  ('admin_rpc.update_gateway_serial_for_pond(text,uuid,bigint,jsonb,jsonb)',
   $m$scope:=admin_rpc.pond_gateway_serial_context(identifier,selected_unit);
 target:=(scope->>'gateway_id')::uuid;
 PERFORM admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.update');$m$,
   $m$target:=identifier::uuid;
 scope:=admin_rpc.pond_configuration_begin(target,selected_unit,'gateway.update');$m$),
  ('admin_rpc.update_gateway_serial_for_pond(text,uuid,bigint,jsonb,jsonb)',
   $m$PERFORM set_config('huai.pond_serial_gateway',coalesce(old_marker,''),true);
 RETURN result;$m$,
   $m$IF result#>>'{value,gateway_id}' IS DISTINCT FROM target::text THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM set_config('huai.pond_serial_gateway',coalesce(old_marker,''),true);
 RETURN result;$m$)
 ) AS markers(signature,original,replacement) LOOP
  IF NOT EXISTS(SELECT 1 FROM pg_proc WHERE oid=to_regprocedure(change_row.signature)
   AND prosecdef AND pg_get_userbyid(proowner)='huahai_admin_data_rpc_owner') THEN
   RAISE EXCEPTION '138 网关编辑权限基线不匹配'; END IF;
  definition:=pg_get_functiondef(change_row.signature::regprocedure);
  IF (length(definition)-length(replace(definition,change_row.original,'')))/length(change_row.original)<>1 THEN
   RAISE EXCEPTION '138 网关编辑正文基线不匹配'; END IF;
  EXECUTE replace(definition,change_row.original,change_row.replacement);
 END LOOP;
END $$;

COMMIT;
