-- Direct authorization by the logged-in scoped operator. No second approver.
BEGIN;
ALTER TABLE iot.gateways ADD COLUMN serial_number_origin text NOT NULL DEFAULT 'UNSPECIFIED'
 CHECK(serial_number_origin IN ('UNSPECIFIED','PLATFORM_ASSIGNED','MANUFACTURER_REPORTED'));
GRANT UPDATE(serial_number_origin) ON iot.gateways TO huahai_admin_data_rpc_owner;

-- MQTT authenticates with its own Broker identity; do not require a second,
-- unused generic credential just to activate the metadata record.
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('iot.enforce_gateway_state()'::regprocedure);
 marker:=$old$OR NOT EXISTS (
      SELECT 1 FROM iot.gateway_credentials AS credential$old$;
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '012 gateway state baseline mismatch'; END IF;
 definition:=replace(definition,marker,$new$OR (NOT iot.simple_device_management_enabled() AND NOT EXISTS (
      SELECT 1 FROM iot.gateway_credentials AS credential$new$);
 marker:=$old$AND (credential.valid_until IS NULL OR credential.valid_until > now())
    )$old$;
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '012 credential guard baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,$new$AND (credential.valid_until IS NULL OR credential.valid_until > now())
    ))$new$);
END $$;
ALTER TABLE iot.mqtt_admin_requests DROP CONSTRAINT mqtt_admin_requests_review_policy_check;
ALTER TABLE iot.mqtt_admin_requests ADD CONSTRAINT mqtt_admin_requests_review_policy_check
 CHECK(review_policy IN ('DUAL','PILOT_ADMIN','DIRECT_LOGIN'));
ALTER TABLE iot.mqtt_admin_requests DROP CONSTRAINT mqtt_review_evidence_check;
ALTER TABLE iot.mqtt_admin_requests ADD CONSTRAINT mqtt_review_evidence_check CHECK (
 (status NOT IN ('APPROVED','APPLYING','APPLIED','REJECTED') OR
  (reviewer_id IS NOT NULL AND reviewed_at IS NOT NULL AND
   ((review_policy='DUAL' AND reviewer_id<>actor_id) OR
    (review_policy IN ('PILOT_ADMIN','DIRECT_LOGIN') AND reviewer_id=actor_id))))
 AND (status NOT IN ('APPROVED','APPLYING','APPLIED') OR approved_expires_at IS NOT NULL));

DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('iot.mqtt_review_policy_guard()'::regprocedure);
 marker:='ELSIF NEW.review_policy IS DISTINCT FROM OLD.review_policy THEN';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '012 policy baseline mismatch'; END IF;
 definition:=replace(definition,marker,$new$
 ELSIF NEW.review_policy='DIRECT_LOGIN' AND OLD.review_policy='DUAL'
   AND OLD.status='PENDING_REVIEW' AND NEW.status='APPROVED'
   AND iot.simple_device_management_enabled()
   AND NEW.actor_id=NEW.reviewer_id THEN
   IF NEW.actor_id<>iam.require_capability('gateway.update')
     OR NOT iam.capability_allows_station(NEW.station_id) THEN
     RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
   END IF;
   RETURN NEW;
 ELSIF NEW.review_policy IS DISTINCT FROM OLD.review_policy THEN$new$);
 EXECUTE definition;
END $$;

ALTER FUNCTION iot.mqtt_request_review_valid(uuid) RENAME TO mqtt_request_review_valid_legacy;
CREATE FUNCTION iot.mqtt_request_review_valid(target uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
 SELECT coalesce(iot.mqtt_request_review_valid_legacy(target),false) OR EXISTS (
   SELECT 1 FROM iot.mqtt_admin_requests q JOIN iam.admin_users u ON u.user_id=q.actor_id
   WHERE q.id=target AND q.review_policy='DIRECT_LOGIN' AND q.reviewer_id=q.actor_id
   AND u.status='ACTIVE' AND q.reviewed_at<=clock_timestamp()
   AND q.approved_expires_at>clock_timestamp()
   AND q.status IN ('APPROVED','APPLYING','APPLIED')
 )
$$;
REVOKE ALL ON FUNCTION iot.mqtt_request_review_valid(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_request_review_valid(uuid)
 TO huahai_mqtt,huahai_mqtt_provisioner,huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.mqtt_submit(body jsonb,idempotency_hash text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam,admin_rpc AS $$
DECLARE actor uuid; answer jsonb; item iot.mqtt_admin_requests%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.update');
 IF iot.simple_device_management_enabled() AND body->>'action'='ENROLL' THEN
   IF NOT iam.capability_allows_station((body->>'station_id')::uuid) THEN
     RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
   PERFORM pg_advisory_xact_lock(hashtextextended(body->>'gateway_id',73211));
   UPDATE iot.gateways SET auth_status='ACTIVE',
     serial_number_origin=CASE WHEN serial_no IS NULL OR btrim(serial_no)=''
       THEN 'PLATFORM_ASSIGNED' ELSE serial_number_origin END,
     serial_no=CASE WHEN serial_no IS NULL OR btrim(serial_no)=''
       THEN 'platform:'||gateway_code ELSE serial_no END
   WHERE gateway_id=(body->>'gateway_id')::uuid AND station_id=(body->>'station_id')::uuid
     AND auth_status='PENDING';
 END IF;
 answer:=admin_rpc.mqtt_request(body,idempotency_hash,trace);
 IF NOT iot.simple_device_management_enabled() THEN RETURN answer; END IF;
 SELECT * INTO item FROM iot.mqtt_admin_requests WHERE id=(answer->>'id')::uuid FOR UPDATE;
 IF item.actor_id<>actor OR NOT iam.capability_allows_station(item.station_id) THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF item.status='PENDING_REVIEW' THEN
   UPDATE iot.mqtt_admin_requests SET status='APPROVED',review_policy='DIRECT_LOGIN',
     reviewer_id=actor,reviewed_at=now(),review_note='已登录用户直接授权；非独立审批',
     approved_expires_at=now()+interval '30 days',version=version+1
   WHERE id=item.id RETURNING * INTO item;
   PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','mqtt.direct_authorize',
     'idempotency_key_hash',idempotency_hash,'audit_event',jsonb_build_object('trace_id',trace,
       'station_id',item.station_id,'reason_code','MQTT_DIRECT_AUTHORIZED','occurred_at',now())),
     'mqtt_request',item.id::text,NULL,jsonb_build_object('status',item.status,'review_policy',item.review_policy));
 END IF;
 RETURN answer||jsonb_build_object('status',item.status,'version',item.version,
   'review_policy',item.review_policy);
END $$;
ALTER FUNCTION admin_rpc.mqtt_submit(jsonb,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.mqtt_submit(jsonb,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.mqtt_submit(jsonb,text,uuid) TO huahai_admin_login;
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.mqtt_station(uuid)'::regprocedure);
 marker:=$old$RETURN result||jsonb_build_object('requests',requests);$old$;
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '012 station view baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,
   'RETURN result||jsonb_build_object(''requests'',requests,''direct_management'',iot.simple_device_management_enabled());');
END $$;
COMMIT;
