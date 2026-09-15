-- Opt-in per-gateway Yangjiang pilot, not a global removal of dual review.
BEGIN;
CREATE TABLE iot.mqtt_single_admin_pilots (
 gateway_id uuid PRIMARY KEY REFERENCES iot.gateways(gateway_id),
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 admin_id uuid NOT NULL REFERENCES iam.admin_users(user_id),
 node_id text NOT NULL,
 reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 2 AND 1024),
 created_at timestamptz NOT NULL DEFAULT now(),
 expires_at timestamptz NOT NULL,
 revoked_at timestamptz,
 CHECK(expires_at>created_at AND expires_at<=created_at+interval '30 days')
);
REVOKE ALL ON iot.mqtt_single_admin_pilots FROM PUBLIC,huahai_admin_login,
 huahai_admin_data_rpc_owner,huahai_mqtt,huahai_mqtt_provisioner;

CREATE FUNCTION iot.mqtt_pilot_review_deadline(gateway uuid, actor uuid) RETURNS timestamptz
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
 SELECT p.expires_at FROM iot.mqtt_single_admin_pilots p
 JOIN iot.gateways g USING(gateway_id) JOIN iot.stations s ON s.station_id=g.station_id
 JOIN iam.admin_users u ON u.user_id=p.admin_id
 WHERE p.gateway_id=gateway AND p.admin_id=actor AND p.revoked_at IS NULL
 AND p.expires_at>clock_timestamp() AND p.created_at<=clock_timestamp()
 AND p.station_id=g.station_id AND p.node_id=g.node_id
 AND s.city='阳江' AND s.source_type='DEVICE' AND s.data_truth='FIELD_UNVERIFIED'
 AND NOT s.field_telemetry_verified AND s.status='ACTIVE' AND g.auth_status='ACTIVE'
 AND u.login_name='admin' AND u.status='ACTIVE'
 AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
     AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
