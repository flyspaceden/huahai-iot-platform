-- 一套成员塘范围，基地列表只作为进入授权塘的入口。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.company_memberships ADD COLUMN pond_scope_confirmed_at timestamptz;
GRANT SELECT(scope_mode,access_reset_at,pond_scope_confirmed_at),UPDATE(version) ON farm.company_memberships TO huahai_admin_rpc_owner;
GRANT SELECT(organization_id,membership_id,station_id,group_id,unit_id,valid_from,valid_until)
 ON farm.member_scopes TO huahai_admin_rpc_owner;
GRANT SELECT(organization_id,station_id,group_id) ON farm.management_groups TO huahai_admin_rpc_owner;
GRANT SELECT(organization_id,station_id,unit_id) ON farm.production_units TO huahai_admin_rpc_owner;
GRANT INSERT(user_id,organization_id,valid_from,granted_by) ON iam.user_organization_scopes TO huahai_admin_rpc_owner;
CREATE POLICY member_scope_iam_lookup ON farm.member_scopes FOR SELECT TO huahai_admin_rpc_owner USING(true);
CREATE POLICY member_scope_iam_group ON farm.management_groups FOR SELECT TO huahai_admin_rpc_owner USING(true);
CREATE POLICY member_scope_iam_unit ON farm.production_units FOR SELECT TO huahai_admin_rpc_owner USING(true);
-- FOR SHARE 仅为正在执行的写请求保留已验证成员行；不授予业务资料写入。
CREATE POLICY member_scope_iam_lock ON farm.company_memberships FOR UPDATE TO huahai_admin_rpc_owner
 USING(true) WITH CHECK(false);

