-- 塘口读取的历史操作变量显式限定作用域，避免与目标表同名列产生歧义。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ DECLARE definition text;markers text[];replacements text[];i integer;BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
  JOIN pg_language l ON l.oid=p.prolang
  WHERE p.oid=to_regprocedure('admin_rpc.pond_can_gateway(uuid,text)') AND p.prosecdef
   AND l.lanname='plpgsql' AND r.rolname='huahai_admin_data_rpc_owner')
 THEN RAISE EXCEPTION '121 塘口设备读取函数的权限或签名不匹配，已停止更新'; END IF;
 definition:=pg_get_functiondef('admin_rpc.pond_can_gateway(uuid,text)'::regprocedure);
 markers:=ARRAY[
  $m$DECLARE assigned jsonb;selected_unit uuid;operation_kind text;operation_id text;$m$,
  $m$p.operation_kind=operation_kind$m$,
  $m$p.operation_id::text=operation_id$m$];
 replacements:=ARRAY[
  $m$<<pond_read>>
DECLARE assigned jsonb;selected_unit uuid;operation_kind text;operation_id text;$m$,
  $m$p.operation_kind=pond_read.operation_kind$m$,
  $m$p.operation_id::text=pond_read.operation_id$m$];
 FOR i IN 1..array_length(markers,1) LOOP
  IF (length(definition)-length(replace(definition,markers[i],'')))/length(markers[i])<>1
  THEN RAISE EXCEPTION '121 塘口设备读取基线不匹配，已停止更新'; END IF;
  definition:=replace(definition,markers[i],replacements[i]);
 END LOOP;
 EXECUTE definition;
END $$;
COMMIT;