$$;
REVOKE ALL ON FUNCTION iot.mqtt_pilot_review_deadline(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_pilot_review_deadline(uuid,uuid)
 TO huahai_admin_data_rpc_owner,huahai_mqtt_provisioner;

ALTER TABLE iot.mqtt_admin_requests ADD COLUMN review_policy text NOT NULL DEFAULT 'DUAL'
 CHECK(review_policy IN ('DUAL','PILOT_ADMIN'));
ALTER TABLE iot.mqtt_admin_requests DROP CONSTRAINT mqtt_review_evidence_check;
ALTER TABLE iot.mqtt_admin_requests ADD CONSTRAINT mqtt_review_evidence_check CHECK (
 (status NOT IN ('APPROVED','APPLYING','APPLIED','REJECTED') OR
  (reviewer_id IS NOT NULL AND reviewed_at IS NOT NULL AND
   ((review_policy='DUAL' AND reviewer_id<>actor_id) OR
    (review_policy='PILOT_ADMIN' AND reviewer_id=actor_id))))
 AND (status NOT IN ('APPROVED','APPLYING','APPLIED') OR approved_expires_at IS NOT NULL));

CREATE FUNCTION iot.mqtt_request_review_valid(target uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT coalesce((SELECT q.reviewer_id IS NOT NULL AND q.reviewed_at<=clock_timestamp()
 AND q.status IN ('APPROVED','APPLYING','APPLIED')
 AND ((q.review_policy='DUAL' AND q.reviewer_id<>q.actor_id) OR
      (q.review_policy='PILOT_ADMIN' AND q.source_policy='DEVICE' AND q.reviewer_id=q.actor_id
       AND q.approved_expires_at<=iot.mqtt_pilot_review_deadline(q.gateway_id,q.actor_id)))
 FROM iot.mqtt_admin_requests q WHERE q.id=target), false)
$$;
REVOKE ALL ON FUNCTION iot.mqtt_request_review_valid(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_request_review_valid(uuid) TO huahai_mqtt_provisioner;

CREATE FUNCTION iot.mqtt_review_policy_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$ BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.review_policy<>'DUAL' THEN RAISE EXCEPTION 'PILOT policy requires approval transition'; END IF;
 ELSIF NEW.review_policy IS DISTINCT FROM OLD.review_policy THEN
  IF OLD.status<>'PENDING_REVIEW' OR NEW.status<>'APPROVED'
    OR OLD.review_policy<>'DUAL' OR NEW.review_policy<>'PILOT_ADMIN'
    OR NEW.source_policy<>'DEVICE' OR NEW.actor_id IS DISTINCT FROM NEW.reviewer_id
    OR iot.mqtt_pilot_review_deadline(NEW.gateway_id,NEW.actor_id) IS NULL THEN
   RAISE EXCEPTION 'MQTT review policy is immutable outside authorized pilot approval'; END IF;
 END IF; RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_review_policy_guard() FROM PUBLIC;
CREATE TRIGGER mqtt_review_policy_guard BEFORE INSERT OR UPDATE ON iot.mqtt_admin_requests
 FOR EACH ROW EXECUTE FUNCTION iot.mqtt_review_policy_guard();

DO $$ DECLARE definition text; old text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid)'::regprocedure);
 old:='(decision<>''CANCEL'' AND item.actor_id=actor)';
 IF position(old IN definition)=0 THEN RAISE EXCEPTION '010 review baseline mismatch'; END IF;
 definition:=replace(definition,old,
  '(decision<>''CANCEL'' AND item.actor_id=actor AND NOT (decision=''APPROVE'' AND item.source_policy=''DEVICE'' AND iot.mqtt_pilot_review_deadline(item.gateway_id,actor) IS NOT NULL))');
 old:='version=version+1,';
 IF position(old IN definition)=0 THEN RAISE EXCEPTION '010 version baseline mismatch'; END IF;
 definition:=replace(definition,old,
  'version=version+1, review_policy=CASE WHEN decision=''APPROVE'' AND item.actor_id=actor THEN ''PILOT_ADMIN'' ELSE item.review_policy END,');
 old:='now()+interval ''30 days'' ELSE approved_expires_at';
 IF position(old IN definition)=0 THEN RAISE EXCEPTION '010 expiry baseline mismatch'; END IF;
 definition:=replace(definition,old,
  'CASE WHEN item.actor_id=actor THEN least(now()+interval ''30 days'',iot.mqtt_pilot_review_deadline(item.gateway_id,actor)) ELSE now()+interval ''30 days'' END ELSE approved_expires_at');
 EXECUTE definition;
 definition:=pg_get_functiondef('iot.mqtt_admission_evidence_guard()'::regprocedure);
 old:='OR evidence.reviewer_id IS NULL OR evidence.reviewer_id=evidence.actor_id';
 IF position(old IN definition)=0 THEN RAISE EXCEPTION '010 evidence baseline mismatch'; END IF;
 EXECUTE replace(definition,old,'OR NOT iot.mqtt_request_review_valid(evidence.id)');
 definition:=pg_get_functiondef('admin_rpc.mqtt_station(uuid)'::regprocedure);
 old:='reviewer AND q.actor_id<>actor AND q.status=''PENDING_REVIEW''';
 IF position(old IN definition)=0 THEN RAISE EXCEPTION '010 view baseline mismatch'; END IF;
 definition:=replace(definition,old,
  'reviewer AND (q.actor_id<>actor OR (q.source_policy=''DEVICE'' AND iot.mqtt_pilot_review_deadline(q.gateway_id,actor) IS NOT NULL)) AND q.status=''PENDING_REVIEW''');
 EXECUTE definition;
 definition:=pg_get_functiondef('iot.mqtt_node_source(text)'::regprocedure);
 old:='AND a.approved_at<=clock_timestamp() AND a.expires_at>clock_timestamp()';
 IF position(old IN definition)=0 THEN RAISE EXCEPTION '010 ingress baseline mismatch'; END IF;
 EXECUTE replace(definition,old,old||' AND iot.mqtt_request_review_valid(a.request_id)');
END $$;
COMMIT;
