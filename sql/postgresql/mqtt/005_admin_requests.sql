-- MQTT M3: request-only control plane. Apply after mqtt/001-004 and admin 004-020.
-- This migration never grants administration-login DML or changes Broker identities.
BEGIN;
CREATE TABLE iot.mqtt_admin_requests (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 actor_id uuid NOT NULL REFERENCES iam.admin_users(user_id),
 action text NOT NULL CHECK(action IN ('ENROLL','ROTATE','REVOKE')),
 expected_version integer NOT NULL CHECK(expected_version>=0),
 reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 1 AND 1024),
 source_policy text NOT NULL DEFAULT 'TEST_ONLY' CHECK(source_policy='TEST_ONLY'),
 status text NOT NULL DEFAULT 'PENDING_REVIEW' CHECK(status='PENDING_REVIEW'),
 key_hash char(64) NOT NULL CHECK(key_hash ~ '^[0-9a-f]{64}$'),
 payload_hash char(64) NOT NULL CHECK(payload_hash ~ '^[0-9a-f]{64}$'),
 trace_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(actor_id,key_hash)
);
CREATE UNIQUE INDEX mqtt_admin_one_pending ON iot.mqtt_admin_requests(gateway_id)
 WHERE status='PENDING_REVIEW';
ALTER TABLE iot.mqtt_admin_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.mqtt_admin_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY mqtt_admin_scope_read ON iot.mqtt_admin_requests FOR SELECT
 TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id));
CREATE POLICY mqtt_admin_scope_insert ON iot.mqtt_admin_requests FOR INSERT
 TO huahai_admin_data_rpc_owner WITH CHECK(iam.capability_allows_station(station_id));
