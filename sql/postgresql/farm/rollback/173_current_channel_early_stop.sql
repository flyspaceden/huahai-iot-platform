-- 仅恢复当前读数入口并移除本版私有函数；不修改任何业务数据或历史缓存。
BEGIN;
SET LOCAL lock_timeout='1s';
SET LOCAL statement_timeout='30s';
DO $migration$
DECLARE definition text;history_hash text;old_owner oid;old_acl aclitem[];old_config text[];
BEGIN
 IF md5(pg_get_functiondef('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM 'b7c3d60720558ad587fceae36ea017ab' OR NOT farm._history_contract_ok() THEN
  RAISE EXCEPTION '173 原采样归属或历史校验定义不匹配，停止变更';
 END IF;
 history_hash:=farm._history_contract_hash();
 SELECT proowner,proacl,proconfig INTO old_owner,old_acl,old_config FROM pg_proc WHERE oid='admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure;
 IF md5(pg_get_functiondef('farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '755636aade639ca94bd2bb5a61724b21'
 OR md5(pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '04a379975cda2c6a98a90c8ffdf07d5c' THEN
  RAISE EXCEPTION '173 回退前定义不匹配，停止覆盖';
 END IF;
 SELECT pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure) INTO definition;
 IF (length(definition)-length(replace(definition,'farm.collection_current_channel_rows(','')))/length('farm.collection_current_channel_rows(')<>1 THEN
  RAISE EXCEPTION '173 回退调用位置不匹配，停止覆盖';
 END IF;
 EXECUTE replace(definition,'farm.collection_current_channel_rows(','farm.collection_channel_rows(');
 DROP FUNCTION farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer);
 IF md5(pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '6351bcd714abe07fba4acc129b81f354' OR to_regprocedure('farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)') IS NOT NULL THEN
  RAISE EXCEPTION '173 回退结果不匹配，已回滚';
 END IF;
 IF md5(pg_get_functiondef('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM 'b7c3d60720558ad587fceae36ea017ab'
 OR NOT farm._history_contract_ok() OR farm._history_contract_hash() IS DISTINCT FROM history_hash THEN
  RAISE EXCEPTION '173 原采样归属或历史校验发生变化，已回滚';
 END IF;
 IF EXISTS(SELECT 1 FROM pg_proc WHERE oid='admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure AND (proowner IS DISTINCT FROM old_owner OR proacl IS DISTINCT FROM old_acl OR proconfig IS DISTINCT FROM old_config)) THEN
  RAISE EXCEPTION '173 当前读数入口权限或配置发生变化，已回滚';
 END IF;
END $migration$;
COMMIT;
