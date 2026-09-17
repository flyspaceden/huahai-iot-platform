-- Candidate only. Independent feature migration; no existing gateway is changed.
BEGIN;
CREATE TABLE iot.sensor_configuration_versions (
 gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 revision bigint NOT NULL CHECK(revision>0),
 node_id text NOT NULL,
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 canonical_payload text NOT NULL CHECK(octet_length(canonical_payload)<=32768),
 payload_hash char(64) NOT NULL CHECK(payload_hash ~ '^[0-9a-f]{64}$'),
 created_by uuid NOT NULL REFERENCES iam.admin_users(user_id),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(gateway_id,revision)
);
CREATE TABLE iot.sensor_configuration_state (
 gateway_id uuid PRIMARY KEY REFERENCES iot.gateways(gateway_id),
 desired_revision bigint NOT NULL DEFAULT 0 CHECK(desired_revision>=0),
 reported_revision bigint,
 reported_hash char(64),
 sync_status text NOT NULL DEFAULT 'NOT_CONFIGURED'
  CHECK(sync_status IN ('NOT_CONFIGURED','WAITING_DEVICE','APPLIED','FAILED')),
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE iot.sensor_configuration_writes (
 actor_id uuid NOT NULL REFERENCES iam.admin_users(user_id),
 key_hash char(64) NOT NULL CHECK(key_hash ~ '^[0-9a-f]{64}$'),
 request_hash char(64) NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 result jsonb NOT NULL,
 PRIMARY KEY(actor_id,key_hash)
);
CREATE TABLE iot.sensor_configuration_channel_identity (
 channel_id text PRIMARY KEY,
 gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 asset_id text NOT NULL,
 metric_code integer NOT NULL,
 max_binding_revision bigint NOT NULL CHECK(max_binding_revision>0),
 semantic jsonb NOT NULL
);
DO $$ DECLARE name text; BEGIN
 FOREACH name IN ARRAY ARRAY['sensor_configuration_versions','sensor_configuration_state','sensor_configuration_writes','sensor_configuration_channel_identity'] LOOP
  EXECUTE format('ALTER TABLE iot.%I ENABLE ROW LEVEL SECURITY',name);
  EXECUTE format('ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY',name);
  EXECUTE format('REVOKE ALL ON iot.%I FROM PUBLIC,huahai_admin_login',name);
  EXECUTE format('CREATE POLICY scoped_config ON iot.%I TO huahai_admin_data_rpc_owner USING(iam.capability_allows_gateway(gateway_id)) WITH CHECK(iam.capability_allows_gateway(gateway_id))',name);
  EXECUTE format('GRANT SELECT,INSERT ON iot.%I TO huahai_admin_data_rpc_owner',name);
 END LOOP;
END $$;
GRANT UPDATE(desired_revision,sync_status,updated_at) ON iot.sensor_configuration_state TO huahai_admin_data_rpc_owner;
GRANT UPDATE(max_binding_revision,semantic) ON iot.sensor_configuration_channel_identity TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.sensor_configuration_get(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
DECLARE result jsonb;
BEGIN
 PERFORM iam.require_capability('gateway.read');
 IF NOT iam.capability_allows_gateway(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT jsonb_build_object('gateway_id',g.gateway_id,'node_id',g.node_id,
  'desired_revision',coalesce(s.desired_revision,0),'reported_revision',s.reported_revision,
  'sync_status',coalesce(s.sync_status,'NOT_CONFIGURED'),'payload',v.canonical_payload,
  'payload_hash',v.payload_hash,'binding_current',v.gateway_id IS NULL OR (v.node_id=g.node_id AND v.station_id=g.station_id))
 INTO result FROM iot.gateways g LEFT JOIN iot.sensor_configuration_state s USING(gateway_id)
 LEFT JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=s.desired_revision
 WHERE g.gateway_id=target;
 IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN result;
END $$;

CREATE FUNCTION admin_rpc.sensor_configuration_replay(target uuid,key text,digest_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
DECLARE actor uuid; item iot.sensor_configuration_writes%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.update');
 IF NOT iam.capability_allows_gateway(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO item FROM iot.sensor_configuration_writes WHERE actor_id=actor AND key_hash=key;
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF item.gateway_id<>target OR item.request_hash<>digest_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
 RETURN item.result||'{"replayed":true}'::jsonb;
END $$;

CREATE FUNCTION admin_rpc.sensor_configuration_save(target uuid,expected bigint,raw text,
 payload_digest text,key text,request_digest text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam,admin_rpc AS $$
DECLARE actor uuid; gateway iot.gateways%ROWTYPE; state iot.sensor_configuration_state%ROWTYPE;
DECLARE body jsonb; result jsonb; cached jsonb;
DECLARE entry record; output jsonb; bus jsonb; semantic_value jsonb; history iot.sensor_configuration_channel_identity%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.update');
 IF expected IS NULL OR expected<0 OR trace IS NULL OR raw IS NULL OR octet_length(raw)>32768
  OR key IS NULL OR key !~ '^[0-9a-f]{64}$' OR request_digest IS NULL OR request_digest !~ '^[0-9a-f]{64}$'
  OR payload_digest IS NULL OR payload_digest<>encode(public.digest(raw,'sha256'),'hex') THEN
  RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 IF NOT iam.capability_allows_gateway(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(actor::text||':'||key,73230));
 cached:=admin_rpc.sensor_configuration_replay(target,key,request_digest);
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 SELECT * INTO gateway FROM iot.gateways WHERE gateway_id=target FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF gateway.auth_status='REVOKED' THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_REVOKED_IMMUTABLE'; END IF;
 body:=raw::jsonb;
 IF jsonb_typeof(body)<>'object' OR body->>'schema' IS DISTINCT FROM 'HH-CONFIG-v1'
  OR body->>'node_id' IS DISTINCT FROM gateway.node_id
  OR coalesce((body->>'revision')::bigint NOT IN (expected,expected+1),true)
  OR jsonb_typeof(body->'buses') IS DISTINCT FROM 'array'
  OR jsonb_typeof(body->'devices') IS DISTINCT FROM 'array'
  OR body-ARRAY['schema','revision','node_id','buses','devices']<>'{}'::jsonb THEN
  RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 INSERT INTO iot.sensor_configuration_state(gateway_id) VALUES(target) ON CONFLICT DO NOTHING;
 SELECT * INTO state FROM iot.sensor_configuration_state WHERE gateway_id=target FOR UPDATE;
 IF state.desired_revision<>expected THEN RAISE EXCEPTION 'HUAI_REASON:CONFIG_VERSION_CONFLICT'; END IF;
 IF EXISTS(SELECT 1 FROM iot.sensor_configuration_versions v WHERE v.gateway_id=target AND v.revision=expected
  AND (v.node_id IS DISTINCT FROM gateway.node_id OR v.station_id<>gateway.station_id)) THEN
  RAISE EXCEPTION 'HUAI_REASON:CONFIG_GATEWAY_BINDING_CHANGED'; END IF;
 IF (body->>'revision')::bigint=expected THEN
  IF NOT EXISTS(SELECT 1 FROM iot.sensor_configuration_versions v
    WHERE v.gateway_id=target AND v.revision=expected AND v.canonical_payload=raw AND v.payload_hash=payload_digest) THEN
   RAISE EXCEPTION 'HUAI_REASON:CONFIG_NOOP_CONTENT_CONFLICT'; END IF;
  result:=jsonb_build_object('gateway_id',target,'revision',expected,'payload_hash',payload_digest,
   'sync_status',state.sync_status,'reported_revision',state.reported_revision,'replayed',false,'noop',true);
  INSERT INTO iot.sensor_configuration_writes(actor_id,key_hash,request_hash,gateway_id,result)
  VALUES(actor,key,request_digest,target,result);
  RETURN result;
 END IF;
 -- Until a published-template registry is installed, also guard immutable
 -- template references against ALL earlier gateway revisions, including a
 -- template removed from the immediately preceding snapshot.
 IF EXISTS (
  SELECT 1 FROM jsonb_array_elements(body->'devices') incoming
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=target
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') prior
  WHERE incoming.value->'template'->>'template_id'=prior.value->'template'->>'template_id'
    AND incoming.value->'template'->'version'=prior.value->'template'->'version'
    AND incoming.value->'template'<>prior.value->'template'
 ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
 -- Preserve channel identity/revision across removals, not only the immediately
 -- previous config. Deterministic lock order also reduces cross-gateway races.
 FOR entry IN SELECT d.value device,ch.value channel
   FROM jsonb_array_elements(body->'devices') d
   CROSS JOIN LATERAL jsonb_array_elements(d.value->'channels') ch
   ORDER BY ch.value->>'channel_id'
 LOOP
  SELECT o.value INTO output FROM jsonb_array_elements(entry.device->'template'->'outputs') o
   WHERE o.value->>'channel_key'=entry.channel->>'channel_key';
  SELECT b.value INTO bus FROM jsonb_array_elements(body->'buses') b
   WHERE b.value->>'bus_id'=entry.device->>'bus_id';
  IF output IS NULL OR bus IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
  semantic_value:=jsonb_build_object('asset_id',entry.device->>'asset_id','point_id',entry.device->>'point_id',
   'bus',bus,'address',entry.device->'modbus_address','template_id',entry.device->'template'->>'template_id',
   'template_version',entry.device->'template'->'version','output',output,'blocks',entry.device->'template'->'blocks');
  INSERT INTO iot.sensor_configuration_channel_identity(channel_id,gateway_id,asset_id,metric_code,max_binding_revision,semantic)
   VALUES(entry.channel->>'channel_id',target,entry.device->>'asset_id',(output->>'metric_code')::integer,
    (entry.channel->>'binding_revision')::bigint,semantic_value) ON CONFLICT DO NOTHING;
  SELECT * INTO history FROM iot.sensor_configuration_channel_identity WHERE channel_id=entry.channel->>'channel_id' FOR UPDATE;
  IF NOT FOUND OR history.gateway_id<>target OR history.asset_id<>entry.device->>'asset_id'
   OR history.metric_code<>(output->>'metric_code')::integer THEN
   RAISE EXCEPTION 'HUAI_REASON:CHANNEL_ID_REUSE_FORBIDDEN'; END IF;
  IF (entry.channel->>'binding_revision')::bigint<history.max_binding_revision OR
   (history.semantic<>semantic_value AND (entry.channel->>'binding_revision')::bigint<=history.max_binding_revision) THEN
   RAISE EXCEPTION 'HUAI_REASON:BINDING_REVISION_REQUIRED'; END IF;
  UPDATE iot.sensor_configuration_channel_identity SET max_binding_revision=(entry.channel->>'binding_revision')::bigint,
   semantic=semantic_value WHERE channel_id=entry.channel->>'channel_id';
 END LOOP;
 INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by)
 VALUES(target,expected+1,gateway.node_id,gateway.station_id,raw,payload_digest,actor);
 UPDATE iot.sensor_configuration_state SET desired_revision=expected+1,sync_status='WAITING_DEVICE',updated_at=now()
 WHERE gateway_id=target;
 result:=jsonb_build_object('gateway_id',target,'revision',expected+1,'payload_hash',payload_digest,
  'sync_status','WAITING_DEVICE','reported_revision',state.reported_revision,'replayed',false);
 INSERT INTO iot.sensor_configuration_writes(actor_id,key_hash,request_hash,gateway_id,result)
 VALUES(actor,key,request_digest,target,result);
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','sensor.configuration.save',
  'idempotency_key_hash',key,'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),
   'organization_id',(SELECT organization_id FROM iot.stations WHERE station_id=gateway.station_id),
   'station_id',gateway.station_id,'reason_code','CONFIGURATION_SAVED')),
  'gateway',target::text,NULL,result);
 RETURN result;
END $$;

ALTER FUNCTION admin_rpc.sensor_configuration_get(uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_configuration_replay(uuid,text,text) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_get(uuid),admin_rpc.sensor_configuration_replay(uuid,text,text),
 admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_configuration_get(uuid),admin_rpc.sensor_configuration_replay(uuid,text,text),
 admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) TO huahai_admin_login;
COMMIT;
