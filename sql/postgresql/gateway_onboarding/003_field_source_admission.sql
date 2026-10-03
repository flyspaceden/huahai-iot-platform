-- First field-device admission for an empty, actively managed station only.
-- No historical conversion. FIELD_UNVERIFIED/acceptance flags are unchanged.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='2min';
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.gateway_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid)'::regprocedure);
 marker:='bundle iot.gateway_install_bundles%ROWTYPE;';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '003 onboarding declaration baseline mismatch'; END IF;
 definition:=replace(definition,marker,marker||E'\n field_station iot.stations%ROWTYPE; field_org iot.organizations%ROWTYPE; field_gateway iot.gateways%ROWTYPE; field_before jsonb; field_after jsonb;');
 marker:='  request_value:=admin_rpc.mqtt_submit';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '003 onboarding prepare baseline mismatch'; END IF;
 definition:=replace(definition,marker,$admit$
  -- Existing gateway/session lock is held. Lock station then organization;
  -- all eligibility, source/audit changes and MQTT submission share this transaction.
  SELECT * INTO field_station FROM iot.stations WHERE station_id=s.station_id FOR UPDATE;
  SELECT * INTO field_org FROM iot.organizations WHERE organization_id=field_station.organization_id FOR SHARE;
  SELECT * INTO field_gateway FROM iot.gateways WHERE gateway_id=s.gateway_id FOR UPDATE;
  IF field_station.station_id IS NULL OR field_org.organization_id IS NULL OR field_gateway.gateway_id IS NULL
    OR field_gateway.station_id IS DISTINCT FROM s.station_id OR NOT iam.capability_allows_station(s.station_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF field_station.source_type='ADMIN_MANAGED' THEN
    IF field_station.status<>'ACTIVE' OR field_station.data_truth<>'FIELD_UNVERIFIED'
      OR field_station.field_telemetry_verified OR field_org.status<>'ACTIVE'
      OR field_org.data_truth NOT IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
      OR field_gateway.auth_status<>'PENDING' OR coalesce((s.probe->>'existing_identity')::boolean,true)
      OR s.hardware_hash IS NULL OR s.hardware_hash<>encode(public.digest(s.probe->>'uid','sha256'),'hex')
      OR s.probe->>'hardware'<>'ED1-V2' OR s.probe->>'vendor_firmware'<>'2.1.6'
      OR coalesce((s.probe->>'free_bytes')::bigint,0)<524288 THEN
      RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_FIELD_SOURCE_NOT_ELIGIBLE'; END IF;
    -- Refuse legacy credentials, existing identities/requests, active or archived
    -- gateways, sensors/configuration, and every queued/stored observation path.
    IF EXISTS(SELECT 1 FROM iot.gateways g WHERE g.station_id=s.station_id AND g.gateway_id<>s.gateway_id AND g.auth_status<>'PENDING')
      OR EXISTS(SELECT 1 FROM iot.gateway_credentials c JOIN iot.gateways g USING(gateway_id) WHERE g.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id) WHERE g.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.mqtt_admin_requests r WHERE r.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.sensors x JOIN iot.gateways g USING(gateway_id) WHERE g.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.sensor_configuration_versions v WHERE v.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.observation_events e WHERE e.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.ingest_messages m JOIN iot.gateways g ON g.gateway_id=m.gateway_id OR g.node_id=m.node_id WHERE g.station_id=s.station_id)
      OR EXISTS(SELECT 1 FROM iot.channel_ingest c WHERE c.station_id=s.station_id) THEN
      RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_FIELD_SOURCE_HAS_HISTORY'; END IF;
    field_before:=jsonb_build_object('source_type',field_station.source_type,'data_truth',field_station.data_truth,
      'field_telemetry_verified',field_station.field_telemetry_verified,'version',field_station.version);
    -- The normal resource trigger increments version. Never promote acceptance/quality.
    UPDATE iot.stations SET source_type='DEVICE' WHERE station_id=s.station_id RETURNING * INTO field_station;
    field_after:=jsonb_build_object('source_type',field_station.source_type,'data_truth',field_station.data_truth,
      'field_telemetry_verified',field_station.field_telemetry_verified,'version',field_station.version);
    INSERT INTO iot.audit_logs(trace_id,actor_type,actor_id,action,object_type,object_id,before_hash,after_hash,context,occurred_at)
    VALUES(trace,'ADMIN',actor::text,'gateway.onboarding.field_source_admission','station',s.station_id::text,
      encode(public.digest(field_before::text,'sha256'),'hex'),encode(public.digest(field_after::text,'sha256'),'hex'),
      jsonb_build_object('station_id',s.station_id,'organization_id',field_station.organization_id,
        'reason_code','STATION_FIELD_SOURCE_ADMITTED','session_id',s.id,'bundle_id',bundle.bundle_id,
        'hardware_hash',s.hardware_hash,'before',field_before,'after',field_after),now());
  END IF;
  request_value:=admin_rpc.mqtt_submit$admit$);
 EXECUTE definition;
END $$;
COMMIT;
