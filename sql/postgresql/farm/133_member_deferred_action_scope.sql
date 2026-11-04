-- 旧延后动作没有塘绑定；执行／复核必须按当前整基地授权重新验证。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$
DECLARE sig text; fn oid; source text; marker text; replacement text;
BEGIN
 FOR sig,marker,replacement IN VALUES
 ('iam.function_action_eligible(uuid,uuid,uuid,text,text[])',
 $m$station IS NULL OR NOT iam.station_scope_is_restricted(target) OR EXISTS(SELECT 1 FROM iam.user_station_scopes ss WHERE ss.user_id=target AND ss.station_id=station AND ss.valid_from<=now() AND (ss.valid_until IS NULL OR ss.valid_until>now()))$m$,
 $m$station IS NULL OR coalesce(iam.linked_member_station_scope(target,org,station,true),
  NOT iam.station_scope_is_restricted(target) OR EXISTS(SELECT 1 FROM iam.user_station_scopes ss WHERE ss.user_id=target AND ss.station_id=station AND ss.valid_from<=now() AND (ss.valid_until IS NULL OR ss.valid_until>now())))$m$),
 ('admin_rpc.review_phase5_correction(text,bigint,text,uuid,character,character,character,character,timestamptz,jsonb)',
 $m$  IF NOT EXISTS (SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=request_value.created_by AND role.role_code='PLATFORM_SUPER_ADMIN'$m$,
 $m$  IF (request_value.station_id IS NULL OR iam.linked_member_station_scope(
    request_value.created_by,request_value.organization_id,request_value.station_id,true) IS NULL)
   AND NOT EXISTS (SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=request_value.created_by AND role.role_code='PLATFORM_SUPER_ADMIN'$m$)
 LOOP
  fn:=to_regprocedure(sig);
  SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef
   AND pg_get_userbyid(proowner) IN('huahai_admin_rpc_owner','huahai_admin_data_rpc_owner');
  IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1
   OR (sig LIKE 'iam.%' AND position('iam.company_member_access_allowed(target,org)' IN source)=0)
   OR (sig LIKE 'admin_rpc.%' AND position('iam.function_action_eligible(request_value.created_by' IN source)=0) THEN
   RAISE EXCEPTION '133 延后授权函数位置不匹配：%',sig;
  END IF;
  EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,replacement));
 END LOOP;
END $$;
-- 基地选择入口保留名称和位置，单塘员工不读整基地设备及批次数。
DO $$
DECLARE sig text; fn oid; source text; marker text:='admin_rpc.station_json(item)';
BEGIN
 FOREACH sig IN ARRAY ARRAY['admin_rpc.get_station(text)','admin_rpc.list_stations()'] LOOP
  fn:=to_regprocedure(sig);
  SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef
   AND pg_get_userbyid(proowner)='huahai_admin_data_rpc_owner';
  IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1 THEN
   RAISE EXCEPTION '133 基地计数投影位置不匹配：%',sig;
  END IF;
  EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,$m$(CASE
   WHEN iam.capability_allows_whole_station(item.station_id) THEN admin_rpc.station_json(item)
   ELSE (admin_rpc.station_json(item)-ARRAY['gateway_count','sensor_count','batch_count'])
    ||jsonb_build_object('selection_only',true) END)$m$));
 END LOOP;
END $$;
COMMIT;
