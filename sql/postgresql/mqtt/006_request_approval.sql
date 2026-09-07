-- M3 approval/execution extension. No credentials and no Broker calls in SQL.
BEGIN;
ALTER TABLE iot.mqtt_admin_requests DROP CONSTRAINT mqtt_admin_requests_status_check;
ALTER TABLE iot.mqtt_admin_requests ADD CONSTRAINT mqtt_admin_requests_status_check
 CHECK(status IN ('PENDING_REVIEW','APPROVED','REJECTED','APPLYING','APPLIED','FAILED','CANCELLED'));
ALTER TABLE iot.mqtt_admin_requests
 ADD COLUMN version integer NOT NULL DEFAULT 1 CHECK(version>0),
 ADD COLUMN reviewer_id uuid REFERENCES iam.admin_users(user_id),
 ADD COLUMN review_note text,
 ADD COLUMN reviewed_at timestamptz,
 ADD COLUMN approved_expires_at timestamptz,
 ADD COLUMN apply_started_at timestamptz,
 ADD COLUMN applied_at timestamptz,
 ADD COLUMN next_attempt_at timestamptz,
 ADD COLUMN last_error text;
ALTER TABLE iot.mqtt_admin_requests ADD CONSTRAINT mqtt_review_evidence_check CHECK (
 (status NOT IN ('APPROVED','APPLYING','APPLIED','REJECTED') OR
  (reviewer_id IS NOT NULL AND reviewer_id<>actor_id AND reviewed_at IS NOT NULL))
 AND (status NOT IN ('APPROVED','APPLYING','APPLIED') OR approved_expires_at IS NOT NULL));
DROP INDEX iot.mqtt_admin_one_pending;
CREATE UNIQUE INDEX mqtt_admin_one_pending ON iot.mqtt_admin_requests(gateway_id)
 WHERE status IN ('PENDING_REVIEW','APPROVED','APPLYING');
-- Preserve the exact M3 submit contract, extending only its busy-state check.
DO $$ DECLARE definition text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure);
 IF position('gateway_id=gateway AND status=''PENDING_REVIEW''' IN definition)=0 THEN
  RAISE EXCEPTION 'MQTT M3 request definition differs'; END IF;
 EXECUTE replace(definition,'gateway_id=gateway AND status=''PENDING_REVIEW''',
  'gateway_id=gateway AND status IN (''PENDING_REVIEW'',''APPROVED'',''APPLYING'')');
END $$;
CREATE POLICY mqtt_admin_scope_update ON iot.mqtt_admin_requests FOR UPDATE
 TO huahai_admin_data_rpc_owner USING(iam.capability_allows_station(station_id))
 WITH CHECK(iam.capability_allows_station(station_id));
GRANT UPDATE ON iot.mqtt_admin_requests TO huahai_admin_data_rpc_owner;
-- Privileged local provisioner can only advance execution state, never rewrite approval.
CREATE POLICY mqtt_worker_read ON iot.mqtt_admin_requests FOR SELECT
 TO huahai_mqtt_provisioner USING(true);
CREATE POLICY mqtt_worker_update ON iot.mqtt_admin_requests FOR UPDATE
 TO huahai_mqtt_provisioner USING(true) WITH CHECK(true);
GRANT SELECT ON iot.mqtt_admin_requests TO huahai_mqtt_provisioner;
GRANT UPDATE(status,version,apply_started_at,applied_at,last_error,next_attempt_at)
 ON iot.mqtt_admin_requests TO huahai_mqtt_provisioner;

