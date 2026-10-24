-- 辅助设备操作沿原认证、功能、MFA、CSRF和执行资格；只追加塘上下文。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.pond_operation_targets (
 operation_kind text NOT NULL CHECK(operation_kind IN('MQTT_REQUEST','APP_DEPLOYMENT','DIAGNOSTIC','ADDRESS')),
 operation_id uuid NOT NULL,organization_id uuid NOT NULL,unit_id uuid NOT NULL,
 gateway_id uuid NOT NULL REFERENCES iot.gateways,recorded_by uuid NOT NULL REFERENCES iam.admin_users,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),PRIMARY KEY(operation_kind,operation_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
ALTER TABLE farm.pond_operation_targets ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.pond_operation_targets FORCE ROW LEVEL SECURITY;
REVOKE ALL ON farm.pond_operation_targets FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT SELECT,INSERT ON farm.pond_operation_targets TO huahai_admin_data_rpc_owner;
CREATE POLICY pond_operation_private ON farm.pond_operation_targets TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(true);
CREATE TRIGGER pond_operation_immutable BEFORE UPDATE OR DELETE ON farm.pond_operation_targets
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

CREATE FUNCTION admin_rpc.pond_request_guard(selected_unit uuid,resource_kind text,identifier text,action_value text,writing boolean,expected_actor uuid DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE actor uuid;item jsonb;assigned jsonb;gateway uuid;operation farm.pond_operation_targets%ROWTYPE;
BEGIN
 actor:=iam.require_capability(action_value);
 IF expected_actor IS NOT NULL AND actor<>expected_actor THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REQUIRED'; END IF;
 item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL OR NOT iam.capability_allows_station((item->>'station_id')::uuid) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF writing THEN
  IF item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TARGET_INACTIVE'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 END IF;
 IF resource_kind='STATION' THEN
  IF identifier IS DISTINCT FROM item->>'station_id' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF resource_kind='GATEWAY' THEN
  SELECT g.gateway_id INTO gateway FROM iot.gateways g WHERE g.gateway_id::text=identifier OR g.gateway_code=identifier;
 ELSIF resource_kind IN('MQTT_REQUEST','APP_DEPLOYMENT','DIAGNOSTIC','ADDRESS') THEN
  SELECT * INTO operation FROM farm.pond_operation_targets p
   WHERE p.operation_kind=resource_kind AND p.operation_id::text=identifier;
  IF operation.operation_id IS NULL OR operation.unit_id<>selected_unit THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  gateway:=operation.gateway_id;
 ELSE RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF resource_kind<>'STATION' THEN
  assigned:=farm.collection_pond_assignment(gateway,clock_timestamp());
  IF assigned IS NULL OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
   OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text
   OR assigned->>'organization_id' IS DISTINCT FROM item->>'organization_id' THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 END IF;
 PERFORM set_config('farm.request_unit_id',selected_unit::text,true),
  set_config('farm.request_admin_id',actor::text,true),
  set_config('farm.request_gateway_id',coalesce(gateway::text,''),true);
 RETURN item||jsonb_build_object('gateway_id',gateway);
END $$;
ALTER FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_request_guard(uuid,text,text,text,boolean,uuid) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.pond_record_operation(selected_unit uuid,kind text,identifier uuid,target_gateway uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE actor uuid;item jsonb;gateway uuid;job_actor uuid;job_created timestamptz;assigned jsonb;old farm.pond_operation_targets%ROWTYPE;
BEGIN
 SELECT cap.actor_id INTO actor FROM iam.request_capabilities cap WHERE cap.backend_pid=pg_backend_pid()
  AND cap.transaction_id=txid_current() AND cap.actor_id::text=current_setting('farm.request_admin_id',true) LIMIT 1;
 IF actor IS NULL OR selected_unit::text IS DISTINCT FROM current_setting('farm.request_unit_id',true) THEN
  RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED'; END IF;
 item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL OR item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO old FROM farm.pond_operation_targets WHERE operation_kind=kind AND operation_id=identifier;
 IF old.operation_id IS NOT NULL THEN
  IF old.unit_id<>selected_unit OR old.gateway_id<>target_gateway THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  RETURN;
 END IF;
 IF kind='MQTT_REQUEST' THEN
  SELECT q.gateway_id,q.actor_id,q.created_at INTO gateway,job_actor,job_created FROM iot.mqtt_admin_requests q WHERE q.id=identifier;
 ELSIF kind='APP_DEPLOYMENT' THEN
  SELECT d.gateway_id,w.actor_id,d.created_at INTO gateway,job_actor,job_created FROM iot.sensor_app_deployments d
   JOIN iot.sensor_app_deployment_writes w ON w.result->>'deployment_id'=d.deployment_id::text
   WHERE d.deployment_id=identifier AND w.actor_id=actor LIMIT 1;
 ELSIF kind='DIAGNOSTIC' THEN
  SELECT d.gateway_id,d.requested_by,d.created_at INTO gateway,job_actor,job_created FROM iot.sensor_diagnostic_reads d WHERE d.request_id=identifier;
 ELSIF kind='ADDRESS' THEN
  SELECT d.gateway_id,d.requested_by,d.created_at INTO gateway,job_actor,job_created FROM iot.sensor_address_changes d WHERE d.request_id=identifier;
 ELSE RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 assigned:=farm.collection_pond_assignment(gateway,job_created);
 IF gateway IS NULL OR gateway IS DISTINCT FROM target_gateway OR job_actor IS DISTINCT FROM actor
  OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED' OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 INSERT INTO farm.pond_operation_targets(operation_kind,operation_id,organization_id,unit_id,gateway_id,recorded_by)
 VALUES(kind,identifier,(item->>'organization_id')::uuid,selected_unit,gateway,actor);
END $$;
ALTER FUNCTION admin_rpc.pond_record_operation(uuid,text,uuid,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_record_operation(uuid,text,uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.pond_record_operation(uuid,text,uuid,uuid) TO huahai_admin_login;

-- 按基地保存的聚合入口也必须在服务端缩小到已选塘。
ALTER FUNCTION admin_rpc.mqtt_station(uuid) RENAME TO mqtt_station_pre_pond_088;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station_pre_pond_088(uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.mqtt_station(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam AS $$
DECLARE selected_unit uuid;item jsonb;value jsonb;identities jsonb;requests jsonb;
BEGIN
 selected_unit:=nullif(current_setting('farm.request_unit_id',true),'')::uuid;
 IF selected_unit IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:POND_REQUIRED'; END IF;
 item:=admin_rpc.pond_request_guard(selected_unit,'STATION',target::text,'gateway.read',false);
 value:=admin_rpc.mqtt_station_pre_pond_088(target);
 SELECT coalesce(jsonb_agg(v),'[]') INTO identities FROM jsonb_array_elements(coalesce(value->'identities','[]')) v
 CROSS JOIN LATERAL(SELECT farm.collection_pond_assignment((v->>'gateway_id')::uuid,clock_timestamp()) AS proof) a
 WHERE a.proof->>'resolution_state'='RESOLVED' AND a.proof->>'unit_id'=selected_unit::text;
 SELECT coalesce(jsonb_agg(v),'[]') INTO requests FROM jsonb_array_elements(coalesce(value->'requests','[]')) v
 JOIN farm.pond_operation_targets p ON p.operation_kind='MQTT_REQUEST' AND p.operation_id::text=v->>'id'
 WHERE p.unit_id=selected_unit AND p.gateway_id::text=v->>'gateway_id';
 RETURN value||jsonb_build_object('identities',identities,'requests',requests,'unit_id',selected_unit);
END $$;
ALTER FUNCTION admin_rpc.mqtt_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_station(uuid) TO huahai_admin_login;

-- 同一声明器用于新配置及显式legacy清单；不创建采集配置版本或安装事件。
CREATE FUNCTION admin_rpc.pond_declare_configuration(target uuid,selected_unit uuid,revision_value bigint,
 actor uuid,registered_at timestamptz) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE item jsonb;plan farm.gateway_pond_targets%ROWTYPE;config iot.sensor_configuration_versions%ROWTYPE;
DECLARE business uuid;identity jsonb;entry jsonb;ch jsonb;output jsonb;asset farm.physical_sensor_assets%ROWTYPE;
DECLARE ci farm.sensor_channel_instances%ROWTYPE;ids jsonb;added integer:=0;channel_count integer:=0;
BEGIN
 item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL OR registered_at IS NULL OR registered_at>clock_timestamp() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=target AND unit_id=selected_unit;
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=target AND revision=revision_value;
 IF plan.target_id IS NULL OR config.gateway_id IS NULL OR config.created_at>registered_at
  OR plan.organization_id IS DISTINCT FROM (item->>'organization_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIG_UNPROVEN'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 business:=(item->>'business_user_id')::uuid;
 IF business IS NULL THEN
  PERFORM set_config('farm.admin_id',actor::text,true),set_config('farm.organization_id',item->>'organization_id',true);
  identity:=farm.ensure_current_admin_actor();business:=(identity->>'user_id')::uuid;
  IF business IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:POND_BUSINESS_IDENTITY_REQUIRED'; END IF;
 END IF;
 FOR entry IN SELECT value FROM jsonb_array_elements(config.canonical_payload::jsonb->'devices') LOOP
  SELECT * INTO asset FROM farm.physical_sensor_assets WHERE origin_gateway_id=target AND origin_technical_asset_id=entry->>'asset_id';
  IF asset.physical_asset_id IS NOT NULL AND EXISTS(SELECT 1 FROM farm.sensor_installation_periods p
   WHERE p.physical_asset_id=asset.physical_asset_id) THEN CONTINUE; END IF;
  IF EXISTS(SELECT 1 FROM farm.pond_measurement_points p WHERE p.point_id::text=entry->>'point_id' AND p.unit_id<>selected_unit)
   OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.point_id::text=entry->>'point_id' AND b.unit_id<>selected_unit
    AND b.valid_from<=registered_at AND (b.valid_until IS NULL OR b.valid_until>registered_at)) THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_POINT_CONFLICT'; END IF;
  INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id,recorded_at)
   VALUES((entry->>'point_id')::uuid,plan.organization_id,selected_unit,registered_at) ON CONFLICT DO NOTHING;
  IF asset.physical_asset_id IS NULL THEN
   INSERT INTO farm.physical_sensor_assets(organization_id,name,origin_gateway_id,origin_config_revision,origin_technical_asset_id,registered_by)
   VALUES(plan.organization_id,entry->>'asset_id',target,revision_value,entry->>'asset_id',business) RETURNING * INTO asset;
  END IF;
  ids:='[]';
  FOR ch IN SELECT value FROM jsonb_array_elements(entry->'channels') LOOP
   SELECT value INTO output FROM jsonb_array_elements(entry#>'{template,outputs}') WHERE value->>'channel_key'=ch->>'channel_key';
   INSERT INTO farm.sensor_channel_instances(organization_id,physical_asset_id,gateway_id,technical_asset_id,point_id,
    channel_id,binding_revision,config_revision,config_hash,metric_code,channel_key,unit,semantic,technical_created_by,creation_basis,target_plan_id)
   VALUES(plan.organization_id,asset.physical_asset_id,target,entry->>'asset_id',entry->>'point_id',ch->>'channel_id',
    (ch->>'binding_revision')::bigint,revision_value,config.payload_hash,(output->>'metric_code')::integer,
    ch->>'channel_key',output->>'unit',farm.collection_channel_semantic(config.canonical_payload::jsonb,entry->>'asset_id',ch->>'channel_id'),
    actor,'TARGET_PLAN',plan.target_id) ON CONFLICT DO NOTHING;
   SELECT * INTO ci FROM farm.sensor_channel_instances c WHERE c.gateway_id=target AND c.channel_id=ch->>'channel_id'
    AND c.binding_revision=(ch->>'binding_revision')::bigint AND c.config_revision=revision_value;
   IF ci.physical_asset_id IS DISTINCT FROM asset.physical_asset_id OR ci.target_plan_id IS DISTINCT FROM plan.target_id
    OR ci.semantic IS DISTINCT FROM farm.collection_channel_semantic(config.canonical_payload::jsonb,entry->>'asset_id',ch->>'channel_id') THEN
    RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CHANNEL_UNPROVEN'; END IF;
   ids:=ids||jsonb_build_array(ci.channel_instance_id::text);channel_count:=channel_count+1;
  END LOOP;
  INSERT INTO farm.sensor_config_pond_targets(target_id,organization_id,gateway_id,technical_asset_id,physical_asset_id,
   config_revision,config_hash,point_id,channel_instance_ids,recorded_at)
  VALUES(plan.target_id,plan.organization_id,target,entry->>'asset_id',asset.physical_asset_id,
   revision_value,config.payload_hash,entry->>'point_id',ids,registered_at) ON CONFLICT DO NOTHING;
  IF NOT EXISTS(SELECT 1 FROM farm.sensor_config_pond_targets p WHERE p.gateway_id=target AND p.technical_asset_id=entry->>'asset_id'
   AND p.config_revision=revision_value AND p.target_id=plan.target_id AND p.config_hash=config.payload_hash
   AND p.physical_asset_id=asset.physical_asset_id AND p.channel_instance_ids=ids) THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  added:=added+1;
 END LOOP;
 RETURN jsonb_build_object('gateway_id',target,'unit_id',selected_unit,'config_revision',revision_value,
  'declared_assets',added,'declared_channels',channel_count,'basis',plan.basis,'registered_at',registered_at,'control_eligible',false);
END $$;
ALTER FUNCTION admin_rpc.pond_declare_configuration(uuid,uuid,bigint,uuid,timestamptz) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_declare_configuration(uuid,uuid,bigint,uuid,timestamptz) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

GRANT SELECT ON farm.legacy_pond_imports,farm.legacy_pond_import_items TO huahai_admin_data_rpc_owner;
CREATE POLICY legacy_pond_declare_import ON farm.legacy_pond_imports FOR SELECT TO huahai_admin_data_rpc_owner USING(true);
CREATE POLICY legacy_pond_declare_item ON farm.legacy_pond_import_items FOR SELECT TO huahai_admin_data_rpc_owner USING(true);
CREATE FUNCTION admin_rpc.pond_declare_legacy_configuration(target uuid,selected_unit uuid,revision_value bigint,manifest_value uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE imported farm.legacy_pond_imports%ROWTYPE;plan farm.gateway_pond_targets%ROWTYPE;
BEGIN
 SELECT * INTO imported FROM farm.legacy_pond_imports WHERE manifest_id=manifest_value AND unit_id=selected_unit;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=target AND unit_id=selected_unit;
 IF imported.manifest_id IS NULL OR plan.target_id IS NULL OR plan.basis<>'LEGACY_CONFIRMED'
  OR imported.organization_id<>plan.organization_id OR imported.station_id<>plan.station_id
  OR imported.cutoff_at<>plan.recorded_at OR NOT EXISTS(SELECT 1 FROM farm.legacy_pond_import_items i
   WHERE i.manifest_id=manifest_value AND i.unit_id=selected_unit AND i.kind='GATEWAY' AND i.resource_id=target::text) THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIG_UNPROVEN'; END IF;
 RETURN admin_rpc.pond_declare_configuration(target,selected_unit,revision_value,imported.imported_by_admin_id,imported.cutoff_at);
END $$;
ALTER FUNCTION admin_rpc.pond_declare_legacy_configuration(uuid,uuid,bigint,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_declare_legacy_configuration(uuid,uuid,bigint,uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_configuration_save_for_pond(target uuid,selected_unit uuid,expected bigint,raw text,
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
  PERFORM admin_rpc.pond_declare_configuration(target,selected_unit,config.revision,actor,clock_timestamp());
 END IF;
 RETURN result||jsonb_build_object('unit_id',selected_unit,'assignment_basis',coalesce(plan.basis,'ACTUAL_DEPLOYMENT'),
  'target_registered_at',plan.recorded_at,'control_eligible',false);
END $$;

COMMIT;
