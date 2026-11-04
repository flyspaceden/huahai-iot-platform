-- 只读最后保存的DEVICE联调预警；不初始化、不评估、不回写旧大屏状态。
BEGIN;
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_water_read_owner') THEN
  CREATE ROLE huahai_farm_water_read_owner NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
END $$;
ALTER ROLE huahai_farm_water_read_owner NOLOGIN NOINHERIT NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
GRANT USAGE ON SCHEMA farm,iot,iam TO huahai_farm_water_read_owner;
GRANT EXECUTE ON FUNCTION farm.actor(),farm.company(),farm.can_read_unit(uuid),
 iam.capability_allows(uuid,uuid),iam.capability_allows_station(uuid),iam.capability_allows_gateway(uuid)
 TO huahai_farm_water_read_owner;
GRANT SELECT ON farm.business_users,farm.company_memberships,farm.member_scopes,
 farm.production_units,farm.unit_point_bindings TO huahai_farm_water_read_owner;
GRANT SELECT ON iot.organizations,iot.stations,iot.gateways,iot.sensor_configuration_versions
 TO huahai_farm_water_read_owner;
DROP POLICY IF EXISTS farm_water_company ON iot.organizations;
CREATE POLICY farm_water_company ON iot.organizations FOR SELECT TO huahai_farm_water_read_owner
 USING(organization_id=farm.company());
DROP POLICY IF EXISTS farm_water_station ON iot.stations;
CREATE POLICY farm_water_station ON iot.stations FOR SELECT TO huahai_farm_water_read_owner
 USING(organization_id=farm.company());
CREATE OR REPLACE FUNCTION farm.water_monitor_station_visible(target uuid,whole_station boolean)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS(SELECT 1 FROM iot.stations st JOIN iot.organizations o USING(organization_id)
 JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND m.user_id=farm.actor()
 JOIN farm.business_users bu ON bu.user_id=m.user_id AND bu.status='ACTIVE'
 WHERE st.station_id=target AND st.organization_id=farm.company() AND st.status='ACTIVE' AND st.source_type='DEVICE'
 AND o.status='ACTIVE' AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(
  SELECT 1 FROM farm.member_scopes s WHERE s.membership_id=m.membership_id
  AND s.organization_id=farm.company() AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
  AND (s.station_id=target OR NOT whole_station AND EXISTS(
   SELECT 1 FROM farm.production_units u WHERE u.station_id=target AND u.organization_id=farm.company()
   AND (u.group_id=s.group_id OR u.unit_id=s.unit_id))))))
$$;
ALTER FUNCTION farm.water_monitor_station_visible(uuid,boolean) OWNER TO huahai_farm_water_read_owner;
REVOKE ALL ON FUNCTION farm.water_monitor_station_visible(uuid,boolean) FROM PUBLIC;
DROP POLICY IF EXISTS farm_water_gateway ON iot.gateways;
CREATE POLICY farm_water_gateway ON iot.gateways FOR SELECT TO huahai_farm_water_read_owner
 USING(farm.water_monitor_station_visible(station_id,false));
DROP POLICY IF EXISTS farm_water_config ON iot.sensor_configuration_versions;
CREATE POLICY farm_water_config ON iot.sensor_configuration_versions FOR SELECT TO huahai_farm_water_read_owner
 USING(farm.water_monitor_station_visible(station_id,false));
-- 原024是可选依赖；缺表时RPC明确NOT_CONFIGURED，绝不创建替代源表。
DO $$ BEGIN
 IF to_regclass('iot.water_monitor_commissioning') IS NOT NULL THEN
  EXECUTE 'GRANT SELECT ON iot.water_monitor_commissioning TO huahai_farm_water_read_owner';
  EXECUTE 'DROP POLICY IF EXISTS farm_water_saved ON iot.water_monitor_commissioning';
  EXECUTE 'CREATE POLICY farm_water_saved ON iot.water_monitor_commissioning FOR SELECT TO huahai_farm_water_read_owner USING(farm.water_monitor_station_visible(station_id,false))';
 END IF;