-- INVOKER is deliberate: identify the caller, not a SECURITY DEFINER owner.
CREATE FUNCTION iot.mqtt_request_transition_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
DECLARE worker boolean;
BEGIN
 worker:=pg_has_role(current_user,'huahai_mqtt_provisioner','MEMBER')
  AND current_user<>'huahai_admin_data_rpc_owner';
 IF worker THEN
  IF NOT ((OLD.status='APPROVED' AND NEW.status IN ('APPLYING','FAILED')) OR
          (OLD.status='APPLYING' AND NEW.status IN ('APPLYING','APPLIED','FAILED'))) THEN
   RAISE EXCEPTION 'HUAI_REASON:MQTT_ACTION_UNAVAILABLE'; END IF;
 ELSE
  IF NOT ((OLD.status='PENDING_REVIEW' AND NEW.status IN ('APPROVED','REJECTED','CANCELLED')) OR
          (OLD.status='APPROVED' AND NEW.status='CANCELLED')) THEN
   RAISE EXCEPTION 'HUAI_REASON:MQTT_ACTION_UNAVAILABLE'; END IF;
 END IF;
 IF (NEW.station_id,NEW.gateway_id,NEW.actor_id,NEW.action,NEW.expected_version,
     NEW.reason,NEW.source_policy,NEW.key_hash,NEW.payload_hash,NEW.trace_id,NEW.created_at)
  IS DISTINCT FROM
    (OLD.station_id,OLD.gateway_id,OLD.actor_id,OLD.action,OLD.expected_version,
     OLD.reason,OLD.source_policy,OLD.key_hash,OLD.payload_hash,OLD.trace_id,OLD.created_at) THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_IMMUTABLE'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_request_transition_guard() FROM PUBLIC;
CREATE TRIGGER mqtt_request_transition_guard BEFORE UPDATE ON iot.mqtt_admin_requests
 FOR EACH ROW EXECUTE FUNCTION iot.mqtt_request_transition_guard();

-- This owner has explicit all-row read policies. Caller-scoped RLS must not hide
-- an approved request while a gateway is being moved into another base.
CREATE FUNCTION iot.mqtt_gateway_binding_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN
 IF (NEW.station_id,NEW.node_id) IS DISTINCT FROM (OLD.station_id,OLD.node_id) THEN
  PERFORM pg_advisory_xact_lock(hashtextextended(OLD.gateway_id::text,73211));
  IF EXISTS(SELECT 1 FROM iot.mqtt_admin_requests
    WHERE gateway_id=OLD.gateway_id AND status IN ('APPROVED','APPLYING')) THEN
   RAISE EXCEPTION 'HUAI_REASON:MQTT_GATEWAY_BINDING_FROZEN'; END IF;
 END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION iot.mqtt_gateway_binding_guard() OWNER TO huahai_mqtt_provisioner;
REVOKE ALL ON FUNCTION iot.mqtt_gateway_binding_guard() FROM PUBLIC,huahai_admin_login;
CREATE TRIGGER mqtt_gateway_binding_guard BEFORE UPDATE OF station_id,node_id ON iot.gateways
 FOR EACH ROW EXECUTE FUNCTION iot.mqtt_gateway_binding_guard();

CREATE TABLE iot.mqtt_request_decisions (
 actor_id uuid NOT NULL REFERENCES iam.admin_users(user_id),
 key_hash char(64) NOT NULL CHECK(key_hash ~ '^[0-9a-f]{64}$'),
 payload_hash char(64) NOT NULL,
 request_id uuid NOT NULL REFERENCES iot.mqtt_admin_requests(id),
 result jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(actor_id,key_hash)
);
ALTER TABLE iot.mqtt_request_decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.mqtt_request_decisions FORCE ROW LEVEL SECURITY;
CREATE POLICY mqtt_decision_scope ON iot.mqtt_request_decisions
 TO huahai_admin_data_rpc_owner USING(EXISTS(SELECT 1 FROM iot.mqtt_admin_requests q
 WHERE q.id=request_id AND iam.capability_allows_station(q.station_id)))
 WITH CHECK(EXISTS(SELECT 1 FROM iot.mqtt_admin_requests q
 WHERE q.id=request_id AND iam.capability_allows_station(q.station_id)));
