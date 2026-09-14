-- Candidate: permit governed DEVICE requests, not broker activation or inbox RLS.
BEGIN;
ALTER TABLE iot.mqtt_admin_requests DROP CONSTRAINT mqtt_admin_requests_source_policy_check;
ALTER TABLE iot.mqtt_admin_requests ADD CONSTRAINT mqtt_admin_requests_source_policy_check
 CHECK(source_policy IN ('TEST_ONLY','DEVICE'));

CREATE FUNCTION iot.mqtt_station_source_policy(target uuid) RETURNS text
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
DECLARE s iot.stations%ROWTYPE; org_truth text;
BEGIN
 SELECT * INTO s FROM iot.stations WHERE station_id=target FOR SHARE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR' AND NOT s.field_telemetry_verified THEN
  RETURN 'TEST_ONLY';
 END IF;
 SELECT data_truth INTO org_truth FROM iot.organizations
 WHERE organization_id=s.organization_id AND status='ACTIVE' FOR SHARE;
 IF s.status='ACTIVE' AND s.source_type='DEVICE'
   AND ((s.data_truth='FIELD_UNVERIFIED' AND NOT s.field_telemetry_verified)
      OR (s.data_truth='FIELD_VERIFIED' AND s.field_telemetry_verified))
   AND org_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
   AND NOT EXISTS(SELECT 1 FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
       WHERE g.station_id=target AND i.source_policy='TEST_ONLY') THEN
  RETURN 'DEVICE';
 END IF;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_station_source_policy(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_station_source_policy(uuid) TO huahai_admin_data_rpc_owner;
-- The helper's row locks need column-level UPDATE, already held by the RPC owner.

DO $$
DECLARE definition text; before_text text; after_text text;
BEGIN
 definition:=pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure);
 before_text:=$old$IF NOT EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=station
   AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR'
   AND s.field_telemetry_verified=false) THEN$old$;
 after_text:='IF iot.mqtt_station_source_policy(station) IS NULL THEN';
 IF position(before_text IN definition)=0 THEN RAISE EXCEPTION '008 request baseline mismatch'; END IF;
 definition:=replace(definition,before_text,after_text);
 before_text:=$old$IF identity.gateway_id IS NOT NULL AND identity.source_policy<>'TEST_ONLY' THEN$old$;
 IF position(before_text IN definition)=0 THEN RAISE EXCEPTION '008 identity baseline mismatch'; END IF;
 definition:=replace(definition,before_text,
  'IF identity.gateway_id IS NOT NULL AND identity.source_policy IS DISTINCT FROM iot.mqtt_station_source_policy(station) THEN');
 before_text:=$old$IF existing.payload_hash<>digest_value THEN$old$;
 IF position(before_text IN definition)=0 THEN RAISE EXCEPTION '008 replay baseline mismatch'; END IF;
 definition:=replace(definition,before_text,
  'IF existing.payload_hash<>digest_value OR existing.source_policy IS DISTINCT FROM iot.mqtt_station_source_policy(station) THEN');
 before_text:=$old$reason,key_hash,payload_hash,trace_id)
 VALUES(station,gateway,actor,act,expected,btrim(body->>'reason'),idempotency_hash,digest_value,trace)$old$;
 after_text:=$new$reason,key_hash,payload_hash,trace_id,source_policy)
 VALUES(station,gateway,actor,act,expected,btrim(body->>'reason'),idempotency_hash,digest_value,trace,
 iot.mqtt_station_source_policy(station))$new$;
 IF position(before_text IN definition)=0 THEN RAISE EXCEPTION '008 insert baseline mismatch'; END IF;
 EXECUTE replace(definition,before_text,after_text);

 definition:=pg_get_functiondef('admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid)'::regprocedure);
 before_text:=$old$IF NOT EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=item.station_id
   AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR' AND NOT s.field_telemetry_verified) THEN$old$;
 IF position(before_text IN definition)=0 THEN RAISE EXCEPTION '008 review baseline mismatch'; END IF;
 EXECUTE replace(definition,before_text,
  'IF iot.mqtt_station_source_policy(item.station_id) IS DISTINCT FROM item.source_policy THEN');

 definition:=pg_get_functiondef('admin_rpc.mqtt_station_m3(uuid)'::regprocedure);
 before_text:=$old$EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=target
    AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR' AND s.field_telemetry_verified=false)$old$;
 IF position(before_text IN definition)=0 THEN RAISE EXCEPTION '008 view baseline mismatch'; END IF;
 EXECUTE replace(definition,before_text,'iot.mqtt_station_source_policy(target) IS NOT NULL');
END $$;
COMMIT;