END $$;
CREATE OR REPLACE FUNCTION farm.water_monitor_saved(selected_unit uuid,selected_station uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE doc jsonb;event jsonb;rule jsonb;binding jsonb;point_value text;basis text;
 event_at timestamptz;configured_at timestamptz;result jsonb;events jsonb:='[]'::jsonb;
 config_rev bigint;binding_rev bigint;
BEGIN
 IF NOT farm.water_monitor_station_visible(selected_station,selected_unit IS NULL)
 OR (selected_unit IS NOT NULL AND (NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(
  SELECT 1 FROM farm.production_units u WHERE u.unit_id=selected_unit AND u.station_id=selected_station
  AND u.organization_id=farm.company()))) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 result:=jsonb_build_object('state','NOT_CONFIGURED','unit_id',selected_unit,'station_id',selected_station,
  'source_type','DEVICE','data_truth','FIELD_UNVERIFIED','purpose','COMMISSIONING',
  'evaluation_mode','ON_REFRESH','read_only',true,'config_version',NULL,'state_version',NULL,
  'saved_at',NULL,'items','[]'::jsonb,'history_complete',false,'retention_limit',100,
  'has_more',false,'next_cursor',NULL);
 IF to_regclass('iot.water_monitor_commissioning') IS NULL THEN
  RETURN result||jsonb_build_object('reason_code','SOURCE_NOT_INSTALLED');
 END IF;
 EXECUTE 'SELECT jsonb_build_object(''version'',version,''state_version'',state_version,
  ''config'',config,''state'',state,''updated_at'',updated_at)
  FROM iot.water_monitor_commissioning WHERE station_id=$1 AND purpose=''COMMISSIONING'''
 INTO doc USING selected_station;
 IF doc IS NULL OR jsonb_typeof(doc->'config')<>'object' THEN
  RETURN result||jsonb_build_object('reason_code','MONITOR_NOT_CONFIGURED');
 END IF;
 BEGIN configured_at:=(doc#>>'{config,configured_at}')::timestamptz;
 EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN configured_at:=NULL; END;
 FOR event IN SELECT e.value FROM jsonb_array_elements(
  CASE WHEN jsonb_typeof(doc#>'{state,events}')='array' THEN doc#>'{state,events}' ELSE '[]'::jsonb END
 ) WITH ORDINALITY e(value,n) WHERE n>greatest(0,jsonb_array_length(
  CASE WHEN jsonb_typeof(doc#>'{state,events}')='array' THEN doc#>'{state,events}' ELSE '[]'::jsonb END)-100)
 ORDER BY n LOOP
  point_value:=NULL;basis:='UNRESOLVED_POINT';config_rev:=NULL;binding_rev:=NULL;
  BEGIN event_at:=(event->>'first_seen_at')::timestamptz;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN event_at:=NULL; END;
  -- 旧事件没有冻结point；仅当前配置时期内的精确物理通道能证明其来源。
  IF configured_at IS NOT NULL AND event_at>=configured_at THEN
   FOR rule IN SELECT value FROM jsonb_array_elements(
    CASE WHEN jsonb_typeof(doc#>'{config,rules}')='array' THEN doc#>'{config,rules}' ELSE '[]'::jsonb END
   ) LOOP
    binding:=rule->'binding';
    IF binding->>'gateway_id'=event->>'gateway_id' AND binding->>'channel_id'=event->>'channel_id' THEN
     SELECT d->>'point_id' INTO point_value FROM iot.sensor_configuration_versions v
     JOIN iot.gateways g ON g.gateway_id=v.gateway_id AND g.station_id=v.station_id
     CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
     CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
     WHERE v.station_id=selected_station AND v.gateway_id::text=binding->>'gateway_id'
      AND v.revision::text=binding->>'config_revision' AND v.node_id=g.node_id
      AND c->>'channel_id'=binding->>'channel_id' AND c->>'binding_revision'=binding->>'binding_revision'
     LIMIT 1;
     IF point_value IS NOT NULL THEN
      basis:='FROZEN_CHANNEL_POINT';config_rev:=(binding->>'config_revision')::bigint;
      binding_rev:=(binding->>'binding_revision')::bigint;
     END IF;
     EXIT;
    END IF;
   END LOOP;
  END IF;
  IF selected_unit IS NOT NULL AND NOT EXISTS(SELECT 1 FROM farm.unit_point_bindings b
   WHERE b.organization_id=farm.company() AND b.station_id=selected_station AND b.unit_id=selected_unit
    AND b.point_id::text=point_value AND b.valid_from<=event_at
    AND (b.valid_until IS NULL OR b.valid_until>event_at)) THEN CONTINUE; END IF;
  events:=events||jsonb_build_array(jsonb_build_object('event_id',event->'id','kind',event->'kind',
   'label',event->'label','message',event->'detail','status',event->'status',
   'triggered_at',event->'first_seen_at','resolved_at',event->'resolved_at',
   'evidence',jsonb_build_object('point_id',point_value,'gateway_id',event->'gateway_id',
    'channel_id',event->'channel_id','config_revision',config_rev,'binding_revision',binding_rev,
    'association_basis',basis)));
 END LOOP;
 RETURN result||jsonb_build_object('state','AVAILABLE','config_version',doc->'version',
  'state_version',doc->'state_version','saved_at',doc->'updated_at','items',events);
END $$;
ALTER FUNCTION farm.water_monitor_saved(uuid,uuid) OWNER TO huahai_farm_water_read_owner;
REVOKE ALL ON FUNCTION farm.water_monitor_saved(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.water_monitor_saved(uuid,uuid) TO huahai_farm_runtime;
COMMIT;
