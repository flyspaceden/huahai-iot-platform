-- 前向收口：runtime缺租户拒绝；操作历史按原塘读，设备写仍核当前塘。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE OR REPLACE FUNCTION farm.collection_pond_assignment(target uuid,observed timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE plan farm.gateway_pond_targets%ROWTYPE;deployed farm.gateway_deployment_periods%ROWTYPE;first_move timestamptz;org uuid;
DECLARE legacy_unit uuid;legacy_from timestamptz;expected_points integer;known_points integer;distinct_units integer;matches integer;
BEGIN
 SELECT s.organization_id INTO org FROM iot.gateways g JOIN iot.stations s USING(station_id) WHERE g.gateway_id=target;
 IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime' OR current_setting('role',true)='huahai_farm_runtime') AND org IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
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

CREATE OR REPLACE FUNCTION farm.collection_initial_binding(kind text,identifier uuid,at_time timestamptz) RETURNS jsonb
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
 IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime' OR current_setting('role',true)='huahai_farm_runtime') AND binding.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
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

CREATE OR REPLACE FUNCTION farm.collection_pond_target(gateway uuid,technical_asset text,at_time timestamptz) RETURNS jsonb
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
  IF (farm.company() IS NOT NULL OR session_user='huahai_farm_runtime' OR current_setting('role',true)='huahai_farm_runtime') AND asset.organization_id IS DISTINCT FROM farm.company() THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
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

CREATE OR REPLACE FUNCTION admin_rpc.pond_request_guard(selected_unit uuid,resource_kind text,identifier text,action_value text,writing boolean,expected_actor uuid DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE actor uuid;item jsonb;assigned jsonb;gateway uuid;operation farm.pond_operation_targets%ROWTYPE;historical boolean:=false;
BEGIN
 actor:=iam.require_capability(action_value);
 IF expected_actor IS NOT NULL AND actor<>expected_actor THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_REQUIRED'; END IF;
 item:=farm.pond_admin_unit(selected_unit,actor);
 IF item IS NULL OR NOT iam.capability_allows_station((item->>'station_id')::uuid) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF writing THEN
  IF item->>'status'<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_TARGET_INACTIVE'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||(item->>'organization_id'),0));
 END IF;
 IF resource_kind='UNIT' THEN
  IF identifier IS DISTINCT FROM selected_unit::text THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF resource_kind='STATION' THEN
  IF identifier IS DISTINCT FROM item->>'station_id' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF resource_kind='GATEWAY' THEN
  SELECT g.gateway_id INTO gateway FROM iot.gateways g WHERE g.gateway_id::text=identifier OR g.gateway_code=identifier;
 ELSIF resource_kind='SENSOR' THEN
  SELECT s.gateway_id INTO gateway FROM iot.sensors s WHERE s.sensor_id::text=identifier OR s.sensor_code=identifier;
 ELSIF resource_kind IN('MQTT_REQUEST','APP_DEPLOYMENT','DIAGNOSTIC','ADDRESS') THEN
  SELECT * INTO operation FROM farm.pond_operation_targets p
   WHERE p.operation_kind=resource_kind AND p.operation_id::text=identifier;
  IF operation.operation_id IS NULL OR operation.unit_id<>selected_unit
   OR operation.organization_id IS DISTINCT FROM (item->>'organization_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  gateway:=operation.gateway_id;historical:=NOT writing;
 ELSE RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF resource_kind NOT IN('UNIT','STATION') AND NOT historical THEN
  assigned:=farm.collection_pond_assignment(gateway,clock_timestamp());
  IF assigned IS NULL OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
   OR assigned->>'unit_id' IS DISTINCT FROM selected_unit::text
   OR assigned->>'organization_id' IS DISTINCT FROM item->>'organization_id' THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 END IF;
 PERFORM set_config('farm.request_unit_id',selected_unit::text,true),
  set_config('farm.request_admin_id',actor::text,true),
  set_config('farm.request_gateway_id',coalesce(gateway::text,''),true),
  set_config('farm.request_read_operation_kind',CASE WHEN historical THEN resource_kind ELSE '' END,true),
  set_config('farm.request_read_operation_id',CASE WHEN historical THEN identifier ELSE '' END,true);
 RETURN item||jsonb_build_object('gateway_id',gateway,'historical_operation_read',historical);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.pond_can_gateway(target uuid,action text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE assigned jsonb;selected_unit uuid;operation_kind text;operation_id text;
BEGIN
 selected_unit:=nullif(current_setting('farm.request_unit_id',true),'')::uuid;
 operation_kind:=current_setting('farm.request_read_operation_kind',true);
 operation_id:=current_setting('farm.request_read_operation_id',true);
 IF selected_unit IS NOT NULL AND action IN('gateway.read','sensor.read','telemetry.read')
  AND EXISTS(SELECT 1 FROM farm.pond_operation_targets p WHERE p.operation_kind=operation_kind
   AND p.operation_id::text=operation_id AND p.unit_id=selected_unit AND p.gateway_id=target) THEN
  BEGIN PERFORM admin_rpc.require_pond(selected_unit,action);RETURN true;
  EXCEPTION WHEN raise_exception THEN RETURN false; END;
 END IF;
 assigned:=farm.collection_pond_assignment(target,clock_timestamp());
 IF assigned IS NULL OR assigned->>'resolution_state' IS DISTINCT FROM 'RESOLVED'
  OR selected_unit IS NOT NULL AND assigned->>'unit_id' IS DISTINCT FROM selected_unit::text THEN RETURN false; END IF;
 BEGIN
  PERFORM admin_rpc.require_pond((assigned->>'unit_id')::uuid,action);RETURN true;
 EXCEPTION WHEN raise_exception THEN RETURN false; END;
END $$;
CREATE TRIGGER pond_operation_company BEFORE INSERT ON farm.pond_operation_targets
 FOR EACH ROW EXECUTE FUNCTION farm.collection_gateway_company_guard();
COMMIT;
