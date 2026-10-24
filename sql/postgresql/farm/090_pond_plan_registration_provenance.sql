-- 前向修复：离线manifest窄读，不伪造IAM会话/业务用户；计划仍不等于实际安装。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.physical_sensor_assets ADD COLUMN registration_basis text NOT NULL DEFAULT 'BUSINESS'
 CHECK(registration_basis IN('BUSINESS','TARGET_PLAN'));
ALTER TABLE farm.physical_sensor_assets ADD COLUMN technical_registered_by uuid REFERENCES iam.admin_users;
ALTER TABLE farm.physical_sensor_assets ALTER COLUMN registered_by DROP NOT NULL;
ALTER TABLE farm.physical_sensor_assets ADD CONSTRAINT physical_registration_actor CHECK(
 (registration_basis='BUSINESS' AND registered_by IS NOT NULL AND technical_registered_by IS NULL)
 OR (registration_basis='TARGET_PLAN' AND registered_by IS NULL AND technical_registered_by IS NOT NULL));
CREATE FUNCTION farm.pond_asset_registration_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.registration_basis='TARGET_PLAN' AND current_user<>'huahai_admin_data_rpc_owner' THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TRUSTED_CONFIGURATION_REQUIRED'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION farm.pond_asset_registration_guard() FROM PUBLIC;
CREATE TRIGGER pond_asset_registration BEFORE INSERT ON farm.physical_sensor_assets
 FOR EACH ROW EXECUTE FUNCTION farm.pond_asset_registration_guard();

CREATE FUNCTION farm.pond_manifest_configuration(manifest_value uuid,target uuid,revision_value bigint) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot,iam AS $$
DECLARE imported farm.legacy_pond_imports%ROWTYPE;entry farm.legacy_pond_import_items%ROWTYPE;
DECLARE plan farm.gateway_pond_targets%ROWTYPE;gateway iot.gateways%ROWTYPE;config iot.sensor_configuration_versions%ROWTYPE;
BEGIN
 SELECT * INTO imported FROM farm.legacy_pond_imports WHERE manifest_id=manifest_value;
 SELECT * INTO entry FROM farm.legacy_pond_import_items WHERE manifest_id=manifest_value AND kind='GATEWAY' AND resource_id=target::text;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=target;
 SELECT * INTO gateway FROM iot.gateways WHERE gateway_id=target;
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=target AND revision=revision_value;
 IF imported.manifest_id IS NULL OR entry.manifest_id IS NULL OR gateway.gateway_id IS NULL OR config.gateway_id IS NULL
  OR plan.target_id IS NULL OR plan.basis<>'LEGACY_CONFIRMED' OR imported.unit_id<>plan.unit_id
  OR imported.organization_id<>plan.organization_id OR imported.station_id<>plan.station_id
  OR imported.cutoff_at<>plan.recorded_at OR entry.unit_id<>plan.unit_id
  OR gateway.station_id<>imported.station_id OR config.station_id<>gateway.station_id OR config.node_id<>gateway.node_id
  OR config.created_at>imported.cutoff_at OR config.payload_hash<>encode(public.digest(config.canonical_payload,'sha256'),'hex')
  OR entry.original_identity->>'gateway_id' IS DISTINCT FROM gateway.gateway_id::text
  OR entry.original_identity->>'station_id' IS DISTINCT FROM gateway.station_id::text
  OR entry.original_identity->>'node_id' IS DISTINCT FROM gateway.node_id
  OR entry.original_identity->>'gateway_code' IS DISTINCT FROM gateway.gateway_code
  OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(entry.original_identity->'config_revisions') r
   WHERE r->>'revision'=revision_value::text AND r->>'payload_hash'=config.payload_hash::text)
  OR NOT EXISTS(SELECT 1 FROM iam.admin_users a WHERE a.user_id=imported.imported_by_admin_id AND a.status='ACTIVE') THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIG_UNPROVEN'; END IF;
 RETURN jsonb_build_object('config',to_jsonb(config),'actor_id',imported.imported_by_admin_id,
  'registered_at',imported.cutoff_at,'unit_id',imported.unit_id,'manifest_id',imported.manifest_id);