REVOKE ALL ON iot.mqtt_request_decisions FROM PUBLIC,huahai_admin_login;
GRANT SELECT,INSERT ON iot.mqtt_request_decisions TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.mqtt_decide(target uuid, decision text, expected_request_version integer,
 note text, idempotency_hash text, trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
DECLARE actor uuid; item iot.mqtt_admin_requests%ROWTYPE; previous iot.mqtt_request_decisions%ROWTYPE;
DECLARE digest_value text; answer jsonb; organization uuid;
BEGIN
 IF decision IS NULL OR decision NOT IN ('APPROVE','REJECT','CANCEL') OR target IS NULL
  OR expected_request_version IS NULL OR expected_request_version<1 OR trace IS NULL
  OR idempotency_hash IS NULL OR idempotency_hash !~ '^[0-9a-f]{64}$'
  OR (decision<>'CANCEL' AND (note IS NULL OR length(btrim(note)) NOT BETWEEN 1 AND 1024)) THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_INVALID'; END IF;
 actor:=iam.require_capability(CASE WHEN decision='CANCEL' THEN 'gateway.update' ELSE 'gateway.activate' END);
 IF decision<>'CANCEL' AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
  AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')) THEN
  RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 SELECT * INTO item FROM iot.mqtt_admin_requests WHERE id=target;
 IF NOT FOUND OR NOT iam.capability_allows_station(item.station_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 -- Match IdentityReconciler's session lock; authorization never races active reconciliation.
 PERFORM pg_advisory_xact_lock(hashtextextended(item.gateway_id::text,73211));
 SELECT * INTO item FROM iot.mqtt_admin_requests WHERE id=target FOR UPDATE;
 IF (decision='CANCEL' AND item.actor_id<>actor) OR (decision<>'CANCEL' AND item.actor_id=actor) THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_REVIEW_FORBIDDEN'; END IF;
 digest_value:=encode(public.digest(jsonb_build_object('target',target,'decision',decision,
  'version',expected_request_version,'note',note)::text,'sha256'),'hex');
 -- Serialize actor/key across different gateways as well.
 PERFORM pg_advisory_xact_lock(hashtextextended(actor::text||':'||idempotency_hash,73212));
 SELECT * INTO previous FROM iot.mqtt_request_decisions WHERE actor_id=actor AND key_hash=idempotency_hash;
 IF FOUND THEN
  IF previous.payload_hash<>digest_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  RETURN previous.result||jsonb_build_object('replayed',true);
 END IF;
 IF item.version<>expected_request_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF item.status<>'PENDING_REVIEW' AND NOT(decision='CANCEL' AND item.status='APPROVED') THEN
  RAISE EXCEPTION 'HUAI_REASON:MQTT_ACTION_UNAVAILABLE'; END IF;
 IF decision='APPROVE' THEN
  IF NOT EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=item.station_id
   AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR' AND NOT s.field_telemetry_verified) THEN
   RAISE EXCEPTION 'HUAI_REASON:MQTT_SOURCE_POLICY_FORBIDDEN'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iot.gateways g WHERE g.gateway_id=item.gateway_id AND g.station_id=item.station_id) THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF item.expected_version<>(SELECT coalesce((SELECT credential_version FROM iot.mqtt_identities
   WHERE gateway_id=item.gateway_id),0)) THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 END IF;
 UPDATE iot.mqtt_admin_requests SET
  status=CASE decision WHEN 'APPROVE' THEN 'APPROVED' WHEN 'REJECT' THEN 'REJECTED' ELSE 'CANCELLED' END,
  version=version+1,
  reviewer_id=CASE WHEN decision='CANCEL' THEN reviewer_id ELSE actor END,
  review_note=CASE WHEN decision='CANCEL' THEN review_note ELSE btrim(note) END,
  reviewed_at=CASE WHEN decision='CANCEL' THEN reviewed_at ELSE now() END,
  approved_expires_at=CASE WHEN decision='APPROVE' THEN now()+interval '30 days' ELSE approved_expires_at END
 WHERE id=target RETURNING * INTO item;
 answer:=jsonb_build_object('id',item.id,'gateway_id',item.gateway_id,'action',item.action,
  'status',item.status,'version',item.version,'reviewed_at',item.reviewed_at,
  'approved_expires_at',item.approved_expires_at,'replayed',false);
 INSERT INTO iot.mqtt_request_decisions(actor_id,key_hash,payload_hash,request_id,result)
 VALUES(actor,idempotency_hash,digest_value,target,answer);
 SELECT organization_id INTO organization FROM iot.stations WHERE station_id=item.station_id;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','mqtt.'||lower(decision),
  'idempotency_key_hash',idempotency_hash,'audit_event',jsonb_build_object('trace_id',trace,
  'station_id',item.station_id,'organization_id',organization,'reason_code','MQTT_REQUEST_'||item.status,
  'occurred_at',now())), 'mqtt_request',item.id::text,NULL,
  jsonb_build_object('status',item.status,'version',item.version,'gateway_id',item.gateway_id));
 RETURN answer;
