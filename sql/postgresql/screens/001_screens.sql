\set ON_ERROR_STOP on
-- Versioned per-base screens; no historical telemetry migration or publication.
-- Requires existing admin foundation/RPCs and screens/000_iam_isolation.sql.
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE iot.screen_configuration_state (
  kind TEXT NOT NULL CHECK(kind IN ('station','organization')),
  target_id UUID NOT NULL,
  station_id UUID REFERENCES iot.stations(station_id),
  organization_id UUID REFERENCES iot.organizations(organization_id),
  version BIGINT NOT NULL CHECK(version>0),
  state JSONB NOT NULL CHECK(jsonb_typeof(state)='object'),
  PRIMARY KEY(kind,target_id),
  CHECK((kind='station' AND station_id=target_id AND organization_id IS NULL)
     OR (kind='organization' AND organization_id=target_id AND station_id IS NULL))
);
ALTER TABLE iot.screen_configuration_state OWNER TO huahai_schema_owner;
ALTER TABLE iot.screen_configuration_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.screen_configuration_state FORCE ROW LEVEL SECURITY;
CREATE POLICY screen_state_scope ON iot.screen_configuration_state
 FOR ALL TO huahai_admin_data_rpc_owner
 USING(CASE WHEN kind='station' THEN iam.capability_allows_station(station_id)
 ELSE iam.capability_allows(organization_id,NULL) END)
 WITH CHECK(CASE WHEN kind='station' THEN iam.capability_allows_station(station_id)
 ELSE iam.capability_allows(organization_id,NULL) END);
GRANT SELECT,INSERT,UPDATE ON iot.screen_configuration_state TO huahai_admin_data_rpc_owner;
REVOKE ALL ON iot.screen_configuration_state FROM PUBLIC,huahai_admin_login;

INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required)
VALUES ('screen:read','screen','read','NORMAL',false),('screen:configure','screen','configure','NORMAL',false),
 ('screen:publish','screen','publish','NORMAL',false),('screen:template-manage','screen','template-manage','NORMAL',false)
ON CONFLICT(permission_code) DO NOTHING;
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT r.role_id,p.permission_id FROM iam.roles r CROSS JOIN iam.permissions p
WHERE (p.permission_code='screen:read' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','AUDITOR','ORG_ADMIN','STATION_OPERATOR','VIEWER'))
 OR (p.permission_code IN ('screen:configure','screen:publish','screen:template-manage') AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN'))
ON CONFLICT DO NOTHING;

-- Preserve the installed action map, extending only the screen namespace.
ALTER FUNCTION iam.permission_for_admin_action(TEXT) RENAME TO permission_for_admin_action_before_screens;
CREATE FUNCTION iam.permission_for_admin_action(target_action TEXT)
RETURNS TEXT LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog,iam AS $$
 SELECT CASE target_action
 WHEN 'screen.configure' THEN 'screen:configure'
 WHEN 'screen.template.manage' THEN 'screen:template-manage'
 ELSE iam.permission_for_admin_action_before_screens(target_action) END
$$;
ALTER FUNCTION iam.permission_for_admin_action(TEXT) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.permission_for_admin_action(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.permission_for_admin_action(TEXT) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.screen_assert(kind_value TEXT,target UUID,writing BOOLEAN)
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID; org UUID; required_permission TEXT;
BEGIN
 IF kind_value NOT IN ('station','organization') THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 actor:=iam.require_capability(CASE WHEN kind_value='station' THEN CASE WHEN writing THEN 'screen.configure' ELSE 'station.read' END ELSE CASE WHEN writing THEN 'screen.template.manage' ELSE 'organization.read' END END);
 required_permission:=CASE WHEN writing THEN CASE WHEN kind_value='organization' THEN 'screen:template-manage' ELSE 'screen:configure' END ELSE 'screen:read' END;
 IF NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
 AND r.status='ACTIVE' AND p.permission_code=required_permission) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
 IF kind_value='station' THEN
  SELECT organization_id INTO org FROM iot.stations WHERE station_id=target AND status='ACTIVE';
  IF org IS NULL OR NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  -- Historical scope rows mean restricted, even when all grants expired.
  IF EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor)
    AND NOT EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor AND station_id=target AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
 ELSE org:=target;
 END IF;
 -- AUDITOR contributes global read only, even combined with a configuration role.
 IF writing AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
  AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
  AND NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=actor
   AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.organizations WHERE organization_id=org AND status='ACTIVE') OR NOT iam.capability_allows(org,CASE WHEN kind_value='station' THEN target ELSE NULL END) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 RETURN actor;
