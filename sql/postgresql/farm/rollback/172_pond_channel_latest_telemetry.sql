-- 先回退调用此新入口的API/网页，再移除独立只读函数；不动旧读数或原始数据。
BEGIN;
DO $migration$
BEGIN
 IF md5(pg_get_functiondef('admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'::regprocedure)) IS DISTINCT FROM '6351bcd714abe07fba4acc129b81f354' THEN
  RAISE EXCEPTION '172 当前读数入口定义不匹配，停止回退';
 END IF;
END $migration$;
DROP FUNCTION admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer);
COMMIT;