END $$;
ALTER FUNCTION admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.mqtt_review(target uuid,decision text,expected_request_version integer,
 review_note text,idempotency_hash text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
BEGIN
 IF decision IS NULL OR decision NOT IN ('APPROVE','REJECT') THEN RAISE EXCEPTION 'HUAI_REASON:MQTT_REQUEST_INVALID'; END IF;
 RETURN admin_rpc.mqtt_decide(target,decision,expected_request_version,review_note,idempotency_hash,trace);
END $$;
CREATE FUNCTION admin_rpc.mqtt_cancel(target uuid,expected_request_version integer,idempotency_hash text,trace uuid)
 RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
 SELECT admin_rpc.mqtt_decide(target,'CANCEL',expected_request_version,NULL,idempotency_hash,trace);
$$;
ALTER FUNCTION admin_rpc.mqtt_review(uuid,text,integer,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.mqtt_cancel(uuid,integer,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_review(uuid,text,integer,text,text,uuid),admin_rpc.mqtt_cancel(uuid,integer,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_review(uuid,text,integer,text,text,uuid),admin_rpc.mqtt_cancel(uuid,integer,text,uuid) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.mqtt_station(uuid) RENAME TO mqtt_station_m3;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station_m3(uuid) FROM huahai_admin_login;
CREATE FUNCTION admin_rpc.mqtt_station(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
DECLARE result jsonb; actor uuid; reviewer boolean; requests jsonb;
BEGIN
 actor:=iam.require_capability('gateway.read');
 result:=admin_rpc.mqtt_station_m3(target);
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
 AND p.permission_code='gateway:activate'
 AND r.status='ACTIVE' AND r.role_code IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN')) INTO reviewer;
 SELECT coalesce(jsonb_agg(jsonb_build_object('id',q.id,'gateway_id',q.gateway_id,'actor_id',q.actor_id,
  'action',q.action,'status',q.status,'version',q.version,'reason',q.reason,'created_at',q.created_at,
  'review_note',q.review_note,'reviewed_at',q.reviewed_at,'approved_expires_at',q.approved_expires_at,
  'last_error',CASE WHEN q.last_error IS NOT NULL THEN 'MQTT_APPLY_FAILED' END,
  'actions',jsonb_build_object('review',reviewer AND q.actor_id<>actor AND q.status='PENDING_REVIEW',
   'cancel',q.actor_id=actor AND q.status IN ('PENDING_REVIEW','APPROVED')))
  ORDER BY q.created_at DESC),'[]') INTO requests FROM
  (SELECT * FROM iot.mqtt_admin_requests WHERE station_id=target ORDER BY created_at DESC LIMIT 100) q;
 RETURN result||jsonb_build_object('requests',requests);
END $$;
ALTER FUNCTION admin_rpc.mqtt_station(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_station(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_station(uuid) TO huahai_admin_login;
CREATE FUNCTION admin_rpc.mqtt_request_scope(target uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,admin_rpc AS $$
DECLARE station uuid;
BEGIN
 PERFORM iam.require_capability('gateway.read');
 SELECT station_id INTO station FROM iot.mqtt_admin_requests WHERE id=target;
 IF station IS NULL OR NOT iam.capability_allows_station(station) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN station;
END $$;
ALTER FUNCTION admin_rpc.mqtt_request_scope(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_request_scope(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_request_scope(uuid) TO huahai_admin_login;
COMMIT;