CREATE FUNCTION iam.linked_member_station_scope(target uuid,company_id uuid,station uuid,whole_station boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT b.status='ACTIVE' AND m.status='ACTIVE'
 AND (m.pond_scope_confirmed_at IS NOT NULL OR m.access_reset_at IS NOT NULL
  OR NOT iam.station_scope_is_restricted(target) OR EXISTS(
   SELECT 1 FROM iam.user_station_scopes previous WHERE previous.user_id=target
    AND previous.station_id=station AND previous.valid_from<=now()
    AND (previous.valid_until IS NULL OR previous.valid_until>now())))
 AND (
  m.scope_mode='ALL_COMPANY' OR EXISTS(
   SELECT 1 FROM farm.member_scopes s
   LEFT JOIN farm.management_groups g ON g.organization_id=s.organization_id AND g.group_id=s.group_id
   LEFT JOIN farm.production_units u ON u.organization_id=s.organization_id AND u.unit_id=s.unit_id
   WHERE s.organization_id=m.organization_id AND s.membership_id=m.membership_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
    AND (s.station_id=station OR (NOT whole_station AND (g.station_id=station OR u.station_id=station)))))
 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=company_id AND b.linked_admin_user_id=target
$$;
ALTER FUNCTION iam.linked_member_station_scope(uuid,uuid,uuid,boolean) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.linked_member_station_scope(uuid,uuid,uuid,boolean) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.linked_member_station_scope(uuid,uuid,uuid,boolean) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION iam.linked_member_station_ids(target uuid,company_id uuid) RETURNS uuid[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT CASE WHEN EXISTS(SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=company_id AND b.linked_admin_user_id=target) THEN ARRAY(
  SELECT s.station_id FROM iot.stations s WHERE s.organization_id=company_id
   AND iam.linked_member_station_scope(target,company_id,s.station_id,false)
  ORDER BY s.station_id) END
$$;
ALTER FUNCTION iam.linked_member_station_ids(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.linked_member_station_ids(uuid,uuid) FROM PUBLIC,huahai_admin_login;

-- 旧无塘标识的记录按整基地保护；基地目录仍可用作选塘。
CREATE FUNCTION iam.capability_allows_whole_station(station uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT iam.capability_allows_station(station) AND NOT EXISTS(
  SELECT 1 FROM iam.request_capabilities c JOIN iot.stations s ON s.station_id=station
  WHERE c.backend_pid=pg_backend_pid() AND c.transaction_id=txid_current()
   AND (c.organization_id IS NULL OR c.organization_id=s.organization_id)
   AND NOT iam.company_full_access_active(c.actor_id,s.organization_id)
   AND iam.linked_member_station_scope(c.actor_id,s.organization_id,station,true) IS FALSE)
$$;
ALTER FUNCTION iam.capability_allows_whole_station(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.capability_allows_whole_station(uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.capability_allows_whole_station(uuid) TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner;

CREATE FUNCTION iam.linked_company_member_exists(target uuid,company_id uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
  WHERE m.organization_id=company_id AND b.linked_admin_user_id=target AND b.status='ACTIVE')
$$;
ALTER FUNCTION iam.linked_company_member_exists(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.linked_company_member_exists(uuid,uuid) FROM PUBLIC,huahai_admin_login;

-- 只在最高负责人明确保存后台／大屏开放项时建立新公司关系，绝不重开旧行。
CREATE FUNCTION iam.prepare_linked_company_function_grants(actor uuid,target uuid,company_id uuid,grants jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE member_status text; reset_at timestamptz;
BEGIN
 SELECT m.status,m.access_reset_at INTO member_status,reset_at
 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=company_id AND b.linked_admin_user_id=target;
 IF NOT FOUND THEN RETURN; END IF;
 IF member_status<>'ACTIVE' AND reset_at IS NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:MEMBER_PRESET_NEEDS_RESET'; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(grants) g
   WHERE g->>'permission_code' IN('surface.backend.access','surface.screen.access') AND g->'allowed'='true'::jsonb)
  AND NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=company_id
   AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) THEN
  INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,granted_by)
  VALUES(target,company_id,now(),actor);
 END IF;
END $$;
ALTER FUNCTION iam.prepare_linked_company_function_grants(uuid,uuid,uuid,jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.prepare_linked_company_function_grants(uuid,uuid,uuid,jsonb) FROM PUBLIC,huahai_admin_login;

CREATE FUNCTION admin_rpc.member_write_fence(company_id uuid,action_value text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE actor uuid; member_status text;
BEGIN
 IF company_id IS NULL THEN RETURN; END IF;
 actor:=iam.require_capability(action_value);
 IF NOT EXISTS(
  SELECT 1 FROM iam.request_capabilities c WHERE c.backend_pid=pg_backend_pid()
   AND c.transaction_id=txid_current() AND c.actor_id=actor AND c.action=action_value
   AND c.organization_id=company_id
 ) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF iam.company_full_access_active(actor,NULL) THEN RETURN; END IF;
 SELECT m.status INTO member_status FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=company_id AND b.linked_admin_user_id=actor FOR SHARE OF m;
 IF FOUND AND member_status<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
END $$;
ALTER FUNCTION admin_rpc.member_write_fence(uuid,text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.member_write_fence(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.member_write_fence(uuid,text) TO huahai_admin_login;

DO $$
DECLARE sig text; old_text text; new_text text; source text; fn oid;
BEGIN
 FOR sig,old_text,new_text IN VALUES
 ('iam.authorize_request(character,text,uuid,uuid)',
 $m$  IF target_station_id IS NOT NULL AND NOT is_global AND NOT highest
     AND iam.station_scope_is_restricted(session_row.user_id) AND NOT EXISTS (
       SELECT 1 FROM iam.user_station_scopes AS scope
       WHERE scope.user_id = session_row.user_id
         AND scope.station_id = target_station_id
         AND scope.valid_from <= now()
         AND (scope.valid_until IS NULL OR scope.valid_until > now())
     ) THEN$m$,
 $m$  IF target_station_id IS NOT NULL AND NOT highest AND NOT coalesce(
    iam.linked_member_station_scope(session_row.user_id,target_organization_id,target_station_id,target_action NOT IN (
      'station.read','screen.read','gateway.read','gateway.create','gateway.update',
      'sensor.read','sensor.create','telemetry.read')),
    is_global OR NOT iam.station_scope_is_restricted(session_row.user_id) OR EXISTS (
       SELECT 1 FROM iam.user_station_scopes AS scope
       WHERE scope.user_id = session_row.user_id
         AND scope.station_id = target_station_id
         AND scope.valid_from <= now()
         AND (scope.valid_until IS NULL OR scope.valid_until > now())
     )) THEN$m$),
 ('iam.capability_allows(uuid,uuid)',
 $m$      AND iam.function_row_allows(capability.actor_id,row_organization_id,capability.action)$m$,
 $m$      AND iam.function_row_allows(capability.actor_id,row_organization_id,capability.action)
      AND (row_station_id IS NULL OR iam.company_full_access_active(capability.actor_id,row_organization_id)
       OR coalesce(iam.linked_member_station_scope(capability.actor_id,row_organization_id,row_station_id,capability.action NOT IN (
                'station.read','screen.read','gateway.read','gateway.create','gateway.update',
                'sensor.read','sensor.create','telemetry.read')),true))$m$),
 ('iam.capability_allows(uuid,uuid)',
 $m$            OR NOT iam.station_scope_is_restricted(capability.actor_id)
            OR EXISTS (
              SELECT 1 FROM iam.user_station_scopes AS scope
              WHERE scope.user_id = capability.actor_id
                AND scope.station_id = row_station_id
                AND scope.valid_from <= now()
                AND (scope.valid_until IS NULL OR scope.valid_until > now())
            )$m$,
 $m$            OR coalesce(iam.linked_member_station_scope(capability.actor_id,row_organization_id,row_station_id,capability.action NOT IN (
                'station.read','screen.read','gateway.read','gateway.create','gateway.update',
                'sensor.read','sensor.create','telemetry.read')),
              NOT iam.station_scope_is_restricted(capability.actor_id) OR EXISTS (
              SELECT 1 FROM iam.user_station_scopes AS scope
              WHERE scope.user_id = capability.actor_id
                AND scope.station_id = row_station_id
                AND scope.valid_from <= now()
                AND (scope.valid_until IS NULL OR scope.valid_until > now())
            ))$m$),
 ('farm.pond_map_iam_context(uuid,uuid,uuid)',
 $m$ RETURN jsonb_build_object('admin_user_id',admin_ref,'iam_stations',CASE WHEN restricted THEN to_jsonb(station_ids) ELSE 'null'::jsonb END,$m$,
 $m$ RETURN jsonb_build_object('admin_user_id',admin_ref,'iam_stations',CASE
   WHEN highest THEN 'null'::jsonb WHEN iam.linked_member_station_ids(admin_ref,org) IS NOT NULL
   THEN to_jsonb(iam.linked_member_station_ids(admin_ref,org))
   WHEN restricted THEN to_jsonb(station_ids) ELSE 'null'::jsonb END,$m$),
 ('admin_rpc.get_function_permissions(uuid,uuid)',
 $m$'inherit_role_permissions',coalesce(data.inherit_role_permissions,true),$m$,
 $m$'inherit_role_permissions',coalesce(data.inherit_role_permissions,true),
  'linked_company_member',iam.linked_company_member_exists(target,org),'pond_station_ids',iam.linked_member_station_ids(target,org),$m$),
 ('iam.function_actor_can_manage(uuid,uuid,uuid)',
 $m$ AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))$m$,
 $m$ AND (iam.linked_company_member_exists(target,org) OR EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=target AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))$m$),
 ('admin_rpc.list_function_users(uuid,uuid,integer)',
 $m$AND EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))$m$,
 $m$AND (iam.linked_company_member_exists(u.user_id,org) OR EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))$m$),
 ('admin_rpc.set_function_permissions(uuid,uuid,bigint,jsonb,text,text,uuid)',
 $m$ IF old.version<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;$m$,
 $m$ IF old.version<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 PERFORM iam.prepare_linked_company_function_grants(actor,target,org,new_grants);$m$),
 ('admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid)',
 $m$ IF new_state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE' AND EXISTS$m$,
 $m$ IF new_state='ACTIVE' AND NOT iam.company_member_access_allowed(target,org)
  THEN RAISE EXCEPTION 'HUAI_REASON:OWNER_TARGET_NOT_ELIGIBLE'; END IF;
 IF new_state='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE' AND EXISTS$m$),
 ('admin_rpc.screen_assert(text,uuid,boolean)',
 $m$  IF EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor)$m$,
 $m$  IF iam.linked_member_station_scope(actor,org,target,false) IS NULL AND EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor)$m$)
 LOOP
  fn:=to_regprocedure(sig);
  SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef;
  IF source IS NULL OR (length(source)-length(replace(source,old_text,'')))/length(old_text)<>1 THEN
   RAISE EXCEPTION '129 IAM范围检查位置不匹配：%',sig;
  END IF;
  EXECUTE replace(pg_get_functiondef(fn),source,replace(source,old_text,new_text));
 END LOOP;
END $$;

-- 老整基地遥测及批次记录未冻结塘身份，不能通过选塘页面或直接RPC越权。
DO $$
DECLARE sig text; marker text; source text; fn oid;
BEGIN
 FOR sig,marker IN VALUES
  ('admin_rpc.screen_channels(uuid)',$m$ RETURN admin_rpc.screen_channel_catalog(target);$m$),
  ('admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)',$m$ IF gateway IS NULL$m$),
  ('admin_rpc.collection_channel_observations(uuid,uuid,text,bigint,bigint,integer)',$m$ IF maximum IS NULL$m$),
  ('admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text)',$m$ IF latest_only IS NULL$m$)
 LOOP
  fn:=to_regprocedure(sig);
  SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef
   AND pg_get_userbyid(proowner)='huahai_admin_data_rpc_owner';
  IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1 THEN
   RAISE EXCEPTION '129 整基地读守卫位置不匹配：%',sig;
  END IF;
  EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,$m$ IF NOT iam.capability_allows_whole_station(target) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
$m$||marker));
 END LOOP;
 FOR sig,marker IN VALUES
 ('iam.capability_allows_batch(uuid)','iam.capability_allows(station.organization_id, station.station_id)'),
 ('iam.capability_allows_inspection(uuid)','iam.capability_allows(station.organization_id, station.station_id)'),
 ('iam.capability_allows_inspection_asset(uuid)','iam.capability_allows(station.organization_id, station.station_id)'),
 ('iam.capability_allows_inspection_revision(uuid)','iam.capability_allows(station.organization_id, station.station_id)'),
 ('farm.collection_admin_alerts(uuid)','iam.capability_allows_station((attribution->>''business_station_id'')::uuid)'),
 ('farm.collection_gateway_admin_rows(uuid,text,bigint,bigint,integer)','iam.capability_allows_station(d.station_id)')
 LOOP
  fn:=to_regprocedure(sig);
  SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef;
  IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1 THEN
   RAISE EXCEPTION '129 旧基地数据位置不匹配：%',sig;
  END IF;
  EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,CASE
   WHEN sig='farm.collection_admin_alerts(uuid)' THEN 'iam.capability_allows_whole_station((attribution->>''business_station_id'')::uuid)'
   WHEN sig='farm.collection_gateway_admin_rows(uuid,text,bigint,bigint,integer)' THEN 'iam.capability_allows_whole_station(d.station_id)'
   ELSE 'iam.capability_allows_whole_station(station.station_id)' END));
 END LOOP;
