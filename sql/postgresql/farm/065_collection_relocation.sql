-- 新采集归属历史；不回填旧设备、不改技术目录、原始采样、凭据或设备配置。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.physical_sensor_assets (
 physical_asset_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 200),origin_gateway_id uuid NOT NULL REFERENCES iot.gateways,
 origin_config_revision bigint NOT NULL CHECK(origin_config_revision>0),origin_technical_asset_id text NOT NULL,
 registered_by uuid NOT NULL REFERENCES farm.business_users,registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(organization_id,physical_asset_id),UNIQUE(origin_gateway_id,origin_technical_asset_id),
 FOREIGN KEY(origin_gateway_id,origin_config_revision) REFERENCES iot.sensor_configuration_versions(gateway_id,revision)
);
CREATE TABLE farm.collection_resources (
 organization_id uuid NOT NULL REFERENCES iot.organizations,kind text NOT NULL CHECK(kind IN ('GATEWAY','SENSOR')),
 id uuid NOT NULL,version bigint NOT NULL DEFAULT 0 CHECK(version>=0),
 timeline_version bigint NOT NULL DEFAULT 0 CHECK(timeline_version>=0 AND timeline_version<=version),
 control_generation bigint NOT NULL DEFAULT 0 CHECK(control_generation>=0),control_paused boolean NOT NULL DEFAULT true,
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),PRIMARY KEY(organization_id,kind,id),UNIQUE(kind,id)
);
CREATE TABLE farm.collection_changes (
 change_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 record_id uuid NOT NULL,revision integer NOT NULL CHECK(revision>0),
 supersedes_change_id uuid REFERENCES farm.collection_changes,
 operation text NOT NULL CHECK(operation IN ('CREATE','CORRECT','VOID')),
 change_kind text NOT NULL CHECK(change_kind IN ('DEPLOY','REGISTER','TRANSFER','CONTROL_PAUSE','CONTROL_RECONFIRM')),
 occurred_at timestamptz NOT NULL,received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 submitted_by uuid NOT NULL REFERENCES farm.business_users,original_author_id uuid NOT NULL REFERENCES farm.business_users,
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),resources jsonb NOT NULL CHECK(jsonb_typeof(resources)='array'),
 before_value jsonb NOT NULL,after_value jsonb NOT NULL,
 review_requirement text NOT NULL CHECK(review_requirement IN ('REQUIRED','EXEMPT')),
 attribution_revision bigint GENERATED ALWAYS AS IDENTITY,
 UNIQUE(record_id,revision),UNIQUE(organization_id,change_id),UNIQUE(supersedes_change_id)
);
CREATE TABLE farm.collection_reviews (
 review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,change_id uuid NOT NULL,
 reviewer_id uuid NOT NULL REFERENCES farm.business_users,decision text NOT NULL CHECK(decision IN ('VERIFIED','NEEDS_CORRECTION')),
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(organization_id,change_id) REFERENCES farm.collection_changes(organization_id,change_id)
);
CREATE TABLE farm.gateway_deployment_periods (
 period_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,gateway_id uuid NOT NULL REFERENCES iot.gateways,
 version bigint NOT NULL CHECK(version>0),station_id uuid NOT NULL,unit_id uuid NOT NULL,
 valid_from timestamptz NOT NULL,valid_until timestamptz,basis_change_id uuid NOT NULL,
 CHECK(valid_until IS NULL OR valid_until>valid_from),UNIQUE(gateway_id,version,valid_from),
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id),
 FOREIGN KEY(organization_id,basis_change_id) REFERENCES farm.collection_changes(organization_id,change_id)
);
CREATE TABLE farm.sensor_installation_periods (
 period_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,physical_asset_id uuid NOT NULL,
 version bigint NOT NULL CHECK(version>0),gateway_id uuid NOT NULL REFERENCES iot.gateways,
 technical_asset_id text NOT NULL,point_id text NOT NULL,bus_id text NOT NULL,
 modbus_address integer NOT NULL CHECK(modbus_address BETWEEN 1 AND 247),
 valid_from timestamptz NOT NULL,valid_until timestamptz,basis_change_id uuid NOT NULL,
 channel_instance_ids jsonb NOT NULL CHECK(jsonb_typeof(channel_instance_ids)='array'),
 resolution_state text NOT NULL DEFAULT 'RESOLVED' CHECK(resolution_state IN ('RESOLVED','UNPROVEN')),
 discrepancy_codes jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(discrepancy_codes)='array'),
 related_change_ids jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(related_change_ids)='array'),
 CHECK(valid_until IS NULL OR valid_until>valid_from),UNIQUE(physical_asset_id,version,valid_from),
 FOREIGN KEY(organization_id,physical_asset_id) REFERENCES farm.physical_sensor_assets(organization_id,physical_asset_id),
 FOREIGN KEY(organization_id,basis_change_id) REFERENCES farm.collection_changes(organization_id,change_id)
);
CREATE TABLE farm.sensor_channel_instances (
 channel_instance_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,physical_asset_id uuid NOT NULL,
 gateway_id uuid NOT NULL REFERENCES iot.gateways,technical_asset_id text NOT NULL,point_id text NOT NULL,
 channel_id text NOT NULL,binding_revision bigint NOT NULL CHECK(binding_revision>0),config_revision bigint NOT NULL CHECK(config_revision>0),
 config_hash text CHECK(config_hash IS NULL OR config_hash ~ '^[0-9a-f]{64}$'),metric_code integer NOT NULL,
 channel_key text NOT NULL,unit text,semantic jsonb NOT NULL CHECK(jsonb_typeof(semantic)='object'),predecessor_id uuid REFERENCES farm.sensor_channel_instances,
 created_by uuid REFERENCES farm.business_users,technical_created_by uuid REFERENCES iam.admin_users,
 creation_basis text NOT NULL DEFAULT 'BUSINESS' CHECK(creation_basis IN ('BUSINESS','CONFIG_SAVE')),
 installation_basis_change_id uuid,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK((creation_basis='BUSINESS' AND created_by IS NOT NULL AND technical_created_by IS NULL AND installation_basis_change_id IS NULL)
  OR (creation_basis='CONFIG_SAVE' AND created_by IS NULL AND technical_created_by IS NOT NULL AND installation_basis_change_id IS NOT NULL)),
 FOREIGN KEY(organization_id,installation_basis_change_id) REFERENCES farm.collection_changes(organization_id,change_id),
 UNIQUE(gateway_id,channel_id,binding_revision,config_revision),
 FOREIGN KEY(organization_id,physical_asset_id) REFERENCES farm.physical_sensor_assets(organization_id,physical_asset_id)
);
CREATE TABLE farm.collection_control_confirmations (
 confirmation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,gateway_id uuid NOT NULL REFERENCES iot.gateways,
 generation bigint NOT NULL CHECK(generation>0),deployment_version bigint NOT NULL CHECK(deployment_version>0),unit_id uuid NOT NULL,
 equipment_set_hash text NOT NULL CHECK(equipment_set_hash ~ '^[0-9a-f]{64}$'),
 change_id uuid NOT NULL,confirmed_by uuid NOT NULL REFERENCES farm.business_users,confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(organization_id,change_id) REFERENCES farm.collection_changes(organization_id,change_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['physical_sensor_assets','collection_resources','collection_changes','collection_reviews',
  'gateway_deployment_periods','sensor_installation_periods','sensor_channel_instances','collection_control_confirmations'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY collection_company ON farm.%I TO huahai_farm_runtime USING(organization_id=farm.company() AND farm.pond_map_member()) WITH CHECK(organization_id=farm.company() AND farm.pond_map_member())',t);
  EXECUTE format('CREATE POLICY collection_internal_read ON farm.%I FOR SELECT TO huahai_farm_iot_read_owner USING(true)',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_farm_runtime',t);
  EXECUTE format('GRANT SELECT ON farm.%I TO huahai_farm_iot_read_owner',t);
  IF t<>'collection_resources' THEN
   EXECUTE format('CREATE TRIGGER immutable_collection BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
  END IF;
 END LOOP;
END $$;
GRANT UPDATE(version,timeline_version,control_generation,control_paused,updated_at) ON farm.collection_resources TO huahai_farm_runtime;
GRANT USAGE ON SEQUENCE farm.collection_changes_attribution_revision_seq TO huahai_farm_runtime;
CREATE FUNCTION farm.collection_gateway_company_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE gateway uuid;
BEGIN
 IF TG_TABLE_NAME='physical_sensor_assets' THEN gateway:=NEW.origin_gateway_id; ELSE gateway:=NEW.gateway_id; END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.gateways g JOIN iot.stations s USING(station_id) WHERE g.gateway_id=gateway AND s.organization_id=NEW.organization_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_COMPANY_CONFLICT'; END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION farm.collection_gateway_company_guard() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_gateway_company_guard() FROM PUBLIC;
CREATE TRIGGER asset_company BEFORE INSERT ON farm.physical_sensor_assets FOR EACH ROW EXECUTE FUNCTION farm.collection_gateway_company_guard();
CREATE TRIGGER channel_company BEFORE INSERT ON farm.sensor_channel_instances FOR EACH ROW EXECUTE FUNCTION farm.collection_gateway_company_guard();
CREATE TRIGGER confirmation_company BEFORE INSERT ON farm.collection_control_confirmations FOR EACH ROW EXECUTE FUNCTION farm.collection_gateway_company_guard();
CREATE INDEX collection_change_resources ON farm.collection_changes USING gin(resources jsonb_path_ops);
CREATE INDEX collection_attribution_latest ON farm.collection_changes(organization_id,attribution_revision DESC);
CREATE INDEX collection_change_page ON farm.collection_changes(organization_id,received_at DESC,change_id DESC);
CREATE INDEX collection_deployment_lookup ON farm.gateway_deployment_periods(gateway_id,version,valid_from);
CREATE INDEX collection_installation_lookup ON farm.sensor_installation_periods(physical_asset_id,version,valid_from);
CREATE FUNCTION farm.collection_resource_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.kind='GATEWAY' AND NOT EXISTS(SELECT 1 FROM iot.gateways g JOIN iot.stations s USING(station_id)
   WHERE g.gateway_id=NEW.id AND s.organization_id=NEW.organization_id) THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_COMPANY_CONFLICT'; END IF;
  IF NEW.kind='SENSOR' AND NOT EXISTS(SELECT 1 FROM farm.physical_sensor_assets a
   WHERE a.physical_asset_id=NEW.id AND a.organization_id=NEW.organization_id) THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_COMPANY_CONFLICT'; END IF;
 ELSIF NEW.version<>OLD.version+1 OR NEW.control_generation<OLD.control_generation OR
  NEW.control_generation>OLD.control_generation+1 OR
  (NEW.control_generation>OLD.control_generation AND NOT NEW.control_paused) THEN
  RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT';
 END IF; RETURN NEW;
END $$;
ALTER FUNCTION farm.collection_resource_guard() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_resource_guard() FROM PUBLIC;
CREATE TRIGGER collection_resource_boundary BEFORE INSERT OR UPDATE ON farm.collection_resources
 FOR EACH ROW EXECUTE FUNCTION farm.collection_resource_guard();
CREATE FUNCTION farm.collection_period_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE resource_kind text;resource_id uuid; collision boolean;
BEGIN
 IF TG_TABLE_NAME='gateway_deployment_periods' THEN resource_kind:='GATEWAY';resource_id:=NEW.gateway_id;
 ELSE resource_kind:='SENSOR';resource_id:=NEW.physical_asset_id; END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.collection_resources r WHERE r.organization_id=NEW.organization_id
  AND r.kind=resource_kind AND r.id=resource_id AND r.version=NEW.version) THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.gateways g JOIN iot.stations s USING(station_id)
  WHERE g.gateway_id=NEW.gateway_id AND s.organization_id=NEW.organization_id) THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_COMPANY_CONFLICT'; END IF;
 IF resource_kind='GATEWAY' THEN
  SELECT EXISTS(SELECT 1 FROM farm.gateway_deployment_periods p WHERE p.gateway_id=NEW.gateway_id AND p.version=NEW.version
   AND tstzrange(p.valid_from,p.valid_until,'[)') && tstzrange(NEW.valid_from,NEW.valid_until,'[)')) INTO collision;
 ELSE
  SELECT EXISTS(SELECT 1 FROM farm.sensor_installation_periods p WHERE p.physical_asset_id=NEW.physical_asset_id AND p.version=NEW.version
   AND tstzrange(p.valid_from,p.valid_until,'[)') && tstzrange(NEW.valid_from,NEW.valid_until,'[)')) INTO collision;
 END IF;
 IF collision THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_PERIOD_CONFLICT'; END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION farm.collection_period_guard() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_period_guard() FROM PUBLIC;
CREATE TRIGGER deployment_period_boundary BEFORE INSERT ON farm.gateway_deployment_periods FOR EACH ROW EXECUTE FUNCTION farm.collection_period_guard();
CREATE TRIGGER installation_period_boundary BEFORE INSERT ON farm.sensor_installation_periods FOR EACH ROW EXECUTE FUNCTION farm.collection_period_guard();

-- 内部证据只读桥：没有设备写、凭据、认证状态或准入变更权限。
GRANT EXECUTE ON FUNCTION farm.pond_map_member() TO huahai_farm_iot_read_owner;
GRANT SELECT ON farm.business_users TO huahai_farm_iot_read_owner;
GRANT SELECT ON iot.sensor_configuration_channel_identity TO huahai_farm_iot_read_owner;
CREATE POLICY collection_config_identity_read ON iot.sensor_configuration_channel_identity FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE FUNCTION farm.collection_gateway_evidence(target uuid,requested_revision bigint DEFAULT NULL) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT jsonb_build_object('gateway_id',g.gateway_id,'station_id',g.station_id,'organization_id',s.organization_id,
  'name',coalesce(to_jsonb(g)->>'display_name',g.gateway_code),'node_id',g.node_id,'auth_status',g.auth_status,
  'station_status',s.status,'source_type',s.source_type,'desired_revision',coalesce(cs.desired_revision,0),'reported_revision',cs.reported_revision,
  'reported_hash',cs.reported_hash,'sync_status',coalesce(cs.sync_status,'NOT_CONFIGURED'),
  'config_revision',v.revision,'config_hash',v.payload_hash,'config_station_id',v.station_id,
  'config_node_id',v.node_id,'config',v.canonical_payload::jsonb)
 FROM iot.gateways g JOIN iot.stations s USING(station_id)
 LEFT JOIN iot.sensor_configuration_state cs USING(gateway_id)
 LEFT JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id
  AND v.revision=coalesce(requested_revision,cs.reported_revision,cs.desired_revision)
 WHERE g.gateway_id=target AND s.organization_id=farm.company() AND farm.pond_map_member()
$$;
ALTER FUNCTION farm.collection_gateway_evidence(uuid,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_gateway_evidence(uuid,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_gateway_evidence(uuid,bigint) TO huahai_farm_runtime;
CREATE FUNCTION farm.collection_gateway_catalog() RETURNS SETOF jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT farm.collection_gateway_evidence(g.gateway_id) FROM iot.gateways g JOIN iot.stations s USING(station_id)
 WHERE s.organization_id=farm.company() AND farm.pond_map_member()
$$;
ALTER FUNCTION farm.collection_gateway_catalog() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_gateway_catalog() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_gateway_catalog() TO huahai_farm_runtime;
CREATE INDEX collection_channel_organization ON farm.sensor_channel_instances(organization_id);
CREATE FUNCTION farm.collection_revision_for(target uuid) RETURNS bigint
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime'
  OR current_setting('role',true)='huahai_farm_runtime')
  AND target IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN (SELECT coalesce(max(attribution_revision),0) FROM farm.collection_changes WHERE organization_id=target)
  +(SELECT count(*) FROM farm.sensor_channel_instances WHERE organization_id=target);
END $$;
ALTER FUNCTION farm.collection_revision_for(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_revision_for(uuid) FROM PUBLIC;
CREATE FUNCTION farm.collection_control_context(target uuid) RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE r farm.collection_resources%ROWTYPE;d farm.gateway_deployment_periods%ROWTYPE;confirm_id uuid;
DECLARE set_hash text;rev bigint;is_confirmed boolean;has_unproven boolean;
BEGIN
 SELECT * INTO r FROM farm.collection_resources WHERE kind='GATEWAY' AND id=target;
 IF NOT FOUND THEN RETURN jsonb_build_object('managed',false,'gateway_id',target); END IF;
 IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime' OR current_setting('role',true)='huahai_farm_runtime') AND r.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO d FROM farm.gateway_deployment_periods p WHERE p.gateway_id=target
  AND p.version=(SELECT timeline_version FROM farm.collection_resources WHERE kind='GATEWAY' AND id=target)
  AND p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now());
 SELECT encode(public.digest(coalesce(string_agg(p.physical_asset_id::text||':'||s.version::text||':'||p.period_id::text,',' ORDER BY p.physical_asset_id),'')||':'||coalesce(d.period_id::text,''),'sha256'),'hex') INTO set_hash
 FROM farm.sensor_installation_periods p JOIN farm.collection_resources s ON s.kind='SENSOR' AND s.id=p.physical_asset_id
 WHERE p.gateway_id=target AND p.version=(SELECT timeline_version FROM farm.collection_resources WHERE kind='SENSOR' AND id=p.physical_asset_id)
  AND p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now());
 SELECT confirmation_id INTO confirm_id FROM farm.collection_control_confirmations c
 WHERE c.organization_id=r.organization_id AND c.gateway_id=target AND c.generation=r.control_generation
  AND c.deployment_version=d.version AND c.unit_id=d.unit_id AND c.equipment_set_hash=set_hash
 ORDER BY confirmed_at DESC,confirmation_id DESC LIMIT 1;
 rev:=farm.collection_revision_for(r.organization_id);
 SELECT EXISTS(SELECT 1 FROM farm.sensor_installation_periods p JOIN farm.collection_resources s
  ON s.kind='SENSOR' AND s.id=p.physical_asset_id WHERE p.gateway_id=target AND p.version=s.timeline_version
  AND p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now())
  AND p.resolution_state='UNPROVEN') INTO has_unproven;
 is_confirmed:=NOT r.control_paused AND confirm_id IS NOT NULL AND d.period_id IS NOT NULL AND NOT has_unproven;
 RETURN jsonb_build_object('managed',true,'organization_id',r.organization_id,'gateway_id',target,
  'control_generation',r.control_generation,'control_paused',NOT is_confirmed,
  'attribution_state',CASE WHEN has_unproven THEN 'UNPROVEN' ELSE 'RESOLVED' END,
  'deployment_period_id',d.period_id,'deployment_version',d.version,'unit_id',d.unit_id,
  'equipment_set_hash',set_hash,'attribution_revision',rev,'confirmation_id',confirm_id,'reconfirmed',is_confirmed);
END $$;
CREATE FUNCTION farm.collection_channel_semantic(config jsonb,asset_ref text,channel_ref text) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('asset_id',d->>'asset_id','point_id',d->>'point_id','bus',bus,
  'address',d->'modbus_address','template_id',d#>>'{template,template_id}',
  'template_version',d#>'{template,version}','output',output,
  'blocks',coalesce((SELECT jsonb_agg(b ORDER BY b->>'block_id') FROM jsonb_array_elements(d#>'{template,blocks}') b),'[]'::jsonb))
 FROM jsonb_array_elements(config->'devices') d CROSS JOIN LATERAL jsonb_array_elements(d->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') output
 CROSS JOIN LATERAL jsonb_array_elements(config->'buses') bus
 WHERE d->>'asset_id'=asset_ref AND ch->>'channel_id'=channel_ref
  AND output->>'channel_key'=ch->>'channel_key' AND bus->>'bus_id'=d->>'bus_id'
$$;
REVOKE ALL ON FUNCTION farm.collection_channel_semantic(jsonb,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_channel_semantic(jsonb,text,text) TO huahai_farm_iot_read_owner;
CREATE FUNCTION farm.collection_same_installation_basis(left_basis uuid,right_basis uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT EXISTS(SELECT 1 FROM farm.collection_changes a JOIN farm.collection_changes b
  ON a.organization_id=b.organization_id AND a.record_id=b.record_id
  WHERE a.change_id=left_basis AND b.change_id=right_basis
   AND (a.organization_id=farm.company() OR (farm.company() IS NULL
    AND session_user<>'huahai_farm_runtime'
    AND current_setting('role',true) IS DISTINCT FROM 'huahai_farm_runtime')))
$$;
ALTER FUNCTION farm.collection_same_installation_basis(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_same_installation_basis(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_same_installation_basis(uuid,uuid) TO huahai_farm_runtime,huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.sensor_template_versions TO huahai_farm_iot_read_owner;
CREATE POLICY collection_published_template_read ON iot.sensor_template_versions FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE FUNCTION farm.collection_configured_asset_proven(target uuid,revision_ref bigint,asset_ref text) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE proof jsonb;device jsonb;
BEGIN
 proof:=farm.collection_gateway_evidence(target,revision_ref);
 IF proof IS NULL THEN RETURN false; END IF;
 SELECT value INTO device FROM jsonb_array_elements(proof#>'{config,devices}') WHERE value->>'asset_id'=asset_ref;
 IF device IS NULL OR NOT EXISTS(SELECT 1 FROM iot.sensor_template_versions t
  WHERE t.organization_id=(proof->>'organization_id')::uuid AND t.template_id=device#>>'{template,template_id}'
   AND t.version=(device#>>'{template,version}')::bigint AND t.canonical_template::jsonb=device->'template') THEN RETURN false; END IF;
 RETURN NOT EXISTS(SELECT 1 FROM jsonb_array_elements(device->'channels') ch WHERE NOT EXISTS(
  SELECT 1 FROM iot.sensor_configuration_channel_identity c WHERE c.channel_id=ch->>'channel_id'
   AND c.gateway_id=target AND c.asset_id=asset_ref AND c.max_binding_revision>=(ch->>'binding_revision')::bigint
   AND c.semantic=farm.collection_channel_semantic(proof->'config',asset_ref,ch->>'channel_id')));
END $$;
ALTER FUNCTION farm.collection_configured_asset_proven(uuid,bigint,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_configured_asset_proven(uuid,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_configured_asset_proven(uuid,bigint,text) TO huahai_farm_runtime;
CREATE FUNCTION farm.collection_asset_evidence(target uuid,observed timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE installation farm.sensor_installation_periods%ROWTYPE;configuration bigint;
BEGIN
 IF NOT farm.pond_map_member() THEN RETURN NULL; END IF;
 SELECT * INTO installation FROM farm.sensor_installation_periods p
 WHERE p.organization_id=farm.company() AND p.physical_asset_id=target
  AND p.version=(SELECT timeline_version FROM farm.collection_resources WHERE kind='SENSOR' AND id=target)
  AND p.valid_from<=observed AND (p.valid_until IS NULL OR p.valid_until>observed);
 IF installation.period_id IS NULL OR installation.resolution_state='UNPROVEN' THEN RETURN NULL; END IF;
 SELECT v.revision INTO configuration FROM iot.sensor_configuration_versions v
 WHERE v.gateway_id=installation.gateway_id AND EXISTS(
  SELECT 1 FROM jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  WHERE d->>'asset_id'=installation.technical_asset_id AND jsonb_array_length(d->'channels')>0
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(d->'channels') channel
    WHERE NOT EXISTS(SELECT 1 FROM farm.sensor_channel_instances c
     WHERE c.physical_asset_id=installation.physical_asset_id AND c.gateway_id=v.gateway_id
      AND c.technical_asset_id=installation.technical_asset_id AND c.channel_id=channel->>'channel_id'
      AND c.binding_revision=(channel->>'binding_revision')::bigint AND c.config_revision<=v.revision
      AND (installation.channel_instance_ids @> to_jsonb(ARRAY[c.channel_instance_id::text]) OR farm.collection_same_installation_basis(c.installation_basis_change_id,installation.basis_change_id))
      AND c.semantic=farm.collection_channel_semantic(v.canonical_payload::jsonb,c.technical_asset_id,c.channel_id))))
 ORDER BY v.revision DESC LIMIT 1;
 IF configuration IS NULL THEN RETURN NULL; END IF;
 RETURN farm.collection_gateway_evidence(installation.gateway_id,configuration);
END $$;
ALTER FUNCTION farm.collection_asset_evidence(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_asset_evidence(uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_asset_evidence(uuid,timestamptz) TO huahai_farm_runtime;
CREATE FUNCTION farm.resolve_collection_source(p_gateway uuid,p_epoch bigint,p_revision bigint,p_config_digest text,
 p_asset_ref text,p_channel_ref text,p_binding bigint,p_observed timestamptz,p_metric integer DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE v iot.sensor_configuration_versions%ROWTYPE;d farm.gateway_deployment_periods%ROWTYPE;
DECLARE p farm.sensor_installation_periods%ROWTYPE;ch farm.sensor_channel_instances%ROWTYPE;
DECLARE org uuid;rg farm.collection_resources%ROWTYPE;device jsonb;channel jsonb;output jsonb;
DECLARE result jsonb;managed_value boolean;current_match boolean;rev bigint;rs farm.collection_resources%ROWTYPE;
BEGIN
 SELECT * INTO v FROM iot.sensor_configuration_versions WHERE gateway_id=p_gateway AND sensor_configuration_versions.revision=p_revision;
 SELECT s.organization_id INTO org FROM iot.gateways g JOIN iot.stations s USING(station_id) WHERE g.gateway_id=p_gateway;
 IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime' OR current_setting('role',true)='huahai_farm_runtime') AND org IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO rg FROM farm.collection_resources WHERE kind='GATEWAY' AND id=p_gateway;
 SELECT * INTO ch FROM farm.sensor_channel_instances c WHERE c.gateway_id=p_gateway AND c.channel_id=p_channel_ref
  AND c.binding_revision=p_binding AND c.config_revision<=p_revision ORDER BY c.config_revision DESC LIMIT 1;
 managed_value:=EXISTS(SELECT 1 FROM farm.gateway_deployment_periods WHERE gateway_id=p_gateway) OR ch.channel_instance_id IS NOT NULL OR EXISTS(
  SELECT 1 FROM farm.physical_sensor_assets a WHERE a.origin_gateway_id=p_gateway AND a.origin_technical_asset_id=p_asset_ref);
 rev:=farm.collection_revision_for(org);
 result:=jsonb_build_object('managed',managed_value,'resolution_state','UNPROVEN','reason_code','COLLECTION_UNPROVEN',
  'organization_id',org,'technical_station_id',v.station_id,'node_id',v.node_id,
  'business_station_id',NULL,'unit_id',NULL,'physical_asset_id',ch.physical_asset_id,
  'deployment_period_id',NULL,'deployment_version',NULL,'installation_period_id',NULL,'installation_version',NULL,
  'channel_instance_id',ch.channel_instance_id,'effective_from',NULL,'effective_until',NULL,'is_current',false,
  'control_generation',coalesce(rg.control_generation,0),'attribution_revision',rev);
 IF NOT managed_value THEN RETURN result||jsonb_build_object('reason_code','COLLECTION_LEGACY'); END IF;
 IF v.gateway_id IS NULL OR v.payload_hash IS DISTINCT FROM p_config_digest OR p_observed IS NULL OR
  p_epoch IS NULL OR p_epoch<1 THEN RETURN result||jsonb_build_object('reason_code','COLLECTION_CONFIG_UNPROVEN'); END IF;
 SELECT x INTO device FROM jsonb_array_elements(v.canonical_payload::jsonb->'devices') x WHERE x->>'asset_id'=p_asset_ref;
 SELECT x INTO channel FROM jsonb_array_elements(device->'channels') x WHERE x->>'channel_id'=p_channel_ref AND (x->>'binding_revision')::bigint=p_binding;
 SELECT x INTO output FROM jsonb_array_elements(device#>'{template,outputs}') x WHERE x->>'channel_key'=channel->>'channel_key';
 IF device IS NULL OR channel IS NULL OR output IS NULL OR ch.channel_instance_id IS NULL
  OR ch.technical_asset_id IS DISTINCT FROM p_asset_ref OR ch.point_id IS DISTINCT FROM device->>'point_id'
  OR ch.metric_code IS DISTINCT FROM (output->>'metric_code')::int
  OR ch.channel_key IS DISTINCT FROM channel->>'channel_key'
  OR (p_metric IS NOT NULL AND ch.metric_code<>p_metric)
  OR ch.semantic IS DISTINCT FROM farm.collection_channel_semantic(v.canonical_payload::jsonb,p_asset_ref,p_channel_ref)
  OR (ch.config_hash IS NOT NULL AND NOT EXISTS(SELECT 1 FROM iot.sensor_configuration_versions anchor
   WHERE anchor.gateway_id=ch.gateway_id AND anchor.revision=ch.config_revision AND anchor.payload_hash=ch.config_hash)) THEN
  RETURN result||jsonb_build_object('reason_code','COLLECTION_CHANNEL_UNPROVEN'); END IF;
 SELECT * INTO rs FROM farm.collection_resources WHERE kind='SENSOR' AND id=ch.physical_asset_id;
 SELECT * INTO p FROM farm.sensor_installation_periods i WHERE i.physical_asset_id=ch.physical_asset_id
  AND i.version=(SELECT timeline_version FROM farm.collection_resources WHERE kind='SENSOR' AND id=i.physical_asset_id)
  AND i.valid_from<=p_observed AND (i.valid_until IS NULL OR i.valid_until>p_observed);
 SELECT * INTO d FROM farm.gateway_deployment_periods i WHERE i.gateway_id=p_gateway
  AND i.version=rg.timeline_version
  AND i.valid_from<=p_observed AND (i.valid_until IS NULL OR i.valid_until>p_observed);
 IF p.resolution_state='UNPROVEN' THEN RETURN result||jsonb_build_object(
  'reason_code','COLLECTION_SOURCE_TIMELINE_CONFLICT','discrepancy_codes',p.discrepancy_codes,
  'related_change_ids',p.related_change_ids); END IF;
 IF p.period_id IS NULL OR d.period_id IS NULL OR p.gateway_id<>p_gateway OR p.technical_asset_id<>p_asset_ref
  OR NOT (p.channel_instance_ids @> to_jsonb(ARRAY[ch.channel_instance_id::text])
   OR farm.collection_same_installation_basis(ch.installation_basis_change_id,p.basis_change_id)) THEN RETURN result; END IF;
 current_match:=p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now())
  AND d.valid_from<=now() AND (d.valid_until IS NULL OR d.valid_until>now());
 RETURN result||jsonb_build_object('resolution_state','RESOLVED','reason_code','COLLECTION_PERIOD_PROVEN',
  'business_station_id',d.station_id,'unit_id',d.unit_id,'physical_asset_id',p.physical_asset_id,
  'deployment_period_id',d.period_id,'deployment_version',d.version,
  'installation_period_id',p.period_id,'installation_version',p.version,
  'effective_from',greatest(p.valid_from,d.valid_from),
  'effective_until',CASE WHEN p.valid_until IS NULL THEN d.valid_until WHEN d.valid_until IS NULL THEN p.valid_until ELSE least(p.valid_until,d.valid_until) END,
  'is_current',current_match);
END $$;
ALTER FUNCTION farm.collection_control_context(uuid) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_control_context(uuid),farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer) FROM PUBLIC;
DO $$ DECLARE role_name text; BEGIN
 FOREACH role_name IN ARRAY ARRAY['huahai_farm_runtime','huahai_mqtt','huahai_worker','huahai_admin_data_rpc_owner','huahai_channel_read_rpc_owner','huahai_farm_water_read_owner'] LOOP
  IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
   EXECUTE format('GRANT USAGE ON SCHEMA farm TO %I',role_name);
   EXECUTE format('GRANT EXECUTE ON FUNCTION farm.collection_revision_for(uuid),farm.collection_control_context(uuid),farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamptz,integer) TO %I',role_name);
  END IF;
 END LOOP;
END $$;

-- 合法normal配置保存的技术后继；不造业务身份、不改业务时段或资格。
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['physical_sensor_assets','collection_resources','collection_changes','gateway_deployment_periods','sensor_installation_periods','sensor_channel_instances'] LOOP
  EXECUTE format('CREATE POLICY collection_config_reader ON farm.%I FOR SELECT TO huahai_admin_data_rpc_owner USING(true)',t);
  EXECUTE format('GRANT SELECT ON farm.%I TO huahai_admin_data_rpc_owner',t);
 END LOOP;
END $$;
CREATE POLICY collection_config_ci_insert ON farm.sensor_channel_instances FOR INSERT TO huahai_admin_data_rpc_owner WITH CHECK(creation_basis='CONFIG_SAVE');
CREATE POLICY collection_config_resource_update ON farm.collection_resources FOR UPDATE TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(true);
GRANT INSERT ON farm.sensor_channel_instances TO huahai_admin_data_rpc_owner;
GRANT UPDATE(version,control_generation,control_paused,updated_at) ON farm.collection_resources TO huahai_admin_data_rpc_owner;
GRANT EXECUTE ON FUNCTION farm.collection_channel_semantic(jsonb,text,text) TO huahai_admin_data_rpc_owner;
CREATE FUNCTION farm.collection_ci_creator_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.creation_basis='CONFIG_SAVE' AND current_user<>'huahai_admin_data_rpc_owner' THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TRUSTED_CONFIGURATION_REQUIRED'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION farm.collection_ci_creator_guard() FROM PUBLIC;
CREATE TRIGGER collection_ci_creator BEFORE INSERT ON farm.sensor_channel_instances FOR EACH ROW EXECUTE FUNCTION farm.collection_ci_creator_guard();
CREATE FUNCTION farm.collection_reconcile_saved_configuration(target uuid,revision_ref bigint) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot,iam AS $$
DECLARE actor uuid;config iot.sensor_configuration_versions%ROWTYPE;org uuid;installation farm.sensor_installation_periods%ROWTYPE;
DECLARE device jsonb;channel jsonb;semantic_value jsonb;prior farm.sensor_channel_instances%ROWTYPE;
DECLARE added integer:=0;changed_assets uuid[]:='{}';asset uuid;
BEGIN
 SELECT actor_id INTO actor FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid()
  AND transaction_id=txid_current() AND action='gateway.update';
 IF actor IS NULL THEN RETURN 0; END IF;
 PERFORM iam.require_capability('gateway.update');
 IF NOT iam.capability_allows_gateway(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO config FROM iot.sensor_configuration_versions WHERE gateway_id=target AND revision=revision_ref;
 IF NOT FOUND OR config.created_by<>actor THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TRUSTED_CONFIGURATION_REQUIRED'; END IF;
 SELECT organization_id INTO org FROM iot.stations WHERE station_id=config.station_id;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||org::text,0));
 FOR installation IN SELECT p.* FROM farm.sensor_installation_periods p WHERE p.gateway_id=target AND p.organization_id=org
  AND p.version=(SELECT timeline_version FROM farm.collection_resources WHERE kind='SENSOR' AND id=p.physical_asset_id)
  AND p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now()) ORDER BY p.physical_asset_id
 LOOP
  SELECT value INTO device FROM jsonb_array_elements(config.canonical_payload::jsonb->'devices') WHERE value->>'asset_id'=installation.technical_asset_id;
  IF device IS NULL THEN CONTINUE; END IF;
  FOR channel IN SELECT value FROM jsonb_array_elements(device->'channels') LOOP
   semantic_value:=farm.collection_channel_semantic(config.canonical_payload::jsonb,device->>'asset_id',channel->>'channel_id');
   IF NOT EXISTS(SELECT 1 FROM iot.sensor_configuration_channel_identity c WHERE c.channel_id=channel->>'channel_id'
    AND c.gateway_id=target AND c.asset_id=device->>'asset_id' AND c.max_binding_revision>=(channel->>'binding_revision')::bigint
    AND c.semantic=semantic_value) THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TRUSTED_CONFIGURATION_REQUIRED'; END IF;
   IF EXISTS(SELECT 1 FROM farm.sensor_channel_instances c WHERE c.physical_asset_id=installation.physical_asset_id
    AND c.gateway_id=target AND c.technical_asset_id=device->>'asset_id' AND c.channel_id=channel->>'channel_id'
    AND c.binding_revision=(channel->>'binding_revision')::bigint AND c.semantic=semantic_value
    AND (installation.channel_instance_ids @> to_jsonb(ARRAY[c.channel_instance_id::text]) OR farm.collection_same_installation_basis(c.installation_basis_change_id,installation.basis_change_id))) THEN CONTINUE; END IF;
   SELECT * INTO prior FROM farm.sensor_channel_instances c WHERE c.physical_asset_id=installation.physical_asset_id
    AND c.gateway_id=target AND c.technical_asset_id=device->>'asset_id'
    AND (c.channel_id=channel->>'channel_id' OR c.channel_key=channel->>'channel_key')
    AND c.metric_code=(semantic_value#>>'{output,metric_code}')::integer
    ORDER BY (c.channel_id=channel->>'channel_id') DESC,c.created_at DESC,c.channel_instance_id DESC LIMIT 1;
   INSERT INTO farm.sensor_channel_instances(organization_id,physical_asset_id,gateway_id,technical_asset_id,point_id,
    channel_id,binding_revision,config_revision,config_hash,metric_code,channel_key,unit,semantic,predecessor_id,
    technical_created_by,creation_basis,installation_basis_change_id)
   VALUES(org,installation.physical_asset_id,target,device->>'asset_id',device->>'point_id',channel->>'channel_id',
    (channel->>'binding_revision')::bigint,revision_ref,config.payload_hash,(semantic_value#>>'{output,metric_code}')::integer,
    channel->>'channel_key',semantic_value#>>'{output,unit}',semantic_value,prior.channel_instance_id,actor,'CONFIG_SAVE',installation.basis_change_id);
   added:=added+1;
   IF NOT installation.physical_asset_id=ANY(changed_assets) THEN changed_assets:=array_append(changed_assets,installation.physical_asset_id); END IF;
  END LOOP;
 END LOOP;
 IF added>0 THEN
  PERFORM 1 FROM farm.collection_resources WHERE organization_id=org AND
   (kind='GATEWAY' AND id=target OR kind='SENSOR' AND id=ANY(changed_assets)) ORDER BY kind,id FOR UPDATE;
  UPDATE farm.collection_resources SET version=version+1,control_generation=control_generation+1,control_paused=true,updated_at=clock_timestamp()
   WHERE organization_id=org AND kind='GATEWAY' AND id=target;
  FOREACH asset IN ARRAY changed_assets LOOP
   UPDATE farm.collection_resources SET version=version+1,updated_at=clock_timestamp() WHERE organization_id=org AND kind='SENSOR' AND id=asset;
  END LOOP;
 END IF;
 RETURN added;
END $$;
ALTER FUNCTION farm.collection_reconcile_saved_configuration(uuid,bigint) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION farm.collection_reconcile_saved_configuration(uuid,bigint) FROM PUBLIC;

COMMIT;