END $$;
GRANT SELECT ON iam.admin_users TO huahai_farm_iot_read_owner;
CREATE POLICY pond_manifest_actor_read ON iam.admin_users FOR SELECT TO huahai_farm_iot_read_owner USING(true);
ALTER FUNCTION farm.pond_manifest_configuration(uuid,uuid,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.pond_manifest_configuration(uuid,uuid,bigint) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.pond_manifest_configuration(uuid,uuid,bigint) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.pond_declare_configuration_snapshot(target uuid,selected_unit uuid,actor uuid,
 registered_at timestamptz,config_value jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE plan farm.gateway_pond_targets%ROWTYPE;config iot.sensor_configuration_versions%ROWTYPE;assigned jsonb;
DECLARE revision_value bigint;entry jsonb;ch jsonb;output jsonb;asset farm.physical_sensor_assets%ROWTYPE;
DECLARE ci farm.sensor_channel_instances%ROWTYPE;ids jsonb;added integer:=0;channel_count integer:=0;
BEGIN
 config:=jsonb_populate_record(NULL::iot.sensor_configuration_versions,config_value);revision_value:=config.revision;
 SELECT * INTO plan FROM farm.gateway_pond_targets WHERE gateway_id=target;
 assigned:=farm.collection_pond_assignment(target,registered_at);
 IF registered_at IS NULL OR registered_at>clock_timestamp() OR plan.target_id IS NULL OR config.gateway_id IS DISTINCT FROM target
  OR config.created_at>registered_at OR config.payload_hash<>encode(public.digest(config.canonical_payload,'sha256'),'hex')
  OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED' OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIG_UNPROVEN'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||plan.organization_id::text,0));
 FOR entry IN SELECT value FROM jsonb_array_elements(config.canonical_payload::jsonb->'devices') LOOP
  SELECT * INTO asset FROM farm.physical_sensor_assets WHERE origin_gateway_id=target AND origin_technical_asset_id=entry->>'asset_id';
  IF asset.physical_asset_id IS NOT NULL AND EXISTS(SELECT 1 FROM farm.sensor_installation_periods p
   WHERE p.physical_asset_id=asset.physical_asset_id) THEN CONTINUE; END IF;
  IF (EXISTS(SELECT 1 FROM farm.pond_measurement_points p WHERE p.point_id::text=entry->>'point_id' AND p.unit_id<>selected_unit)
   OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.point_id::text=entry->>'point_id' AND b.unit_id<>selected_unit
    AND b.valid_from<=registered_at AND (b.valid_until IS NULL OR b.valid_until>registered_at)))
   AND NOT EXISTS(SELECT 1 FROM farm.sensor_channel_instances c CROSS JOIN LATERAL(
    SELECT farm.resolve_collection_source(c.gateway_id,1,c.config_revision,c.config_hash,c.technical_asset_id,
     c.channel_id,c.binding_revision,registered_at,c.metric_code) AS proof) r
    WHERE c.gateway_id=target AND c.point_id=entry->>'point_id' AND r.proof->>'resolution_state'='RESOLVED'
     AND r.proof->>'unit_id'=selected_unit::text) THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_POINT_CONFLICT'; END IF;
  INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id,recorded_at)
   VALUES((entry->>'point_id')::uuid,plan.organization_id,selected_unit,registered_at) ON CONFLICT DO NOTHING;
  IF asset.physical_asset_id IS NULL THEN
   INSERT INTO farm.physical_sensor_assets(organization_id,name,origin_gateway_id,origin_config_revision,origin_technical_asset_id,registration_basis,technical_registered_by)
   VALUES(plan.organization_id,entry->>'asset_id',target,revision_value,entry->>'asset_id','TARGET_PLAN',actor) RETURNING * INTO asset;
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
ALTER FUNCTION admin_rpc.pond_declare_configuration_snapshot(uuid,uuid,uuid,timestamptz,jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.pond_declare_configuration_snapshot(uuid,uuid,uuid,timestamptz,jsonb) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;

CREATE OR REPLACE FUNCTION admin_rpc.pond_declare_configuration(target uuid,selected_unit uuid,revision_value bigint,
 actor uuid,registered_at timestamptz) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE item jsonb;config iot.sensor_configuration_versions%ROWTYPE;
BEGIN
 item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=target AND revision=revision_value;
 IF config.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIG_UNPROVEN'; END IF;
 RETURN admin_rpc.pond_declare_configuration_snapshot(target,selected_unit,actor,registered_at,to_jsonb(config));
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.pond_declare_legacy_configuration(target uuid,selected_unit uuid,revision_value bigint,manifest_value uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE archived jsonb;
BEGIN
 archived:=farm.pond_manifest_configuration(manifest_value,target,revision_value);
 IF archived->>'unit_id' IS DISTINCT FROM selected_unit::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN admin_rpc.pond_declare_configuration_snapshot(target,selected_unit,(archived->>'actor_id')::uuid,
  (archived->>'registered_at')::timestamptz,archived->'config');
END $$;

-- 新探头随已经实际移动的盒子使用当前塘，仍保留最初计划锚点。
CREATE OR REPLACE FUNCTION farm.resolve_collection_source(p_gateway uuid,p_epoch bigint,p_revision bigint,p_config_digest text,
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
  'assignment_basis',assigned->>'basis','target_id',coalesce(assigned->'target_id',to_jsonb(binding.target_id)),
  'target_registered_at',coalesce(assigned->'recorded_at',(SELECT to_jsonb(p.recorded_at) FROM farm.gateway_pond_targets p WHERE p.target_id=binding.target_id)),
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

COMMIT;