END $$;
ALTER POLICY admin_production_batches_scope ON iot.production_batches TO huahai_admin_data_rpc_owner
 USING (iam.capability_allows_whole_station(station_id)) WITH CHECK (iam.capability_allows_whole_station(station_id));
ALTER POLICY admin_alerts_scope ON iot.alerts TO huahai_admin_data_rpc_owner
 USING (iam.capability_allows_whole_station(station_id)) WITH CHECK (iam.capability_allows_whole_station(station_id));

-- 老水质监测页面是整基地数据，不能拿单塘范围打开。
DO $$
DECLARE fn oid:=to_regprocedure('admin_rpc.disease_demo_assert(uuid,boolean)'); source text; marker text;
BEGIN
 SELECT prosrc INTO source FROM pg_proc WHERE oid=fn AND prosecdef;
 marker:=$m$ RETURN actor;$m$;
 IF source IS NULL OR (length(source)-length(replace(source,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '129 整站水质守卫位置不匹配';
 END IF;
 EXECUTE replace(pg_get_functiondef(fn),source,replace(source,marker,$m$ IF EXISTS(
  SELECT 1 FROM iot.stations s WHERE s.station_id=target
  AND NOT iam.company_full_access_active(actor,s.organization_id)
  AND iam.linked_member_station_scope(actor,s.organization_id,target,true) IS FALSE
 ) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
$m$||marker));
END $$;
GRANT EXECUTE ON FUNCTION iam.company_full_access_active(uuid,uuid) TO huahai_admin_data_rpc_owner;
COMMIT;