REVOKE ALL ON iot.mqtt_admin_requests FROM PUBLIC,huahai_admin_login;
GRANT SELECT,INSERT ON iot.mqtt_admin_requests TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.mqtt_identities,iot.mqtt_received,iot.mqtt_receipts
 TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.mqtt_station(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
DECLARE identities jsonb; requests jsonb;
BEGIN
 PERFORM iam.require_capability('gateway.read');
 IF NOT iam.capability_allows_station(target) OR NOT EXISTS(
  SELECT 1 FROM iot.stations WHERE station_id=target) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 SELECT coalesce(jsonb_agg(jsonb_build_object(
  'gateway_id',g.gateway_id,'gateway_code',g.gateway_code,'node_id',g.node_id,
  'status',CASE WHEN m.status='ACTIVE' AND m.expires_at<=now() THEN 'EXPIRED'
    ELSE coalesce(m.status,'NOT_ENROLLED') END,'sync_status',coalesce(m.sync_status,'NOT_CONFIGURED'),
  'credential_version',coalesce(m.credential_version,0),'expires_at',m.expires_at,
  'last_sync_error',CASE WHEN m.last_sync_error IS NOT NULL THEN 'MQTT_SYNC_FAILED' END,
  'latest_received_at',(SELECT max(r.received_at) FROM iot.mqtt_received r WHERE r.gateway_id=g.gateway_id),
  'latest_stored_at',(SELECT max(o.created_at) FROM iot.mqtt_receipts o
    JOIN iot.mqtt_received r ON r.receive_id=o.receive_id WHERE r.gateway_id=g.gateway_id AND o.status='STORED')
 ) ORDER BY g.gateway_code),'[]') INTO identities FROM iot.gateways g
 LEFT JOIN iot.mqtt_identities m ON m.gateway_id=g.gateway_id WHERE g.station_id=target;
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',q.id,'gateway_id',q.gateway_id,
  'action',q.action,'status',q.status,'created_at',q.created_at) ORDER BY q.created_at DESC),'[]')
 INTO requests FROM (SELECT * FROM iot.mqtt_admin_requests WHERE station_id=target
 ORDER BY created_at DESC LIMIT 100) q;
 RETURN jsonb_build_object('identities',identities,'requests',requests,
  'actions',jsonb_build_object('request',EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=target
    AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR' AND s.field_telemetry_verified=false)),
  'deployment_ready',false,'endpoint',NULL);
END $$;

CREATE FUNCTION admin_rpc.mqtt_request(body jsonb, idempotency_hash text, trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
DECLARE actor uuid; station uuid; gateway uuid; act text; expected integer;
DECLARE identity iot.mqtt_identities%ROWTYPE; existing iot.mqtt_admin_requests%ROWTYPE;
DECLARE item iot.mqtt_admin_requests%ROWTYPE; digest_value text; organization uuid;
BEGIN
 actor:=iam.require_capability('gateway.update');
 IF NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
  AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR')) THEN
  RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
 END IF;
 IF jsonb_typeof(body) IS DISTINCT FROM 'object' OR (body - ARRAY['station_id','gateway_id','action','expected_version','reason'])<>'{}'::jsonb
  OR NOT body ?& ARRAY['station_id','gateway_id','action','expected_version','reason']
  OR jsonb_typeof(body->'reason') IS DISTINCT FROM 'string' OR length(btrim(body->>'reason')) NOT BETWEEN 1 AND 1024
  OR jsonb_typeof(body->'action') IS DISTINCT FROM 'string'
  OR jsonb_typeof(body->'station_id') IS DISTINCT FROM 'string'
  OR jsonb_typeof(body->'gateway_id') IS DISTINCT FROM 'string'
  OR jsonb_typeof(body->'expected_version') IS DISTINCT FROM 'number' OR (body->>'expected_version') !~ '^[0-9]+$'
  OR idempotency_hash IS NULL OR idempotency_hash !~ '^[0-9a-f]{64}$' OR trace IS NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_INVALID';
 END IF;
 station:=(body->>'station_id')::uuid; gateway:=(body->>'gateway_id')::uuid;
 act:=body->>'action'; expected:=(body->>'expected_version')::integer;
 IF act NOT IN ('ENROLL','ROTATE','REVOKE') THEN RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_INVALID'; END IF;
 IF NOT iam.capability_allows_station(station) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=station
   AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR'
   AND s.field_telemetry_verified=false) THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_SOURCE_POLICY_FORBIDDEN'; END IF;
 -- A gateway lock serializes competing requests without changing a gateway or credential.
 PERFORM 1 FROM iot.gateways WHERE gateway_id=gateway AND station_id=station FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 digest_value:=encode(public.digest(body::text,'sha256'),'hex');
 SELECT * INTO existing FROM iot.mqtt_admin_requests WHERE actor_id=actor AND key_hash=idempotency_hash;
 IF FOUND THEN
  IF existing.payload_hash<>digest_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  RETURN jsonb_build_object('id',existing.id,'gateway_id',existing.gateway_id,'action',existing.action,
    'status',existing.status,'created_at',existing.created_at,'replayed',true);
 END IF;
 SELECT * INTO identity FROM iot.mqtt_identities WHERE gateway_id=gateway;
 IF identity.gateway_id IS NOT NULL AND identity.source_policy<>'TEST_ONLY' THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_SOURCE_POLICY_FORBIDDEN'; END IF;
 IF expected<>coalesce(identity.credential_version,0) THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF (act='ENROLL' AND identity.gateway_id IS NOT NULL) OR
    (act IN ('ROTATE','REVOKE') AND (identity.gateway_id IS NULL OR identity.status='REVOKED')) THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_ACTION_UNAVAILABLE'; END IF;
 IF EXISTS(SELECT 1 FROM iot.mqtt_admin_requests WHERE gateway_id=gateway AND status='PENDING_REVIEW') THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_PENDING'; END IF;
 INSERT INTO iot.mqtt_admin_requests(station_id,gateway_id,actor_id,action,expected_version,reason,key_hash,payload_hash,trace_id)
 VALUES(station,gateway,actor,act,expected,btrim(body->>'reason'),idempotency_hash,digest_value,trace)
 RETURNING * INTO item;
 SELECT organization_id INTO organization FROM iot.stations WHERE station_id=station;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','mqtt.request',
  'idempotency_key_hash',idempotency_hash,'audit_event',jsonb_build_object('trace_id',trace,
  'station_id',station,'organization_id',organization,'reason_code','MQTT_REQUEST_SUBMITTED','occurred_at',now())),
  'mqtt_request',item.id::text,NULL,jsonb_build_object('action',act,'status',item.status,'gateway_id',gateway));
 RETURN jsonb_build_object('id',item.id,'gateway_id',item.gateway_id,'action',item.action,
  'status',item.status,'created_at',item.created_at,'replayed',false);
END $$;
ALTER FUNCTION admin_rpc.mqtt_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.mqtt_request(jsonb,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station(uuid),admin_rpc.mqtt_request(jsonb,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_station(uuid),admin_rpc.mqtt_request(jsonb,text,uuid) TO huahai_admin_login;
COMMIT;
