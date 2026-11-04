-- 公司最高身份的范围豁免仅在本公司；原动作授权和 MFA 条件仍生效。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$
DECLARE
 fn regprocedure:=to_regprocedure('iam.function_action_eligible(uuid,uuid,uuid,text,text[])');
 source text;
 marker text:='station IS NULL OR coalesce(iam.linked_member_station_scope(target,org,station,true),';
BEGIN
 SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef AND provolatile='s'
  AND pg_get_userbyid(proowner)='huahai_admin_rpc_owner';
 IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1
  OR position('iam.company_member_access_allowed(target,org)' IN source)=0 THEN
  RAISE EXCEPTION '137 延后动作授权不是已知塘范围版本，停止更新';
 END IF;
 EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,
  'station IS NULL OR iam.company_full_access_active(target,org) OR coalesce(iam.linked_member_station_scope(target,org,station,true),'));
END $$;
COMMIT;