END $$;

-- Catalog uses the device-reported version, never assumes a desired config was applied.
CREATE FUNCTION admin_rpc.screen_channel_catalog(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE result JSONB;
BEGIN
 IF to_regclass('iot.sensor_configuration_versions') IS NULL THEN RETURN '[]'::jsonb; END IF;
 EXECUTE $catalog$
 SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',g.gateway_id,'channel_id',ch->>'channel_id',
 'asset_id',device->>'asset_id','point_id',device->>'point_id','metric_code',(o->>'metric_code')::int,
 'unit',o->>'unit','name',coalesce(m.name,o->>'channel_key'),'config_revision',v.revision,
 'binding_revision',(ch->>'binding_revision')::bigint) ORDER BY g.gateway_id,ch->>'channel_id'),'[]'::jsonb)
 FROM iot.gateways g JOIN iot.sensor_configuration_state st USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=st.reported_revision
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
 CROSS JOIN LATERAL jsonb_array_elements(device->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(device->'template'->'outputs') o
 LEFT JOIN iot.metric_definitions m ON m.code=(o->>'metric_code')::int
 WHERE g.station_id=$1 AND g.auth_status='ACTIVE' AND v.station_id=g.station_id AND v.node_id=g.node_id
 AND st.reported_hash=v.payload_hash AND (device->>'enabled')::boolean AND (ch->>'enabled')::boolean
 AND o->>'channel_key'=ch->>'channel_key'
 $catalog$ INTO result USING target;
 RETURN result;
END $$;
CREATE FUNCTION admin_rpc.screen_channels(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.screen_assert('station',target,false);
 RETURN admin_rpc.screen_channel_catalog(target);
END $$;

CREATE FUNCTION admin_rpc.screen_validate_config(config JSONB,target UUID)
RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE item JSONB; key_value TEXT; channel JSONB; catalog JSONB;
BEGIN
 IF jsonb_typeof(config) IS DISTINCT FROM 'object' OR config->>'schema_version' IS DISTINCT FROM '1'
 OR EXISTS(SELECT 1 FROM unnest(ARRAY['title','company_name','footer','theme','font_size','layout']) key WHERE jsonb_typeof(config->key) IS DISTINCT FROM 'string')
 OR EXISTS(SELECT 1 FROM unnest(ARRAY['schema_version','refresh_seconds','trend_hours']) key WHERE jsonb_typeof(config->key) IS DISTINCT FROM 'number')
 OR config->>'theme' NOT IN ('ocean','forest','slate') OR config->>'font_size' NOT IN ('normal','large')
 OR config->>'layout' NOT IN ('standard','wide') OR config->>'refresh_seconds' NOT IN ('15','30','60')
 OR config->>'trend_hours' NOT IN ('1','6','24') OR length(config->>'title') NOT BETWEEN 1 AND 100
 OR length(config->>'company_name')>100 OR length(config->>'footer')>200
 OR jsonb_typeof(config->'modules') IS DISTINCT FROM 'array' OR jsonb_array_length(config->'modules')>7
 OR jsonb_typeof(config->'metric_codes') IS DISTINCT FROM 'array' OR jsonb_array_length(config->'metric_codes')>32
 OR NOT config ?& ARRAY['schema_version','title','company_name','footer','theme','font_size','layout','modules','metric_codes','refresh_seconds','trend_hours']
 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 FOR key_value IN SELECT jsonb_object_keys(config) LOOP
  IF key_value<>ALL(ARRAY['schema_version','title','company_name','footer','theme','font_size','layout','modules','metric_codes','channel_refs','refresh_seconds','trend_hours']) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM jsonb_array_elements(config->'modules') v GROUP BY v HAVING count(*)>1) OR EXISTS(SELECT 1 FROM jsonb_array_elements(config->'metric_codes') v GROUP BY v HAVING count(*)>1) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 FOR item IN SELECT * FROM jsonb_array_elements(config->'modules') LOOP
  IF jsonb_typeof(item) IS DISTINCT FROM 'string' OR item#>>'{}' NOT IN ('overview','metrics','trends','devices','alerts','inspections','advice') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 END LOOP;
 IF config ? 'channel_refs' THEN
  IF jsonb_typeof(config->'channel_refs') IS DISTINCT FROM 'array' OR jsonb_array_length(config->'channel_refs')>64 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
  catalog:=CASE WHEN target IS NULL THEN '[]'::jsonb ELSE admin_rpc.screen_channel_catalog(target) END;
  FOR channel IN SELECT * FROM jsonb_array_elements(config->'channel_refs') LOOP
   IF jsonb_typeof(channel) IS DISTINCT FROM 'object' OR NOT channel ?& ARRAY['gateway_id','channel_id']
   OR (SELECT count(*) FROM jsonb_object_keys(channel))<>2
   OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(catalog) c WHERE c->>'gateway_id'=channel->>'gateway_id' AND c->>'channel_id'=channel->>'channel_id') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_RESOURCE_UNAVAILABLE'; END IF;
  END LOOP;
 END IF;
 FOR item IN SELECT * FROM jsonb_array_elements(config->'metric_codes') LOOP
  IF jsonb_typeof(item) IS DISTINCT FROM 'number' OR item::text !~ '^[0-9]{5}$' OR target IS NULL OR NOT EXISTS(SELECT 1 FROM iot.sensors s JOIN iot.gateways g USING(gateway_id)
   WHERE g.station_id=target AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND s.metric_code=(item#>>'{}')::integer) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_RESOURCE_UNAVAILABLE'; END IF;
 END LOOP;
END $$;

CREATE FUNCTION admin_rpc.screen_get(kind_value TEXT,target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE result JSONB;
BEGIN
 PERFORM admin_rpc.screen_assert(kind_value,target,false);
 SELECT state INTO result FROM iot.screen_configuration_state WHERE kind=kind_value AND target_id=target;
 RETURN result;
END $$;

CREATE FUNCTION admin_rpc.screen_save(kind_value TEXT,target UUID,expected BIGINT,payload JSONB,action_value TEXT,reason TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID; current_row iot.screen_configuration_state; previous JSONB; rev JSONB; n INTEGER; org UUID; result JSONB; chosen TEXT;
BEGIN
 actor:=admin_rpc.screen_assert(kind_value,target,true);
 IF reason IS NULL OR payload IS NULL OR expected IS NULL OR action_value IS NULL OR length(btrim(reason)) NOT BETWEEN 1 AND 500 OR octet_length(payload::text)>1048576 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 IF action_value NOT IN ('screen.configure','screen.publish','screen.rollback','screen.status','screen.template.configure','screen.template.publish')
 OR (kind_value='organization')<>(action_value LIKE 'screen.template.%') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 IF action_value IN ('screen.publish','screen.rollback','screen.template.publish') AND NOT EXISTS(
 SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()) AND r.status='ACTIVE' AND p.permission_code='screen:publish') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
 SELECT * INTO current_row FROM iot.screen_configuration_state WHERE kind=kind_value AND target_id=target FOR UPDATE;
 IF coalesce(current_row.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 previous:=current_row.state;
 IF kind_value='station' THEN
  SELECT organization_id INTO org FROM iot.stations WHERE station_id=target;
  IF payload#>>'{screen,station_id}' IS DISTINCT FROM target::text OR payload#>>'{screen,slug}' IS DISTINCT FROM target::text
    OR payload#>>'{screen,organization_id}' IS DISTINCT FROM org::text OR payload#>>'{screen,status}' IS NULL OR payload#>>'{screen,status}' NOT IN ('ACTIVE','DISABLED') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
  PERFORM admin_rpc.screen_validate_config(payload#>'{draft,config}',target);
  chosen:=payload#>>'{screen,published_revision_id}';
 ELSE
  org:=target;
  PERFORM admin_rpc.screen_validate_config(payload->'config',NULL);
  chosen:=payload->>'published_revision_id';
 END IF;
 IF jsonb_typeof(payload->'revisions') IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 -- Existing snapshots are append-only, including their author/time/hash.
 n:=coalesce(jsonb_array_length(previous->'revisions'),0);
 IF jsonb_array_length(payload->'revisions')<n OR jsonb_array_length(payload->'revisions')>n+1 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE'; END IF;
 IF n>0 THEN FOR i IN 0..n-1 LOOP
  IF payload->'revisions'->i IS DISTINCT FROM previous->'revisions'->i THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE'; END IF;
 END LOOP; END IF;
 IF chosen IS NOT NULL AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(payload->'revisions') r WHERE r->>'revision_id'=chosen) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 IF jsonb_array_length(payload->'revisions')=n+1 THEN
  IF action_value NOT IN ('screen.publish','screen.rollback','screen.template.publish') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
  rev:=payload->'revisions'->n;
  IF rev->>'published_by' IS DISTINCT FROM actor::text OR (rev->>'revision_no')::int IS DISTINCT FROM n+1 OR rev->>'revision_id' IS NULL OR rev->>'revision_id' IS DISTINCT FROM chosen THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
  IF EXISTS(SELECT 1 FROM jsonb_array_elements(coalesce(previous->'revisions','[]'::jsonb)) r WHERE r->>'revision_id'=rev->>'revision_id') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE'; END IF;
  PERFORM admin_rpc.screen_validate_config(rev->'config',CASE WHEN kind_value='station' THEN target ELSE NULL END);
 ELSIF chosen IS DISTINCT FROM (CASE WHEN kind_value='station' THEN previous#>>'{screen,published_revision_id}' ELSE previous->>'published_revision_id' END) THEN
  RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE';
 END IF;
 result:=jsonb_set(payload,'{storage_version}',to_jsonb(expected+1));
 INSERT INTO iot.screen_configuration_state(kind,target_id,station_id,organization_id,version,state)
 VALUES(kind_value,target,CASE WHEN kind_value='station' THEN target ELSE NULL END,CASE WHEN kind_value='organization' THEN target ELSE NULL END,expected+1,result)
 ON CONFLICT(kind,target_id) DO UPDATE SET version=excluded.version,state=excluded.state;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key',action_value,'audit_event',jsonb_build_object('trace_id',gen_random_uuid(),'organization_id',org,'station_id',CASE WHEN kind_value='station' THEN target ELSE NULL END,'reason_code',reason,'occurred_at',now())),'screen',target::text,previous,result);
 RETURN result;
END $$;

ALTER FUNCTION admin_rpc.screen_channel_catalog(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.screen_channels(UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_catalog(UUID),admin_rpc.screen_channels(UUID) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.screen_channels(UUID) TO huahai_admin_login;
ALTER FUNCTION admin_rpc.screen_assert(TEXT,UUID,BOOLEAN) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.screen_validate_config(JSONB,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.screen_get(TEXT,UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.screen_save(TEXT,UUID,BIGINT,JSONB,TEXT,TEXT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_assert(TEXT,UUID,BOOLEAN),admin_rpc.screen_validate_config(JSONB,UUID),admin_rpc.screen_get(TEXT,UUID),admin_rpc.screen_save(TEXT,UUID,BIGINT,JSONB,TEXT,TEXT) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION admin_rpc.screen_get(TEXT,UUID),admin_rpc.screen_save(TEXT,UUID,BIGINT,JSONB,TEXT,TEXT) TO huahai_admin_login;
COMMIT;
