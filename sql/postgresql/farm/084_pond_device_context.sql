-- 业务目标塘不是实际安装事实；目标登记不授予控制资格。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.gateway_pond_targets (
 target_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 unit_id uuid NOT NULL,gateway_id uuid NOT NULL UNIQUE REFERENCES iot.gateways,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),recorded_by uuid NOT NULL REFERENCES iam.admin_users,
 onboarding_id uuid REFERENCES iot.gateway_onboardings(id),
 basis text NOT NULL DEFAULT 'REGISTERED_PLAN' CHECK(basis IN('REGISTERED_PLAN','LEGACY_CONFIRMED')),
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id),
 UNIQUE(organization_id,target_id)
);
CREATE TABLE farm.sensor_config_pond_targets (
 target_id uuid NOT NULL REFERENCES farm.gateway_pond_targets,organization_id uuid NOT NULL,
 gateway_id uuid NOT NULL,technical_asset_id text NOT NULL,physical_asset_id uuid NOT NULL REFERENCES farm.physical_sensor_assets,
 config_revision bigint NOT NULL,config_hash text NOT NULL,point_id text NOT NULL,
 channel_instance_ids jsonb NOT NULL,recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(gateway_id,technical_asset_id,config_revision),
 FOREIGN KEY(gateway_id,config_revision) REFERENCES iot.sensor_configuration_versions(gateway_id,revision),
 FOREIGN KEY(organization_id,target_id) REFERENCES farm.gateway_pond_targets(organization_id,target_id),
 CHECK(config_hash ~ '^[0-9a-f]{64}$'),CHECK(jsonb_typeof(channel_instance_ids)='array')
);
CREATE TABLE farm.pond_measurement_points (
 point_id uuid PRIMARY KEY REFERENCES iot.measurement_points,organization_id uuid NOT NULL,unit_id uuid NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['gateway_pond_targets','sensor_config_pond_targets','pond_measurement_points'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_admin_login,huahai_farm_runtime',t);
  EXECUTE format('GRANT SELECT ON farm.%I TO huahai_farm_iot_read_owner',t);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_admin_data_rpc_owner',t);
  EXECUTE format('CREATE POLICY pond_private_read ON farm.%I FOR SELECT TO huahai_farm_iot_read_owner USING(true)',t);
  EXECUTE format('CREATE POLICY pond_private_write ON farm.%I TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(true)',t);
  EXECUTE format('CREATE TRIGGER pond_target_immutable BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
 END LOOP;
END $$;

-- 新配置的探头声明有独立来源，不借用“实际安装”事件外键。
ALTER TABLE farm.sensor_channel_instances ADD COLUMN target_plan_id uuid REFERENCES farm.gateway_pond_targets;
DO $$ DECLARE c record; BEGIN
 FOR c IN SELECT conname FROM pg_constraint WHERE conrelid='farm.sensor_channel_instances'::regclass
  AND contype='c' AND pg_get_constraintdef(oid) LIKE '%creation_basis%' LOOP
  EXECUTE format('ALTER TABLE farm.sensor_channel_instances DROP CONSTRAINT %I',c.conname);
 END LOOP;
END $$;
ALTER TABLE farm.sensor_channel_instances ADD CONSTRAINT collection_channel_creation_basis CHECK(
 (creation_basis='BUSINESS' AND created_by IS NOT NULL AND technical_created_by IS NULL AND installation_basis_change_id IS NULL AND target_plan_id IS NULL)
 OR (creation_basis='CONFIG_SAVE' AND created_by IS NULL AND technical_created_by IS NOT NULL AND installation_basis_change_id IS NOT NULL AND target_plan_id IS NULL)
 OR (creation_basis='TARGET_PLAN' AND created_by IS NULL AND technical_created_by IS NOT NULL AND installation_basis_change_id IS NULL AND target_plan_id IS NOT NULL));
GRANT SELECT,INSERT ON farm.physical_sensor_assets,farm.sensor_channel_instances TO huahai_admin_data_rpc_owner;
CREATE POLICY pond_planned_asset ON farm.physical_sensor_assets TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(true);
CREATE POLICY pond_planned_channel ON farm.sensor_channel_instances TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(creation_basis='TARGET_PLAN');

CREATE FUNCTION admin_rpc.measurement_points_for_pond(station uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE item jsonb;rows jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'sensor.read');
 IF item->>'station_id' IS DISTINCT FROM station::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object('point_id',p.point_id,'name',p.name) ORDER BY p.name),'[]') INTO rows
 FROM iot.measurement_points p WHERE p.station_id=station AND (
  EXISTS(SELECT 1 FROM farm.pond_measurement_points b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id)
  OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit AND b.point_id=p.point_id
   AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now()))
  OR EXISTS(SELECT 1 FROM farm.sensor_channel_instances c CROSS JOIN LATERAL(
    SELECT farm.resolve_collection_source(c.gateway_id,1,c.config_revision,c.config_hash,c.technical_asset_id,
     c.channel_id,c.binding_revision,clock_timestamp(),c.metric_code) AS proof) a
    WHERE c.point_id=p.point_id::text AND a.proof->>'resolution_state'='RESOLVED' AND a.proof->>'unit_id'=selected_unit::text));
 RETURN rows;
END $$;
CREATE FUNCTION admin_rpc.measurement_point_create_for_pond(station uuid,selected_unit uuid,name_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;value jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'sensor.create');
 IF item->>'station_id' IS DISTINCT FROM station::text OR item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 value:=admin_rpc.measurement_point_create(station,name_value,trace);
 IF EXISTS(SELECT 1 FROM farm.pond_measurement_points p WHERE p.point_id=(value->>'point_id')::uuid AND p.unit_id<>selected_unit)
  OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.point_id=(value->>'point_id')::uuid AND b.unit_id<>selected_unit
   AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())) THEN
  RAISE EXCEPTION 'HUAI_REASON:POND_POINT_CONFLICT'; END IF;
 INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id)
 VALUES((value->>'point_id')::uuid,(item->>'organization_id')::uuid,selected_unit) ON CONFLICT DO NOTHING;
 RETURN value||jsonb_build_object('unit_id',selected_unit);
END $$;

CREATE FUNCTION admin_rpc.sensor_configuration_get_for_pond(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE assigned jsonb;
BEGIN
 PERFORM admin_rpc.pond_assert_gateway(target,selected_unit,'gateway.read');
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 RETURN admin_rpc.sensor_configuration_get(target)||jsonb_build_object('unit_id',selected_unit,
  'assignment_basis',assigned->>'basis','target_registered_at',assigned->'recorded_at','control_eligible',false);
END $$;
CREATE FUNCTION admin_rpc.sensor_configuration_replay_for_pond(target uuid,selected_unit uuid,key_value text,digest_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.pond_assert_gateway(target,selected_unit,'gateway.update');
 RETURN admin_rpc.sensor_configuration_replay(target,key_value,digest_value);
END $$;

CREATE FUNCTION admin_rpc.sensor_configuration_save_for_pond(target uuid,selected_unit uuid,expected bigint,raw text,
 payload_digest text,key_value text,request_digest text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE item jsonb;result jsonb;plan farm.gateway_pond_targets%ROWTYPE;actor uuid;business uuid;identity jsonb;
DECLARE entry jsonb;ch jsonb;output jsonb;asset farm.physical_sensor_assets%ROWTYPE;ci uuid;channel_ids jsonb;config iot.sensor_configuration_versions%ROWTYPE;
BEGIN
 item:=admin_rpc.pond_assert_gateway(target,selected_unit,'gateway.update');actor:=iam.require_capability('gateway.update');
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 -- 同一个测点不能通过普通采集编辑改到另一口塘。
 FOR entry IN SELECT value FROM jsonb_array_elements(raw::jsonb->'devices') LOOP
  IF NOT EXISTS(SELECT 1 FROM farm.pond_measurement_points p WHERE p.unit_id=selected_unit AND p.point_id::text=entry->>'point_id')
   AND NOT EXISTS(SELECT 1 FROM farm.unit_point_bindings p WHERE p.unit_id=selected_unit AND p.point_id::text=entry->>'point_id'
    AND p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now()))
   AND NOT EXISTS(SELECT 1 FROM farm.sensor_channel_instances c CROSS JOIN LATERAL(
    SELECT farm.resolve_collection_source(c.gateway_id,1,c.config_revision,c.config_hash,c.technical_asset_id,
     c.channel_id,c.binding_revision,clock_timestamp(),c.metric_code) AS proof) a
    WHERE c.gateway_id=target AND c.point_id=entry->>'point_id' AND a.proof->>'resolution_state'='RESOLVED'
     AND a.proof->>'unit_id'=selected_unit::text) THEN RAISE EXCEPTION 'HUAI_REASON:POND_POINT_CONFLICT'; END IF;
 END LOOP;
 result:=admin_rpc.sensor_configuration_save(target,expected,raw,payload_digest,key_value,request_digest,trace);
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=target AND revision=(result->>'revision')::bigint;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=target;
 IF plan.target_id IS NOT NULL AND NOT coalesce((result->>'replayed')::boolean,false) AND NOT coalesce((result->>'noop')::boolean,false) THEN
  business:=(item->>'business_user_id')::uuid;
  IF business IS NULL THEN
   PERFORM set_config('farm.admin_id',actor::text,true),set_config('farm.organization_id',item->>'organization_id',true);
   identity:=farm.ensure_current_admin_actor();business:=(identity->>'user_id')::uuid;
   IF business IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:POND_BUSINESS_IDENTITY_REQUIRED'; END IF;
  END IF;
  FOR entry IN SELECT value FROM jsonb_array_elements(config.canonical_payload::jsonb->'devices') LOOP
   SELECT * INTO asset FROM farm.physical_sensor_assets WHERE origin_gateway_id=target AND origin_technical_asset_id=entry->>'asset_id';
   -- 已有真实安装历史的实物由原collection链维护，绝不再造计划安装。
   IF asset.physical_asset_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM farm.sensor_config_pond_targets p
    WHERE p.gateway_id=target AND p.technical_asset_id=entry->>'asset_id') THEN CONTINUE; END IF;
   IF asset.physical_asset_id IS NULL THEN
    INSERT INTO farm.physical_sensor_assets(organization_id,name,origin_gateway_id,origin_config_revision,origin_technical_asset_id,registered_by)
    VALUES((item->>'organization_id')::uuid,entry->>'asset_id',target,config.revision,entry->>'asset_id',business) RETURNING * INTO asset;
   END IF;
   channel_ids:='[]';
   FOR ch IN SELECT value FROM jsonb_array_elements(entry->'channels') LOOP
    SELECT value INTO output FROM jsonb_array_elements(entry#>'{template,outputs}') WHERE value->>'channel_key'=ch->>'channel_key';
    INSERT INTO farm.sensor_channel_instances(organization_id,physical_asset_id,gateway_id,technical_asset_id,point_id,
     channel_id,binding_revision,config_revision,config_hash,metric_code,channel_key,unit,semantic,technical_created_by,creation_basis,target_plan_id)
    VALUES((item->>'organization_id')::uuid,asset.physical_asset_id,target,entry->>'asset_id',entry->>'point_id',
     ch->>'channel_id',(ch->>'binding_revision')::bigint,config.revision,config.payload_hash,(output->>'metric_code')::integer,
     ch->>'channel_key',output->>'unit',farm.collection_channel_semantic(config.canonical_payload::jsonb,entry->>'asset_id',ch->>'channel_id'),
     actor,'TARGET_PLAN',plan.target_id) RETURNING channel_instance_id INTO ci;
    channel_ids:=channel_ids||jsonb_build_array(ci::text);
   END LOOP;
   INSERT INTO farm.sensor_config_pond_targets(target_id,organization_id,gateway_id,technical_asset_id,physical_asset_id,
    config_revision,config_hash,point_id,channel_instance_ids)
   VALUES(plan.target_id,(item->>'organization_id')::uuid,target,entry->>'asset_id',asset.physical_asset_id,
    config.revision,config.payload_hash,entry->>'point_id',channel_ids);
  END LOOP;
 END IF;
 RETURN result||jsonb_build_object('unit_id',selected_unit,'assignment_basis',coalesce(plan.basis,'ACTUAL_DEPLOYMENT'),
  'target_registered_at',plan.recorded_at,'control_eligible',false);
END $$;
GRANT EXECUTE ON FUNCTION farm.ensure_current_admin_actor() TO huahai_admin_data_rpc_owner;
GRANT SELECT ON farm.unit_point_bindings TO huahai_admin_data_rpc_owner;
CREATE POLICY pond_admin_point_bindings ON farm.unit_point_bindings FOR SELECT TO huahai_admin_data_rpc_owner USING(true);

CREATE FUNCTION admin_rpc.sensor_report_get_for_pond(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.pond_assert_gateway(target,selected_unit,'gateway.read');
 RETURN admin_rpc.sensor_report_get(target);
END $$;
CREATE FUNCTION admin_rpc.pond_channel_telemetry(selected_unit uuid,target uuid,selected_channel text,
 since_ms bigint,maximum integer,until_ms bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;rows jsonb;old_actor text;old_org text;
BEGIN
 item:=admin_rpc.pond_assert_gateway(target,selected_unit,'telemetry.read');
 old_actor:=current_setting('farm.actor_id',true);old_org:=current_setting('farm.organization_id',true);
 PERFORM set_config('farm.actor_id',coalesce(item->>'business_user_id',''),true),set_config('farm.organization_id',item->>'organization_id',true);
 SELECT coalesce(jsonb_agg(r.frozen||jsonb_build_object('event_id',r.event_id,'received_at',r.received_at,
  'collection_provenance',r.provenance) ORDER BY r.observed_at_ms DESC,r.event_id DESC),'[]') INTO rows
 FROM (SELECT * FROM farm.collection_channel_rows((item->>'station_id')::uuid,selected_unit,since_ms,until_ms,false,
  CASE WHEN selected_channel IS NULL THEN NULL ELSE target END,selected_channel,NULL)
  WHERE frozen->>'gateway_id'=target::text ORDER BY observed_at_ms DESC,event_id DESC LIMIT maximum) r;
 PERFORM set_config('farm.actor_id',coalesce(old_actor,''),true),set_config('farm.organization_id',coalesce(old_org,''),true);
 RETURN rows;
END $$;

DO $$ DECLARE signature text; BEGIN
 FOREACH signature IN ARRAY ARRAY[
 'measurement_points_for_pond(uuid,uuid)','measurement_point_create_for_pond(uuid,uuid,text,uuid)',
 'sensor_configuration_get_for_pond(uuid,uuid)','sensor_configuration_replay_for_pond(uuid,uuid,text,text)',
 'sensor_configuration_save_for_pond(uuid,uuid,bigint,text,text,text,text,uuid)',
 'sensor_report_get_for_pond(uuid,uuid)','pond_channel_telemetry(uuid,uuid,text,bigint,integer,bigint)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.'||signature||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.'||signature||' FROM PUBLIC';
  EXECUTE 'GRANT EXECUTE ON FUNCTION admin_rpc.'||signature||' TO huahai_admin_login';
 END LOOP;
END $$;

-- 私有NOLOGIN读桥仍由每个导出的函数显式核验公司、身份与塘范围。
CREATE POLICY pond_business_identity_read ON farm.business_users FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY pond_member_scope_read ON farm.company_memberships FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY pond_member_grants_read ON farm.member_scopes FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY pond_unit_scope_read ON farm.production_units FOR SELECT TO huahai_farm_iot_read_owner USING(true);
-- 已验证IAM身份与农事塘范围求交，不从客户端接收授权结论。
CREATE FUNCTION farm.pond_admin_unit(selected_unit uuid,actor uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iam,iot AS $$
DECLARE item farm.production_units%ROWTYPE;business uuid;global_scope boolean;
BEGIN
 SELECT u.* INTO item FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id)
 JOIN iot.organizations o USING(organization_id)
 WHERE u.unit_id=selected_unit AND u.unit_type='POND' AND s.status='ACTIVE' AND o.status='ACTIVE';
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT b.user_id INTO business FROM farm.business_users b WHERE b.linked_admin_user_id=actor AND b.status='ACTIVE';
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
  OR iam.company_permission_owner_active(actor,item.organization_id) INTO global_scope;
 IF NOT global_scope AND NOT EXISTS(
  SELECT 1 FROM farm.company_memberships m WHERE m.user_id=business AND m.organization_id=item.organization_id
   AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
    WHERE s.organization_id=m.organization_id AND s.membership_id=m.membership_id
     AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
     AND (s.unit_id=item.unit_id OR s.station_id=item.station_id OR s.group_id=item.group_id)))) THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('unit_id',item.unit_id,'station_id',item.station_id,'organization_id',item.organization_id,
  'code',item.code,'name',item.name,'status',item.status,'business_user_id',business);
END $$;
GRANT SELECT ON iam.user_roles,iam.roles TO huahai_farm_iot_read_owner;
CREATE POLICY pond_role_read ON iam.user_roles FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY pond_role_catalog_read ON iam.roles FOR SELECT TO huahai_farm_iot_read_owner USING(true);
GRANT EXECUTE ON FUNCTION iam.company_permission_owner_active(uuid,uuid) TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.pond_admin_unit(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_admin_unit(uuid,uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_admin_unit(uuid,uuid) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.require_pond(selected_unit uuid,action text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm AS $$
DECLARE actor uuid;item jsonb;permission_action text;
BEGIN
 IF action IS NULL OR action NOT IN('gateway.read','gateway.create','gateway.update','sensor.read','sensor.create','telemetry.read') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action);item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL OR NOT iam.capability_allows_station((item->>'station_id')::uuid) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 permission_action:=CASE WHEN action IN('gateway.read','sensor.read','telemetry.read') AND EXISTS(
  SELECT 1 FROM iam.request_capabilities cap WHERE cap.backend_pid=pg_backend_pid() AND cap.transaction_id=txid_current()
   AND cap.actor_id=actor AND cap.action='screen.read') THEN 'screen.read' ELSE action END;
 IF NOT iam.function_row_allows(actor,(item->>'organization_id')::uuid,permission_action) THEN
  RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
 RETURN item;
END $$;
ALTER FUNCTION admin_rpc.require_pond(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.require_pond(uuid,text) FROM PUBLIC,huahai_admin_login;

-- 只表示业务读数归属；实际移塘区间优先，历史矛盾不回退到计划。
CREATE FUNCTION farm.collection_pond_assignment(target uuid,observed timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE plan farm.gateway_pond_targets%ROWTYPE;deployed farm.gateway_deployment_periods%ROWTYPE;first_move timestamptz;org uuid;
DECLARE legacy_unit uuid;legacy_from timestamptz;expected_points integer;known_points integer;distinct_units integer;matches integer;
BEGIN
 SELECT s.organization_id INTO org FROM iot.gateways g JOIN iot.stations s USING(station_id) WHERE g.gateway_id=target;
 IF farm.company() IS NOT NULL AND org IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT count(*) INTO matches FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
  ON r.kind='GATEWAY' AND r.id=d.gateway_id AND r.timeline_version=d.version
  WHERE d.gateway_id=target AND d.valid_from<=observed AND (d.valid_until IS NULL OR d.valid_until>observed);
 IF matches>1 THEN RETURN jsonb_build_object('resolution_state','UNPROVEN','reason_code','COLLECTION_PERIOD_CONFLICT',
  'unit_id',NULL,'control_eligible',false); END IF;
 SELECT d.* INTO deployed FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
  ON r.kind='GATEWAY' AND r.id=d.gateway_id AND r.timeline_version=d.version
  WHERE d.gateway_id=target AND d.valid_from<=observed AND (d.valid_until IS NULL OR d.valid_until>observed);
 IF FOUND THEN RETURN to_jsonb(deployed)||jsonb_build_object('basis','ACTUAL_DEPLOYMENT','resolution_state','RESOLVED',
  'effective_from',deployed.valid_from,'effective_until',deployed.valid_until,'control_eligible',false); END IF;
 SELECT min(d.valid_from) INTO first_move FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
  ON r.kind='GATEWAY' AND r.id=d.gateway_id AND r.timeline_version=d.version WHERE d.gateway_id=target;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=target;
 IF plan.target_id IS NULL THEN
  IF first_move IS NOT NULL AND first_move<=observed THEN RETURN NULL; END IF;
  -- 全量求唯一，不能从用户可见子集猜出唯一塘。
  WITH config AS MATERIALIZED(
   SELECT v.canonical_payload::jsonb AS body FROM iot.gateways g JOIN iot.sensor_configuration_state s USING(gateway_id)
   JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=coalesce(s.reported_revision,s.desired_revision)
   WHERE g.gateway_id=target AND v.node_id=g.node_id AND v.station_id=g.station_id
  ), points AS(SELECT DISTINCT d->>'point_id' AS id FROM config CROSS JOIN LATERAL jsonb_array_elements(body->'devices') d),
  bindings AS(SELECT p.id,b.unit_id,b.valid_from FROM points p LEFT JOIN farm.unit_point_bindings b
   ON b.organization_id=org AND b.point_id::text=p.id AND b.valid_from<=observed AND (b.valid_until IS NULL OR b.valid_until>observed))
  SELECT count(DISTINCT id),count(DISTINCT id) FILTER(WHERE unit_id IS NOT NULL),count(DISTINCT unit_id),
   (array_agg(DISTINCT unit_id) FILTER(WHERE unit_id IS NOT NULL))[1],max(valid_from)
  INTO expected_points,known_points,distinct_units,legacy_unit,legacy_from FROM bindings;
  IF expected_points=0 OR expected_points<>known_points OR distinct_units<>1 THEN RETURN NULL; END IF;
  RETURN(SELECT jsonb_build_object('basis','EXPLICIT_POINT_BINDING','organization_id',u.organization_id,
   'station_id',u.station_id,'unit_id',u.unit_id,'effective_from',legacy_from,'effective_until',first_move,
   'resolution_state','RESOLVED','control_eligible',false) FROM farm.production_units u WHERE u.unit_id=legacy_unit AND u.organization_id=org);
 END IF;
 IF observed<plan.recorded_at OR first_move<=observed THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('basis',plan.basis,'target_id',plan.target_id,'organization_id',plan.organization_id,
  'station_id',plan.station_id,'unit_id',plan.unit_id,'recorded_at',plan.recorded_at,'resolution_state','RESOLVED',
  'effective_from',plan.recorded_at,'effective_until',first_move,'control_eligible',false);
END $$;
ALTER FUNCTION farm.collection_pond_assignment(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_pond_assignment(uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_pond_assignment(uuid,timestamptz) TO huahai_farm_runtime,huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.pond_options(station uuid,action text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm AS $$
DECLARE actor uuid;rows jsonb;
BEGIN
 IF action IS NULL OR action NOT IN('gateway.read','sensor.read','telemetry.read') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action);
 IF NOT iam.capability_allows_station(station) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(x.item-'business_user_id' ORDER BY x.item->>'code',x.item->>'unit_id'),'[]') INTO rows
 FROM (SELECT farm.pond_admin_unit(u.unit_id,actor) AS item FROM farm.production_units u
  WHERE u.station_id=station AND u.unit_type='POND') x
 WHERE x.item IS NOT NULL AND iam.function_row_allows(actor,(x.item->>'organization_id')::uuid,action);
 RETURN jsonb_build_object('items',rows,'station_id',station,'has_more',false,'read_only',true);
END $$;
GRANT SELECT ON farm.production_units TO huahai_admin_data_rpc_owner;
CREATE POLICY pond_admin_unit_catalog ON farm.production_units FOR SELECT TO huahai_admin_data_rpc_owner USING(true);
ALTER FUNCTION admin_rpc.pond_options(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_options(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_options(uuid,text) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.pond_gateway_catalog(selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE item jsonb;rows jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.read');
 SELECT coalesce(jsonb_agg(admin_rpc.gateway_json(g)||jsonb_build_object('unit_id',selected_unit,
  'assignment_basis',a.proof->>'basis','target_registered_at',a.proof->'recorded_at',
  'assignment_state',CASE WHEN EXISTS(SELECT 1 FROM farm.collection_channel_rows(
   (item->>'station_id')::uuid,selected_unit,NULL,NULL,true,NULL,NULL,NULL) e
   WHERE e.frozen->>'gateway_id'=g.gateway_id::text) THEN 'HAS_DATA' ELSE 'WAITING_DATA' END,
  'control_eligible',false) ORDER BY g.gateway_code),'[]') INTO rows
 FROM iot.gateways g CROSS JOIN LATERAL(SELECT farm.collection_pond_assignment(g.gateway_id,clock_timestamp()) AS proof) a
 WHERE a.proof->>'station_id'=item->>'station_id' AND a.proof->>'unit_id'=selected_unit::text;
 RETURN jsonb_build_object('items',rows,'unit_id',selected_unit,'read_only',true,'has_more',false);
END $$;
ALTER FUNCTION admin_rpc.pond_gateway_catalog(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_gateway_catalog(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_gateway_catalog(uuid) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.pond_assert_gateway(target uuid,selected_unit uuid,action text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;assigned jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,action);assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 IF assigned IS NULL OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF action IN('gateway.create','gateway.update','sensor.create') AND item->>'status'<>'ACTIVE' THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TARGET_INACTIVE'; END IF;
 RETURN item;
END $$;
ALTER FUNCTION admin_rpc.pond_assert_gateway(uuid,uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_assert_gateway(uuid,uuid,text) FROM PUBLIC,huahai_admin_login;

CREATE FUNCTION admin_rpc.gateway_onboarding_create_for_pond(station uuid,selected_unit uuid,name_value text,
 position_value text,serial_value text,key_hash_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;value jsonb;plan farm.gateway_pond_targets%ROWTYPE;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.create');
 IF item->>'station_id' IS DISTINCT FROM station::text OR item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 value:=admin_rpc.gateway_onboarding_create_pre_pond_084(station,name_value,position_value,serial_value,key_hash_value,trace);
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=(value->>'gateway_id')::uuid;
 IF plan.target_id IS NOT NULL AND plan.unit_id<>selected_unit THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
 IF plan.target_id IS NULL THEN
  INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,onboarding_id)
   VALUES((item->>'organization_id')::uuid,station,selected_unit,(value->>'gateway_id')::uuid,
    iam.require_capability('gateway.create'),(value->>'id')::uuid) RETURNING * INTO plan;
 END IF;
 RETURN value||jsonb_build_object('unit_id',selected_unit,'assignment_basis',plan.basis,'target_registered_at',plan.recorded_at,'control_eligible',false);
END $$;
CREATE FUNCTION admin_rpc.gateway_onboarding_begin_for_pond(target uuid,selected_unit uuid,name_value text,
 position_value text,key_hash_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE assigned jsonb;value jsonb;
BEGIN
 PERFORM admin_rpc.pond_assert_gateway(target,selected_unit,'gateway.update');
 value:=admin_rpc.gateway_onboarding_begin(target,name_value,position_value,key_hash_value,trace);
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 RETURN value||jsonb_build_object('unit_id',selected_unit,'assignment_basis',assigned->>'basis','target_registered_at',assigned->'recorded_at','control_eligible',false);
END $$;
CREATE FUNCTION admin_rpc.gateway_onboarding_list_for_pond(station uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE item jsonb;rows jsonb;
BEGIN
 item:=admin_rpc.require_pond(selected_unit,'gateway.read');
 IF item->>'station_id' IS DISTINCT FROM station::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(v||jsonb_build_object('unit_id',selected_unit,'assignment_basis',a.proof->>'basis',
  'target_registered_at',a.proof->'recorded_at')),'[]') INTO rows
 FROM jsonb_array_elements(admin_rpc.gateway_onboarding_list(station)) v
 CROSS JOIN LATERAL(SELECT farm.collection_pond_assignment((v->>'gateway_id')::uuid,clock_timestamp()) AS proof) a
 WHERE a.proof->>'unit_id'=selected_unit::text;
 RETURN rows;
END $$;
DO $$ DECLARE signature text; BEGIN
 FOREACH signature IN ARRAY ARRAY[
 'gateway_onboarding_create_for_pond(uuid,uuid,text,text,text,text,uuid)',
 'gateway_onboarding_begin_for_pond(uuid,uuid,text,text,text,uuid)',
 'gateway_onboarding_list_for_pond(uuid,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.'||signature||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.'||signature||' FROM PUBLIC';
  EXECUTE 'GRANT EXECUTE ON FUNCTION admin_rpc.'||signature||' TO huahai_admin_login';
 END LOOP;
END $$;

CREATE OR REPLACE FUNCTION farm.collection_ci_creator_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.creation_basis IN('CONFIG_SAVE','TARGET_PLAN') AND current_user<>'huahai_admin_data_rpc_owner' THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TRUSTED_CONFIGURATION_REQUIRED'; END IF;
 RETURN NEW;
END $$;

ALTER FUNCTION farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer)
 RENAME TO resolve_collection_source_pre_pond_084;
REVOKE ALL ON FUNCTION farm.resolve_collection_source_pre_pond_084(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer)
 FROM PUBLIC,huahai_farm_runtime,huahai_admin_login,huahai_worker,huahai_mqtt,huahai_admin_data_rpc_owner,
 huahai_channel_read_rpc_owner,huahai_farm_water_read_owner;
CREATE FUNCTION farm.resolve_collection_source(p_gateway uuid,p_epoch bigint,p_revision bigint,p_config_digest text,
 p_asset_ref text,p_channel_ref text,p_binding bigint,p_observed timestamptz,p_metric integer DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE prior jsonb;assigned jsonb;binding farm.sensor_config_pond_targets%ROWTYPE;
DECLARE installation farm.sensor_installation_periods%ROWTYPE;ci farm.sensor_channel_instances%ROWTYPE;
DECLARE config iot.sensor_configuration_versions%ROWTYPE;first_install timestamptz;first_plan timestamptz;
DECLARE device jsonb;channel jsonb;output jsonb;ending timestamptz;matches integer;
BEGIN
 prior:=farm.resolve_collection_source_pre_pond_084(p_gateway,p_epoch,p_revision,p_config_digest,
  p_asset_ref,p_channel_ref,p_binding,p_observed,p_metric);
 SELECT count(*) INTO matches FROM farm.gateway_deployment_periods d JOIN farm.collection_resources r
  ON r.kind='GATEWAY' AND r.id=d.gateway_id AND r.timeline_version=d.version
  WHERE d.gateway_id=p_gateway AND d.valid_from<=p_observed AND (d.valid_until IS NULL OR d.valid_until>p_observed);
 IF matches>1 THEN RETURN prior||jsonb_build_object('resolution_state','UNPROVEN','reason_code','COLLECTION_PERIOD_CONFLICT',
  'unit_id',NULL,'business_station_id',NULL,'is_current',false); END IF;
 SELECT * INTO ci FROM farm.sensor_channel_instances WHERE gateway_id=p_gateway AND channel_id=p_channel_ref
  AND binding_revision=p_binding AND config_revision<=p_revision ORDER BY config_revision DESC LIMIT 1;
 SELECT count(*) INTO matches FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
  ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
  WHERE p.physical_asset_id=ci.physical_asset_id AND p.valid_from<=p_observed AND (p.valid_until IS NULL OR p.valid_until>p_observed);
 IF matches>1 THEN RETURN prior||jsonb_build_object('resolution_state','UNPROVEN','reason_code','COLLECTION_PERIOD_CONFLICT',
  'unit_id',NULL,'business_station_id',NULL,'is_current',false); END IF;
 IF prior->>'resolution_state'='RESOLVED' THEN RETURN prior||jsonb_build_object('basis','ACTUAL_DEPLOYMENT'); END IF;
 IF prior->>'reason_code' IN('COLLECTION_SOURCE_TIMELINE_CONFLICT','COLLECTION_CONFIG_UNPROVEN','COLLECTION_CHANNEL_UNPROVEN') THEN RETURN prior; END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.gateway_pond_targets WHERE gateway_id=p_gateway) THEN RETURN prior; END IF;
 prior:=prior||jsonb_build_object('managed',true,'control_eligible',false);
 assigned:=farm.collection_pond_assignment(p_gateway,p_observed);
 IF assigned IS NULL OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED' THEN RETURN prior||jsonb_build_object('reason_code','COLLECTION_PLAN_TIME_UNPROVEN'); END IF;
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=p_gateway AND revision=p_revision;
 SELECT * INTO ci FROM farm.sensor_channel_instances WHERE gateway_id=p_gateway AND channel_id=p_channel_ref
  AND binding_revision=p_binding AND config_revision<=p_revision ORDER BY config_revision DESC LIMIT 1;
 IF p_observed IS NULL OR p_epoch IS NULL OR p_epoch<1 OR config.gateway_id IS NULL
  OR config.payload_hash IS DISTINCT FROM p_config_digest OR p_observed<config.created_at OR ci.channel_instance_id IS NULL THEN
  RETURN prior||jsonb_build_object('reason_code','COLLECTION_CONFIG_UNPROVEN'); END IF;
 SELECT value INTO device FROM jsonb_array_elements(config.canonical_payload::jsonb->'devices') WHERE value->>'asset_id'=p_asset_ref;
 SELECT value INTO channel FROM jsonb_array_elements(device->'channels') WHERE value->>'channel_id'=p_channel_ref
  AND (value->>'binding_revision')::bigint=p_binding;
 SELECT value INTO output FROM jsonb_array_elements(device#>'{template,outputs}') WHERE value->>'channel_key'=channel->>'channel_key';
 IF device IS NULL OR channel IS NULL OR output IS NULL OR ci.technical_asset_id IS DISTINCT FROM p_asset_ref
  OR ci.point_id IS DISTINCT FROM device->>'point_id' OR ci.metric_code IS DISTINCT FROM (output->>'metric_code')::int
  OR ci.channel_key IS DISTINCT FROM channel->>'channel_key' OR (p_metric IS NOT NULL AND ci.metric_code<>p_metric)
  OR ci.semantic IS DISTINCT FROM farm.collection_channel_semantic(config.canonical_payload::jsonb,p_asset_ref,p_channel_ref)
  OR ci.config_hash IS NOT NULL AND NOT EXISTS(SELECT 1 FROM iot.sensor_configuration_versions v
   WHERE v.gateway_id=ci.gateway_id AND v.revision=ci.config_revision AND v.payload_hash=ci.config_hash) THEN
  RETURN prior||jsonb_build_object('reason_code','COLLECTION_CHANNEL_UNPROVEN'); END IF;
 SELECT p.* INTO installation FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
  ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
  WHERE p.physical_asset_id=ci.physical_asset_id AND p.valid_from<=p_observed AND (p.valid_until IS NULL OR p.valid_until>p_observed);
 IF installation.period_id IS NOT NULL THEN
  IF installation.resolution_state='UNPROVEN' THEN RETURN prior||jsonb_build_object('reason_code','COLLECTION_SOURCE_TIMELINE_CONFLICT',
   'discrepancy_codes',installation.discrepancy_codes,'related_change_ids',installation.related_change_ids); END IF;
  IF installation.gateway_id<>p_gateway OR installation.technical_asset_id<>p_asset_ref
   OR NOT(installation.channel_instance_ids @> jsonb_build_array(ci.channel_instance_id::text)
    OR farm.collection_same_installation_basis(ci.installation_basis_change_id,installation.basis_change_id)) THEN RETURN prior; END IF;
  first_plan:=installation.valid_from;ending:=installation.valid_until;
 ELSE
  SELECT min(p.valid_from) INTO first_install FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
   ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version WHERE p.physical_asset_id=ci.physical_asset_id;
  IF first_install<=p_observed THEN RETURN prior; END IF;
  SELECT * INTO binding FROM farm.sensor_config_pond_targets WHERE gateway_id=p_gateway AND technical_asset_id=p_asset_ref
   AND config_revision=p_revision AND physical_asset_id=ci.physical_asset_id AND config_hash=p_config_digest;
  IF binding.target_id IS NULL OR NOT binding.channel_instance_ids @> jsonb_build_array(ci.channel_instance_id::text)
   OR p_observed<binding.recorded_at THEN RETURN prior||jsonb_build_object('reason_code','COLLECTION_PLAN_TIME_UNPROVEN'); END IF;
  SELECT min(p.recorded_at) INTO first_plan FROM farm.sensor_config_pond_targets p
   WHERE p.physical_asset_id=ci.physical_asset_id AND p.gateway_id=p_gateway AND p.target_id=binding.target_id;
  ending:=first_install;
 END IF;
 RETURN prior||jsonb_build_object('resolution_state','RESOLVED','reason_code','COLLECTION_TARGET_PLAN_PROVEN',
  'basis',CASE WHEN installation.period_id IS NULL OR assigned->>'basis'<>'ACTUAL_DEPLOYMENT' THEN 'REGISTERED_PLAN' ELSE 'ACTUAL_DEPLOYMENT' END,
  'assignment_basis',assigned->>'basis','target_id',assigned->'target_id','target_registered_at',assigned->'recorded_at',
  'technical_asset_id',p_asset_ref,'point_id',ci.point_id,'channel_id',p_channel_ref,'binding_revision',p_binding,
  'metric_code',ci.metric_code,'config_revision',p_revision,'config_hash',p_config_digest,
  'config_target',CASE WHEN binding.target_id IS NULL THEN NULL ELSE jsonb_build_object('target_id',binding.target_id,
   'gateway_id',binding.gateway_id,'technical_asset_id',binding.technical_asset_id,'physical_asset_id',binding.physical_asset_id,
   'config_revision',binding.config_revision,'config_hash',binding.config_hash,'point_id',binding.point_id,
   'recorded_at',binding.recorded_at,'channel_instance_ids',binding.channel_instance_ids) END,
  'deployment_period_id',assigned->'period_id','deployment_version',assigned->'version',
  'business_station_id',assigned->'station_id','unit_id',assigned->'unit_id','physical_asset_id',ci.physical_asset_id,
  'channel_instance_id',ci.channel_instance_id,'installation_period_id',installation.period_id,
  'installation_version',installation.version,'effective_from',greatest(first_plan,(assigned->>'effective_from')::timestamptz),
  'effective_until',least(ending,(assigned->>'effective_until')::timestamptz),
  'is_current',p_observed>=first_plan AND (ending IS NULL OR now()<ending)
   AND (assigned->>'effective_until' IS NULL OR now()<(assigned->>'effective_until')::timestamptz),
  'control_eligible',false);
END $$;
ALTER FUNCTION farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer)
 TO huahai_farm_runtime,huahai_mqtt,huahai_worker,huahai_admin_data_rpc_owner,huahai_channel_read_rpc_owner,huahai_farm_water_read_owner;
ALTER FUNCTION farm.collection_managed(uuid,text,text) RENAME TO collection_managed_pre_pond_084;
REVOKE ALL ON FUNCTION farm.collection_managed_pre_pond_084(uuid,text,text) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime,
 huahai_admin_data_rpc_owner,huahai_channel_read_rpc_owner,huahai_farm_water_read_owner;
CREATE FUNCTION farm.collection_managed(gateway uuid,asset text DEFAULT NULL,point text DEFAULT NULL) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT farm.collection_managed_pre_pond_084(gateway,asset,point)
  OR EXISTS(SELECT 1 FROM farm.gateway_pond_targets p WHERE p.gateway_id=gateway)
$$;
ALTER FUNCTION farm.collection_managed(uuid,text,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_managed(uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_managed(uuid,text,text) TO huahai_admin_data_rpc_owner,huahai_channel_read_rpc_owner,huahai_farm_water_read_owner;

-- 归属候选沿同一业务投影；仍保留公司先物化及逐通道配置证据。
CREATE OR REPLACE FUNCTION farm.collection_channel_rows(target uuid,selected_unit uuid,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,selected_metric integer DEFAULT NULL)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH eligible AS MATERIALIZED (
  SELECT e.*,g.node_id AS current_node,g.station_id AS current_technical_station,g.auth_status,g.gateway_code,
   to_jsonb(g)->>'display_name' AS gateway_name,v.node_id AS archived_node,v.station_id AS archived_station,
   v.payload_hash AS archived_payload_hash,v.revision,cs.reported_revision,cs.reported_hash,d,c,o
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
  JOIN iot.stations current_technical ON current_technical.station_id=g.station_id
   AND current_technical.organization_id=business.organization_id
  JOIN iot.organizations org ON org.organization_id=business.organization_id AND org.status='ACTIVE'
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL AND business.status='ACTIVE'
  AND (business.organization_id=farm.company() OR (farm.company() IS NULL
   AND session_user<>'huahai_farm_runtime'
   AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime'))
   AND farm.collection_managed(e.gateway_id,d->>'asset_id')
   AND farm.collection_pond_assignment(e.gateway_id,to_timestamp(e.observed_at_ms/1000.0))->>'station_id'=target::text
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (NOT latest_only OR g.auth_status='ACTIVE' AND g.node_id=v.node_id AND g.station_id=v.station_id
    AND cs.reported_revision=v.revision AND cs.reported_hash=v.payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), candidates AS MATERIALIZED (
  SELECT e.*,farm.resolve_collection_source(e.gateway_id,
   CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
   e.revision,e.archived_payload_hash::text,e.d->>'asset_id',e.c->>'channel_id',(e.c->>'binding_revision')::bigint,
   to_timestamp(e.observed_at_ms/1000.0),(e.o->>'metric_code')::integer) AS attribution
  FROM eligible e
 ), resolved AS (
  SELECT * FROM candidates WHERE attribution->>'managed'='true'
   AND attribution->>'resolution_state'='RESOLVED' AND attribution->>'business_station_id'=target::text
   AND (selected_unit IS NULL OR attribution->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR attribution->>'is_current'='true' AND auth_status='ACTIVE'
    AND current_node=archived_node AND current_technical_station=archived_station
    AND reported_revision=revision AND reported_hash=archived_payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
 ), chosen AS (
  SELECT * FROM resolved r WHERE NOT latest_only OR NOT EXISTS(SELECT 1 FROM resolved n
   WHERE n.gateway_id=r.gateway_id AND n.c->>'channel_id'=r.c->>'channel_id'
    AND (n.observed_at_ms,n.event_id)>(r.observed_at_ms,r.event_id))
 )
 SELECT r.event_id,r.observed_at_ms,r.received_at,
  jsonb_build_object('gateway_id',r.gateway_id,'node_id',r.archived_node,
   'station_id',target,'technical_station_id',r.archived_station,
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','channel_id',r.c->>'channel_id',
   'channel_key',r.c->>'channel_key','metric_code',(r.o->>'metric_code')::integer,'unit',r.o->>'unit',
   'config_epoch',r.frozen->'config_epoch','config_revision',r.revision,
   'binding_revision',(r.c->>'binding_revision')::bigint,'value',r.frozen->'value',
   'quality',r.frozen->'quality','source_type',r.frozen->'source_type',
   'calibration_state',r.frozen->'calibration_state','control_eligible',CASE WHEN r.attribution->>'basis'='ACTUAL_DEPLOYMENT' THEN r.frozen->'control_eligible' ELSE 'false'::jsonb END,
   'interval_seconds',r.frozen->'interval_seconds','observed_at_ms',r.observed_at_ms),r.attribution,
  jsonb_build_object('gateway_id',r.gateway_id,'gateway_code',r.gateway_code,
   'gateway_name',coalesce(r.gateway_name,r.gateway_code),'channel_id',r.c->>'channel_id',
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','bus_id',r.d->>'bus_id',
   'modbus_address',(r.d->>'modbus_address')::integer,'metric_code',(r.o->>'metric_code')::integer,
   'unit',r.o->>'unit','config_revision',r.revision,'binding_revision',(r.c->>'binding_revision')::bigint,
   'collection_provenance',r.attribution)
 FROM chosen r
$$;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) SET jit=off;


CREATE OR REPLACE FUNCTION farm.collection_revision_for(target uuid) RETURNS bigint
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime' OR current_setting('role',true)='huahai_farm_runtime')
  AND target IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN (SELECT coalesce(max(attribution_revision),0) FROM farm.collection_changes WHERE organization_id=target)
  +(SELECT count(*) FROM farm.sensor_channel_instances WHERE organization_id=target)
  +(SELECT count(*) FROM farm.gateway_pond_targets WHERE organization_id=target)
  +(SELECT count(*) FROM farm.sensor_config_pond_targets WHERE organization_id=target);
END $$;

CREATE FUNCTION farm.collection_initial_binding(kind text,identifier uuid,at_time timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE assigned jsonb;binding farm.sensor_config_pond_targets%ROWTYPE;last_time timestamptz;
BEGIN
 IF kind='GATEWAY' THEN
  assigned:=farm.collection_pond_assignment(identifier,at_time);
  IF assigned IS NULL OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED' OR assigned->>'basis' NOT IN('REGISTERED_PLAN','LEGACY_CONFIRMED','EXPLICIT_POINT_BINDING') THEN RETURN NULL; END IF;
  RETURN assigned||jsonb_build_object('gateway_id',identifier,'valid_from',assigned->'effective_from',
   'valid_until',assigned->'effective_until','basis_change_id',NULL,'assignment_basis',assigned->>'basis');
 END IF;
 IF kind<>'SENSOR' THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT p.* INTO binding FROM farm.sensor_config_pond_targets p WHERE p.physical_asset_id=identifier
  AND p.recorded_at<=at_time ORDER BY p.config_revision DESC LIMIT 1;
 IF binding.target_id IS NULL THEN RETURN NULL; END IF;
 IF farm.company() IS NOT NULL AND binding.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT min(p.valid_from) INTO last_time FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
  ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version WHERE p.physical_asset_id=identifier;
 RETURN(SELECT jsonb_build_object('gateway_id',binding.gateway_id,'technical_asset_id',binding.technical_asset_id,
  'physical_asset_id',identifier,'point_id',binding.point_id,'bus_id',d->>'bus_id','modbus_address',(d->>'modbus_address')::integer,
  'channel_instance_ids',binding.channel_instance_ids,'valid_from',binding.recorded_at,'valid_until',last_time,
  'resolution_state','RESOLVED','discrepancy_codes','[]'::jsonb,'related_change_ids','[]'::jsonb,
  'basis_change_id',NULL,'target_id',binding.target_id,'assignment_basis','REGISTERED_PLAN','config_revision',binding.config_revision)
  FROM iot.sensor_configuration_versions v CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  WHERE v.gateway_id=binding.gateway_id AND v.revision=binding.config_revision AND d->>'asset_id'=binding.technical_asset_id);
END $$;
ALTER FUNCTION farm.collection_initial_binding(text,uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_initial_binding(text,uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_initial_binding(text,uuid,timestamptz) TO huahai_farm_runtime;

ALTER FUNCTION farm.collection_asset_evidence(uuid,timestamptz) RENAME TO collection_asset_evidence_pre_pond_084;
REVOKE ALL ON FUNCTION farm.collection_asset_evidence_pre_pond_084(uuid,timestamptz) FROM PUBLIC,huahai_farm_runtime;
CREATE FUNCTION farm.collection_asset_evidence(target uuid,observed timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE proof jsonb;binding farm.sensor_config_pond_targets%ROWTYPE;
BEGIN
 proof:=farm.collection_asset_evidence_pre_pond_084(target,observed);
 IF proof IS NOT NULL THEN RETURN proof; END IF;
 IF EXISTS(SELECT 1 FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
  ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
  WHERE p.physical_asset_id=target AND p.valid_from<=observed) THEN RETURN NULL; END IF;
 SELECT p.* INTO binding FROM farm.sensor_config_pond_targets p WHERE p.physical_asset_id=target
  AND p.recorded_at<=observed ORDER BY p.config_revision DESC LIMIT 1;
 IF binding.target_id IS NULL THEN RETURN NULL; END IF;
 RETURN farm.collection_gateway_evidence(binding.gateway_id,binding.config_revision);
END $$;
ALTER FUNCTION farm.collection_asset_evidence(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_asset_evidence(uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_asset_evidence(uuid,timestamptz) TO huahai_farm_runtime;

CREATE FUNCTION farm.collection_pond_target(gateway uuid,technical_asset text,at_time timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE asset farm.physical_sensor_assets%ROWTYPE;installed farm.sensor_installation_periods%ROWTYPE;
DECLARE result jsonb;first_move timestamptz;matches integer;
BEGIN
 IF at_time IS NULL THEN RETURN NULL; END IF;
 SELECT * INTO asset FROM farm.physical_sensor_assets WHERE origin_gateway_id=gateway AND origin_technical_asset_id=technical_asset;
 IF asset.physical_asset_id IS NULL THEN
  SELECT count(DISTINCT p.physical_asset_id) INTO matches FROM farm.sensor_installation_periods p
   JOIN farm.collection_resources r ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
   WHERE p.gateway_id=gateway AND p.technical_asset_id=technical_asset AND p.valid_from<=at_time
    AND (p.valid_until IS NULL OR p.valid_until>at_time);
  IF matches>1 THEN RETURN jsonb_build_object('resolution_state','UNPROVEN','reason_code','COLLECTION_SOURCE_TIMELINE_CONFLICT',
   'unit_id',NULL,'control_eligible',false); END IF;
  SELECT a.* INTO asset FROM farm.physical_sensor_assets a JOIN farm.sensor_installation_periods p USING(physical_asset_id)
   JOIN farm.collection_resources r ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
   WHERE p.gateway_id=gateway AND p.technical_asset_id=technical_asset AND p.valid_from<=at_time
    AND (p.valid_until IS NULL OR p.valid_until>at_time);
 END IF;
 IF asset.physical_asset_id IS NOT NULL THEN
  IF farm.company() IS NOT NULL AND asset.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT count(*) INTO matches FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
   ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
   WHERE p.physical_asset_id=asset.physical_asset_id AND p.valid_from<=at_time AND (p.valid_until IS NULL OR p.valid_until>at_time);
  IF matches>1 THEN RETURN jsonb_build_object('resolution_state','UNPROVEN','reason_code','COLLECTION_PERIOD_CONFLICT',
   'unit_id',NULL,'control_eligible',false); END IF;
  SELECT p.* INTO installed FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
   ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
   WHERE p.physical_asset_id=asset.physical_asset_id AND p.valid_from<=at_time AND (p.valid_until IS NULL OR p.valid_until>at_time);
  IF installed.period_id IS NOT NULL THEN
   IF installed.resolution_state='UNPROVEN' THEN RETURN jsonb_build_object('resolution_state','UNPROVEN',
    'reason_code','COLLECTION_SOURCE_TIMELINE_CONFLICT','unit_id',NULL,'control_eligible',false); END IF;
   result:=farm.collection_pond_assignment(installed.gateway_id,at_time);
   RETURN result||jsonb_build_object('physical_asset_id',asset.physical_asset_id,
    'source_gateway_id',gateway,'current_gateway_id',installed.gateway_id);
  END IF;
  SELECT min(p.valid_from) INTO first_move FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
   ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version WHERE p.physical_asset_id=asset.physical_asset_id;
  IF first_move<=at_time THEN RETURN NULL; END IF;
 END IF;
 result:=farm.collection_pond_assignment(gateway,at_time);
 RETURN result||jsonb_build_object('physical_asset_id',asset.physical_asset_id,'source_gateway_id',gateway,'current_gateway_id',gateway);
END $$;
ALTER FUNCTION farm.collection_pond_target(uuid,text,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_pond_target(uuid,text,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_pond_target(uuid,text,timestamptz)
 TO huahai_farm_runtime,huahai_admin_data_rpc_owner,huahai_channel_read_rpc_owner,huahai_farm_water_read_owner;

-- 老目录入口同样按塘收口，不能用已知设备ID绕过页面选塘。
CREATE FUNCTION admin_rpc.pond_can_gateway(target uuid,action text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE assigned jsonb;
BEGIN
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 IF assigned IS NULL THEN RETURN false; END IF;
 BEGIN
  PERFORM admin_rpc.require_pond((assigned->>'unit_id')::uuid,action);
  RETURN true;
 EXCEPTION WHEN raise_exception THEN RETURN false;
 END;
END $$;
ALTER FUNCTION admin_rpc.pond_can_gateway(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_can_gateway(uuid,text) FROM PUBLIC,huahai_admin_login;
ALTER FUNCTION admin_rpc.list_gateways() RENAME TO list_gateways_pre_pond_084;
ALTER FUNCTION admin_rpc.get_gateway(text) RENAME TO get_gateway_pre_pond_084;
ALTER FUNCTION admin_rpc.list_sensors() RENAME TO list_sensors_pre_pond_084;
ALTER FUNCTION admin_rpc.get_sensor(text) RENAME TO get_sensor_pre_pond_084;
CREATE FUNCTION admin_rpc.list_gateways() RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
DECLARE rows jsonb;
BEGIN
 SELECT coalesce(jsonb_agg(v),'[]') INTO rows FROM jsonb_array_elements(admin_rpc.list_gateways_pre_pond_084()) v
 WHERE admin_rpc.pond_can_gateway((v->>'gateway_id')::uuid,'gateway.read');
 RETURN rows;
END $$;
CREATE FUNCTION admin_rpc.get_gateway(identifier text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
DECLARE value jsonb;
BEGIN
 value:=admin_rpc.get_gateway_pre_pond_084(identifier);
 IF value IS NOT NULL AND admin_rpc.pond_can_gateway((value->>'gateway_id')::uuid,'gateway.read') THEN RETURN value; END IF;
 RETURN NULL;
END $$;
CREATE FUNCTION admin_rpc.list_sensors() RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
DECLARE rows jsonb;
BEGIN
 SELECT coalesce(jsonb_agg(v),'[]') INTO rows FROM jsonb_array_elements(admin_rpc.list_sensors_pre_pond_084()) v
 WHERE admin_rpc.pond_can_gateway((v->>'gateway_id')::uuid,'sensor.read');
 RETURN rows;
END $$;
CREATE FUNCTION admin_rpc.get_sensor(identifier text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
DECLARE value jsonb;
BEGIN
 value:=admin_rpc.get_sensor_pre_pond_084(identifier);
 IF value IS NOT NULL AND admin_rpc.pond_can_gateway((value->>'gateway_id')::uuid,'sensor.read') THEN RETURN value; END IF;
 RETURN NULL;
END $$;
DO $$ DECLARE signature text; BEGIN
 FOREACH signature IN ARRAY ARRAY['list_gateways()','get_gateway(text)','list_sensors()','get_sensor(text)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.'||signature||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.'||signature||' FROM PUBLIC';
  EXECUTE 'GRANT EXECUTE ON FUNCTION admin_rpc.'||signature||' TO huahai_admin_login';
 END LOOP;
 FOREACH signature IN ARRAY ARRAY['list_gateways_pre_pond_084()','get_gateway_pre_pond_084(text)',
  'list_sensors_pre_pond_084()','get_sensor_pre_pond_084(text)'] LOOP
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.'||signature||' FROM PUBLIC,huahai_admin_login';
 END LOOP;
END $$;

-- 创建与目标绑定必须走同一个事务；旧直接建档RPC不再产生未分塘设备。
ALTER FUNCTION admin_rpc.gateway_onboarding_create(uuid,text,text,text,text,uuid) RENAME TO gateway_onboarding_create_pre_pond_084;
REVOKE ALL ON FUNCTION admin_rpc.gateway_onboarding_create_pre_pond_084(uuid,text,text,text,text,uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.gateway_onboarding_create(station uuid,name_value text,position_value text,serial_value text,key_hash_value text,trace uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'HUAI_REASON:POND_REQUIRED'; END $$;
ALTER FUNCTION admin_rpc.gateway_onboarding_create(uuid,text,text,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_onboarding_create(uuid,text,text,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_onboarding_create(uuid,text,text,text,text,uuid) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.collection_configuration_guard(target uuid,action text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc,farm AS $$
DECLARE context jsonb;assigned jsonb;
BEGIN
 IF action NOT IN('gateway.update','gateway.read') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 PERFORM iam.require_capability(action);
 context:=farm.collection_configuration_scope_context(target,action='gateway.update');
 IF context->>'managed'='true' THEN PERFORM admin_rpc.collection_plan_scope(context,action); END IF;
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 IF assigned IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_DEPLOYMENT_UNPROVEN'; END IF;
 PERFORM admin_rpc.pond_assert_gateway(target,(assigned->>'unit_id')::uuid,action);
END $$;

ALTER FUNCTION admin_rpc.gateway_onboarding_get(uuid) RENAME TO gateway_onboarding_get_pre_pond_084;
ALTER FUNCTION admin_rpc.gateway_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid) RENAME TO gateway_onboarding_mutate_pre_pond_084;
CREATE FUNCTION admin_rpc.gateway_onboarding_get(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE value jsonb;assigned jsonb;
BEGIN
 value:=admin_rpc.gateway_onboarding_get_pre_pond_084(target);
 assigned:=farm.collection_pond_assignment((value->>'gateway_id')::uuid,clock_timestamp());
 IF assigned IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM admin_rpc.pond_assert_gateway((value->>'gateway_id')::uuid,(assigned->>'unit_id')::uuid,'gateway.read');
 RETURN value||jsonb_build_object('unit_id',assigned->'unit_id','assignment_basis',assigned->>'basis',
  'target_registered_at',assigned->'recorded_at','control_eligible',false);
END $$;
CREATE FUNCTION admin_rpc.gateway_onboarding_mutate(target uuid,expected bigint,operation text,body jsonb,key_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE gateway uuid;assigned jsonb;value jsonb;
BEGIN
 SELECT s.gateway_id INTO gateway FROM iot.gateway_onboardings s WHERE s.id=target;
 assigned:=farm.collection_pond_assignment(gateway,clock_timestamp());
 IF assigned IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM admin_rpc.pond_assert_gateway(gateway,(assigned->>'unit_id')::uuid,'gateway.update');
 value:=admin_rpc.gateway_onboarding_mutate_pre_pond_084(target,expected,operation,body,key_value,trace);
 RETURN value||jsonb_build_object('unit_id',assigned->'unit_id','assignment_basis',assigned->>'basis',
  'target_registered_at',assigned->'recorded_at','control_eligible',false);
END $$;
ALTER FUNCTION admin_rpc.gateway_onboarding_get(uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.gateway_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_onboarding_get(uuid),admin_rpc.gateway_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_onboarding_get(uuid),admin_rpc.gateway_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid) TO huahai_admin_login;
REVOKE ALL ON FUNCTION admin_rpc.gateway_onboarding_get_pre_pond_084(uuid),admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)
 FROM PUBLIC,huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.create_gateway(station_id_value text,gateway_code_value text,node_id_value text,
 serial_no_value text,firmware_version_value text,command_value jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'HUAI_REASON:POND_ONBOARDING_REQUIRED'; END $$;
CREATE OR REPLACE FUNCTION admin_rpc.create_sensor(gateway_id_value text,sensor_code_value text,metric_code_value integer,
 modbus_address_value integer,install_position_value text,command_value jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'HUAI_REASON:POND_ONBOARDING_REQUIRED'; END $$;

-- 旧的采样入口也逐行求塘授权；技术基地权限不会覆盖塘范围。
ALTER FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) RENAME TO channel_telemetry_pre_pond_084;
REVOKE ALL ON FUNCTION admin_rpc.channel_telemetry_pre_pond_084(uuid,text,bigint,integer,bigint) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.channel_telemetry(target uuid,selected_channel text DEFAULT NULL,since_ms bigint DEFAULT NULL,
 maximum integer DEFAULT 200,until_ms bigint DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE assigned jsonb;
BEGIN
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 IF assigned IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN admin_rpc.pond_channel_telemetry((assigned->>'unit_id')::uuid,target,selected_channel,since_ms,maximum,until_ms);
END $$;
ALTER FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) TO huahai_admin_login;

CREATE FUNCTION farm.pond_gateway_binding_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF NEW.station_id IS DISTINCT FROM OLD.station_id AND (EXISTS(SELECT 1 FROM farm.gateway_pond_targets WHERE gateway_id=OLD.gateway_id)
  OR EXISTS(SELECT 1 FROM farm.gateway_deployment_periods WHERE gateway_id=OLD.gateway_id)) THEN
  RAISE EXCEPTION 'HUAI_REASON:GATEWAY_MOVE_REQUIRES_MIGRATION'; END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION farm.pond_gateway_binding_guard() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_gateway_binding_guard() FROM PUBLIC;
CREATE TRIGGER pond_gateway_binding BEFORE UPDATE OF station_id ON iot.gateways
 FOR EACH ROW EXECUTE FUNCTION farm.pond_gateway_binding_guard();
CREATE FUNCTION farm.pond_legacy_sensor_binding_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.gateway_id IS DISTINCT FROM OLD.gateway_id THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_MOVE_REQUIRED'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION farm.pond_legacy_sensor_binding_guard() FROM PUBLIC;
CREATE TRIGGER pond_legacy_sensor_binding BEFORE UPDATE OF gateway_id ON iot.sensors
 FOR EACH ROW EXECUTE FUNCTION farm.pond_legacy_sensor_binding_guard();
COMMIT;
