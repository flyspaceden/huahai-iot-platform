BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE iot.gateway_network_state (
 gateway_id uuid PRIMARY KEY REFERENCES iot.gateways, version bigint NOT NULL DEFAULT 0,
 last_request uuid, reported_mode text CHECK(reported_mode IN ('WIFI','LTE')),
 reported_at timestamptz
);
CREATE TABLE iot.gateway_network_requests (
 request_id uuid PRIMARY KEY, gateway_id uuid NOT NULL REFERENCES iot.gateways,
 node_id text NOT NULL, requested_by uuid NOT NULL REFERENCES iam.admin_users,
 mode text NOT NULL CHECK(mode IN ('WIFI','LTE')), ssid text NOT NULL,
 request_hash text NOT NULL, status text NOT NULL DEFAULT 'PENDING'
 CHECK(status IN ('PENDING','RESERVED','SENT','APPLIED','ROLLED_BACK','EXPIRED')),
 epoch bigint, nonce text, boot_id text, seq bigint, payload_sha256 text,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '5 minutes',
 completed_at timestamptz
);
CREATE UNIQUE INDEX gateway_network_one_pending ON iot.gateway_network_requests(gateway_id)
 WHERE status IN ('PENDING','RESERVED','SENT');
CREATE TABLE iot.gateway_network_private (
 request_id uuid PRIMARY KEY REFERENCES iot.gateway_network_requests, password text NOT NULL
);
ALTER TABLE iot.gateway_network_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_network_state FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_network_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_network_requests FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_network_private ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_network_private FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.gateway_network_state,iot.gateway_network_requests,iot.gateway_network_private
 FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;
CREATE POLICY network_control_admin ON iot.sensor_control_state TO huahai_admin_data_rpc_owner USING(iam.capability_allows_gateway(gateway_id));
CREATE POLICY network_hello_admin ON iot.sensor_control_hello_events TO huahai_admin_data_rpc_owner USING(iam.capability_allows_gateway(gateway_id));
CREATE POLICY network_baseline_admin ON iot.sensor_app_gateway_baselines TO huahai_admin_data_rpc_owner USING(iam.capability_allows_gateway(gateway_id));
GRANT USAGE ON SCHEMA service_rpc TO huahai_admin_data_rpc_owner,huahai_mqtt_provisioner;
CREATE POLICY network_state_admin ON iot.gateway_network_state TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_gateway(gateway_id)) WITH CHECK(iam.capability_allows_gateway(gateway_id));
CREATE POLICY network_request_admin ON iot.gateway_network_requests TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_gateway(gateway_id)) WITH CHECK(iam.capability_allows_gateway(gateway_id));
CREATE POLICY network_secret_admin ON iot.gateway_network_private TO huahai_admin_data_rpc_owner
 USING(EXISTS(SELECT 1 FROM iot.gateway_network_requests r WHERE r.request_id=gateway_network_private.request_id AND iam.capability_allows_gateway(r.gateway_id)))
 WITH CHECK(EXISTS(SELECT 1 FROM iot.gateway_network_requests r WHERE r.request_id=gateway_network_private.request_id AND iam.capability_allows_gateway(r.gateway_id)));
CREATE POLICY network_state_worker ON iot.gateway_network_state TO huahai_config_dispatch_owner USING(true) WITH CHECK(true);
CREATE POLICY network_request_worker ON iot.gateway_network_requests TO huahai_config_dispatch_owner USING(true) WITH CHECK(true);
CREATE POLICY network_secret_worker ON iot.gateway_network_private TO huahai_config_dispatch_owner USING(true) WITH CHECK(true);
GRANT SELECT,INSERT,UPDATE ON iot.gateway_network_state,iot.gateway_network_requests TO huahai_admin_data_rpc_owner,huahai_config_dispatch_owner;
GRANT SELECT,INSERT ON iot.gateway_network_private TO huahai_admin_data_rpc_owner;
GRANT SELECT,DELETE ON iot.gateway_network_private TO huahai_config_dispatch_owner;
GRANT SELECT ON iot.sensor_control_state,iot.sensor_control_hello_events,iot.sensor_app_gateway_baselines TO huahai_admin_data_rpc_owner;

CREATE FUNCTION service_rpc.gateway_network_busy(target uuid) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
DECLARE control iot.sensor_control_state%ROWTYPE; caps jsonb;
BEGIN
 SELECT * INTO control FROM iot.sensor_control_state WHERE gateway_id=target;
 SELECT capabilities INTO caps FROM iot.sensor_control_hello_events WHERE gateway_id=target AND control_epoch=control.control_epoch AND boot_nonce=control.current_boot_nonce AND boot_id=control.boot_id ORDER BY received_at DESC LIMIT 1;
 RETURN coalesce(caps->'network_change_busy'='true'::jsonb,false)
 OR EXISTS(SELECT 1 FROM iot.gateway_network_requests r WHERE r.gateway_id=target AND r.status IN ('PENDING','RESERVED','SENT') AND r.expires_at>clock_timestamp())
 OR EXISTS(SELECT 1 FROM iot.gateway_network_requests r WHERE r.gateway_id=target AND r.status IN ('SENT','RESERVED','EXPIRED') AND r.payload_sha256 IS NOT NULL AND r.expires_at<=clock_timestamp() AND NOT coalesce(control.last_hello_at>r.expires_at AND caps->'network_change_busy'='false'::jsonb,false));
END $$;
ALTER FUNCTION service_rpc.gateway_network_busy(uuid) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION service_rpc.gateway_network_busy(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION service_rpc.gateway_network_busy(uuid) TO huahai_admin_data_rpc_owner,huahai_mqtt_provisioner;

CREATE FUNCTION service_rpc.gateway_network_maintenance_busy(target uuid) RETURNS boolean LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
 SELECT EXISTS(SELECT 1 FROM iot.sensor_address_changes WHERE gateway_id=target
   AND ((status IN ('PENDING','RESERVED') AND expires_at>clock_timestamp()) OR status='SENT'
     OR (status='UNCERTAIN' AND reconciled_at IS NULL)))
 OR EXISTS(SELECT 1 FROM iot.sensor_diagnostic_reads WHERE gateway_id=target
   AND status IN ('PENDING','RESERVED','SENT') AND expires_at>clock_timestamp());
$$;
ALTER FUNCTION service_rpc.gateway_network_maintenance_busy(uuid) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION service_rpc.gateway_network_maintenance_busy(uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION service_rpc.gateway_network_maintenance_busy(uuid) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.gateway_network_snapshot(target uuid) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,iam,admin_rpc AS $$
DECLARE state_row iot.gateway_network_state%ROWTYPE; control iot.sensor_control_state%ROWTYPE;
 job iot.gateway_network_requests%ROWTYPE; caps jsonb; supported boolean:=false; fresh boolean:=false;
BEGIN
 IF target IS NULL OR NOT iam.capability_allows_gateway(target) OR NOT EXISTS(SELECT 1 FROM iot.gateways WHERE gateway_id=target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT * INTO state_row FROM iot.gateway_network_state WHERE gateway_id=target;
 SELECT * INTO control FROM iot.sensor_control_state WHERE gateway_id=target;
 SELECT capabilities INTO caps FROM iot.sensor_control_hello_events WHERE gateway_id=target AND control_epoch=control.control_epoch AND boot_nonce=control.current_boot_nonce AND boot_id=control.boot_id ORDER BY received_at DESC LIMIT 1;
 supported:=coalesce(caps->'network_settings_v1'='true'::jsonb,false);
 fresh:=coalesce(control.last_hello_at>clock_timestamp()-interval '90 seconds',false);
 SELECT * INTO job FROM iot.gateway_network_requests WHERE request_id=state_row.last_request AND gateway_id=target;
 RETURN jsonb_build_object('version',coalesce(state_row.version,0),'supported',supported,'online',fresh,
  'ready',coalesce(caps->>'local_health'='HEALTHY',false),
  'current_mode',CASE WHEN fresh AND supported AND caps->>'network_mode' IN ('WIFI','LTE') THEN caps->>'network_mode' ELSE NULL END,
  'request_id',job.request_id,'requested_mode',job.mode,'ssid',CASE WHEN job.mode='WIFI' THEN job.ssid ELSE NULL END,
  'status',CASE WHEN job.status IN ('PENDING','RESERVED','SENT') AND job.expires_at<=clock_timestamp() THEN 'EXPIRED' ELSE job.status END,
  'reported_at',state_row.reported_at,'maintenance_busy',service_rpc.gateway_network_maintenance_busy(target),
  'device_busy',service_rpc.gateway_network_busy(target) OR service_rpc.gateway_network_maintenance_busy(target));
END $$;

CREATE FUNCTION admin_rpc.gateway_network_get(target uuid) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iam,admin_rpc AS $$
BEGIN
 PERFORM iam.require_capability('gateway.read');
 RETURN admin_rpc.gateway_network_snapshot(target);
END $$;

CREATE FUNCTION admin_rpc.gateway_network_create(target uuid,request uuid,expected bigint,p_mode text,p_ssid text,p_password text,trace uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam,admin_rpc,public AS $$
DECLARE actor uuid; gateway iot.gateways%ROWTYPE; state_row iot.gateway_network_state%ROWTYPE;
 old_job iot.gateway_network_requests%ROWTYPE; info jsonb; fingerprint text; credential_busy boolean;
BEGIN
 actor:=iam.require_capability('gateway.update');
 IF target IS NULL OR request IS NULL OR trace IS NULL OR NOT iam.capability_allows_gateway(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text,51706));
 SELECT * INTO gateway FROM iot.gateways WHERE gateway_id=target FOR UPDATE;
 IF gateway.gateway_id IS NULL OR gateway.auth_status<>'ACTIVE' THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_DEVICE_NOT_READY'; END IF;
 IF p_mode IS NULL OR p_mode NOT IN ('WIFI','LTE') OR p_ssid IS NULL OR p_password IS NULL OR expected IS NULL OR expected<0
  OR (p_mode='WIFI' AND (octet_length(p_ssid) NOT BETWEEN 1 AND 32 OR octet_length(p_password) NOT BETWEEN 8 AND 63))
  OR (p_mode='LTE' AND (p_ssid<>'' OR p_password<>'')) OR p_ssid ~ '[[:cntrl:]]' OR p_password ~ '[[:cntrl:]]' THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_PROFILE_INVALID'; END IF;
 fingerprint:=encode(public.digest(jsonb_build_array(target,p_mode,p_ssid,p_password)::text,'sha256'),'hex');
 SELECT * INTO old_job FROM iot.gateway_network_requests WHERE request_id=request;
 IF FOUND THEN
  IF old_job.gateway_id<>target OR old_job.requested_by<>actor OR old_job.request_hash<>fingerprint THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_REQUEST_CONFLICT'; END IF;
  RETURN admin_rpc.gateway_network_snapshot(target);
 END IF;
 info:=admin_rpc.gateway_network_snapshot(target);
 IF NOT coalesce((info->>'supported')::boolean,false) OR NOT EXISTS(SELECT 1 FROM iot.sensor_app_gateway_baselines WHERE gateway_id=target AND hardware='ED1-V2' AND vendor_firmware='2.1.6') THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_PROGRAM_UPGRADE_REQUIRED'; END IF;
 IF NOT coalesce((info->>'ready')::boolean,false) OR NOT coalesce((info->>'online')::boolean,false) OR coalesce((info->>'device_busy')::boolean,true) THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_DEVICE_NOT_READY'; END IF;
 IF EXISTS(SELECT 1 FROM iot.mqtt_admin_requests WHERE gateway_id=target AND action IN ('ROTATE','RENEW') AND status IN ('PENDING_REVIEW','APPROVED','APPLYING')) THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_DEVICE_BUSY'; END IF;
 IF to_regclass('iot.mqtt_credential_migrations') IS NOT NULL THEN
  EXECUTE 'SELECT EXISTS(SELECT 1 FROM iot.mqtt_credential_migrations WHERE gateway_id=$1 AND phase NOT IN (''COMPLETE'',''EXPIRED''))' INTO credential_busy USING target;
  IF credential_busy THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_DEVICE_BUSY'; END IF;
 END IF;
 IF (info->>'version')::bigint<>expected THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_VERSION_CONFLICT'; END IF;
 IF EXISTS(SELECT 1 FROM iot.sensor_app_deployments WHERE gateway_id=target AND status NOT IN ('HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK')) THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_DEVICE_BUSY'; END IF;
 UPDATE iot.gateway_network_requests SET status='EXPIRED',completed_at=now() WHERE gateway_id=target AND status IN ('PENDING','RESERVED','SENT') AND expires_at<=clock_timestamp();
 IF EXISTS(SELECT 1 FROM iot.gateway_network_requests WHERE gateway_id=target AND status IN ('PENDING','RESERVED','SENT')) THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_CHANGE_BUSY'; END IF;
 INSERT INTO iot.gateway_network_requests(request_id,gateway_id,node_id,requested_by,mode,ssid,request_hash) VALUES(request,target,gateway.node_id,actor,p_mode,p_ssid,fingerprint);
 INSERT INTO iot.gateway_network_private VALUES(request,p_password);
 INSERT INTO iot.gateway_network_state(gateway_id,version,last_request) VALUES(target,1,request)
 ON CONFLICT(gateway_id) DO UPDATE SET version=gateway_network_state.version+1,last_request=request;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.network.create','audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),'organization_id',(SELECT organization_id FROM iot.stations WHERE station_id=gateway.station_id),'station_id',gateway.station_id,'reason_code','NETWORK_CHANGE_REQUESTED')),'gateway_network',request::text,NULL,jsonb_build_object('gateway_id',target,'mode',p_mode));
 RETURN admin_rpc.gateway_network_snapshot(target);
END $$;

CREATE FUNCTION service_rpc.gateway_network_claim() RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,service_rpc AS $$
DECLARE job iot.gateway_network_requests%ROWTYPE; control iot.sensor_control_state%ROWTYPE; secret text;
BEGIN
 UPDATE iot.gateway_network_requests SET status='EXPIRED',completed_at=now() WHERE status IN ('PENDING','RESERVED','SENT') AND expires_at<=clock_timestamp();
 DELETE FROM iot.gateway_network_private p USING iot.gateway_network_requests r WHERE p.request_id=r.request_id AND r.status IN ('EXPIRED','APPLIED','ROLLED_BACK');
 SELECT r.* INTO job FROM iot.gateway_network_requests r JOIN iot.sensor_control_state s USING(gateway_id)
 WHERE r.status='PENDING' AND s.last_hello_at>clock_timestamp()-interval '90 seconds'
 AND NOT service_rpc.gateway_network_maintenance_busy(r.gateway_id)
 AND coalesce((SELECT h.capabilities->'network_settings_v1'='true'::jsonb AND h.capabilities->>'local_health'='HEALTHY' AND coalesce(h.capabilities->'network_change_busy','false'::jsonb)='false'::jsonb FROM iot.sensor_control_hello_events h WHERE h.gateway_id=r.gateway_id AND h.control_epoch=s.control_epoch AND h.boot_nonce=s.current_boot_nonce AND h.boot_id=s.boot_id ORDER BY received_at DESC LIMIT 1),false)
 ORDER BY r.created_at LIMIT 1 FOR UPDATE OF r SKIP LOCKED;
 IF NOT FOUND THEN RETURN NULL; END IF;
 BEGIN
  PERFORM service_rpc.sensor_control_require_identity(job.node_id);
 EXCEPTION WHEN raise_exception THEN
  IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
   UPDATE iot.gateway_network_requests SET status='EXPIRED',completed_at=now() WHERE request_id=job.request_id;
   DELETE FROM iot.gateway_network_private WHERE request_id=job.request_id;
   RETURN NULL;
  END IF;
  RAISE;
 END;
 SELECT * INTO control FROM iot.sensor_control_state WHERE gateway_id=job.gateway_id FOR UPDATE;
 IF control.next_seq>=9223372036854775807 THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_SEQUENCE_EXHAUSTED'; END IF;
 SELECT password INTO secret FROM iot.gateway_network_private WHERE request_id=job.request_id;
 IF secret IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_SECRET_MISSING'; END IF;
 UPDATE iot.gateway_network_requests SET status='RESERVED',epoch=control.control_epoch,nonce=control.current_boot_nonce,boot_id=control.boot_id,seq=control.next_seq WHERE request_id=job.request_id;
 UPDATE iot.sensor_control_state SET next_seq=next_seq+1 WHERE gateway_id=job.gateway_id;
 RETURN jsonb_build_object('request_id',job.request_id,'node',job.node_id,'mode',job.mode,'ssid',job.ssid,'password',secret,'epoch',control.control_epoch,'nonce',control.current_boot_nonce,'seq',control.next_seq,'expires_at_ms',floor(extract(epoch FROM job.expires_at)*1000)::bigint);
END $$;

CREATE FUNCTION service_rpc.gateway_network_mark(request uuid,p_seq bigint,digest_value text) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot AS $$
BEGIN
 IF digest_value IS NULL OR digest_value !~ '^[0-9a-f]{64}$' THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_MARK_INVALID'; END IF;
 UPDATE iot.gateway_network_requests SET status='SENT',payload_sha256=digest_value WHERE request_id=request AND seq=p_seq AND status='RESERVED';
 RETURN FOUND;
END $$;

CREATE FUNCTION service_rpc.gateway_network_for_result(request uuid,p_node text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,service_rpc AS $$
DECLARE job iot.gateway_network_requests%ROWTYPE;
BEGIN
 PERFORM service_rpc.sensor_control_require_identity(p_node);
 SELECT * INTO job FROM iot.gateway_network_requests WHERE request_id=request AND node_id=p_node AND status IN ('SENT','EXPIRED','APPLIED','ROLLED_BACK');
 IF NOT FOUND THEN RETURN NULL; END IF;
 RETURN jsonb_build_object('request_id',job.request_id,'node',job.node_id,'mode',job.mode,'epoch',job.epoch,'seq',job.seq,'payload_sha256',job.payload_sha256);
END $$;

CREATE FUNCTION service_rpc.gateway_network_record(request uuid,p_node text,p_epoch bigint,p_nonce text,p_boot text,p_seq bigint,digest_value text,p_mode text,p_status text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,service_rpc AS $$
DECLARE job iot.gateway_network_requests%ROWTYPE; control iot.sensor_control_state%ROWTYPE; state_row iot.gateway_network_state%ROWTYPE;
BEGIN
 PERFORM service_rpc.sensor_control_require_identity(p_node);
 SELECT * INTO job FROM iot.gateway_network_requests WHERE request_id=request;
 PERFORM pg_advisory_xact_lock(hashtextextended(job.gateway_id::text,51706));
 SELECT * INTO job FROM iot.gateway_network_requests WHERE request_id=request FOR UPDATE;
 SELECT * INTO control FROM iot.sensor_control_state WHERE gateway_id=job.gateway_id FOR UPDATE;
 SELECT * INTO state_row FROM iot.gateway_network_state WHERE gateway_id=job.gateway_id FOR UPDATE;
 IF job.request_id IS NULL OR job.node_id<>p_node OR job.epoch IS DISTINCT FROM p_epoch OR job.seq IS DISTINCT FROM p_seq OR job.payload_sha256 IS DISTINCT FROM digest_value
 OR control.control_epoch IS DISTINCT FROM p_epoch OR control.current_boot_nonce IS DISTINCT FROM p_nonce OR control.boot_id IS DISTINCT FROM p_boot
 OR control.last_hello_at<=clock_timestamp()-interval '90 seconds'
 OR p_status NOT IN ('APPLIED','ROLLED_BACK') OR p_mode NOT IN ('WIFI','LTE') OR (p_status='APPLIED' AND p_mode<>job.mode)
 THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_RESULT_MISMATCH'; END IF;
 IF job.status=p_status THEN RETURN true; END IF;
 IF job.status NOT IN ('SENT','EXPIRED') THEN RAISE EXCEPTION 'HUAI_REASON:NETWORK_RESULT_MISMATCH'; END IF;
 UPDATE iot.gateway_network_requests SET status=p_status,completed_at=now() WHERE request_id=request;
 UPDATE iot.gateway_network_state SET version=version+1,reported_mode=p_mode,reported_at=clock_timestamp() WHERE gateway_id=job.gateway_id AND last_request=request;
 DELETE FROM iot.gateway_network_private WHERE request_id=request;
 RETURN true;
END $$;

ALTER FUNCTION admin_rpc.gateway_network_snapshot(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_network_snapshot(uuid) FROM PUBLIC,huahai_admin_login;
ALTER FUNCTION admin_rpc.gateway_network_get(uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.gateway_network_create(uuid,uuid,bigint,text,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION service_rpc.gateway_network_claim() OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.gateway_network_mark(uuid,bigint,text) OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.gateway_network_for_result(uuid,text) OWNER TO huahai_config_dispatch_owner;
ALTER FUNCTION service_rpc.gateway_network_record(uuid,text,bigint,text,text,bigint,text,text,text) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION admin_rpc.gateway_network_get(uuid),admin_rpc.gateway_network_create(uuid,uuid,bigint,text,text,text,uuid),service_rpc.gateway_network_claim(),service_rpc.gateway_network_mark(uuid,bigint,text),service_rpc.gateway_network_for_result(uuid,text),service_rpc.gateway_network_record(uuid,text,bigint,text,text,bigint,text,text,text) FROM PUBLIC,huahai_admin_login,huahai_config_dispatch;
GRANT EXECUTE ON FUNCTION admin_rpc.gateway_network_get(uuid),admin_rpc.gateway_network_create(uuid,uuid,bigint,text,text,text,uuid) TO huahai_admin_login;
GRANT EXECUTE ON FUNCTION service_rpc.gateway_network_claim(),service_rpc.gateway_network_mark(uuid,bigint,text),service_rpc.gateway_network_for_result(uuid,text),service_rpc.gateway_network_record(uuid,text,bigint,text,text,bigint,text,text,text) TO huahai_config_dispatch;
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.sensor_app_deployment_create(uuid,text,bigint,text,text,uuid)'::regprocedure);
 marker:='  INSERT INTO iot.sensor_app_gateway_state(gateway_id) VALUES(p_gateway) ON CONFLICT DO NOTHING;';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'network app-deployment baseline mismatch'; END IF;
 definition:=replace(definition,marker,E'  IF service_rpc.gateway_network_busy(p_gateway) THEN RAISE EXCEPTION ''HUAI_REASON:NETWORK_DEVICE_BUSY''; END IF;\n'||marker);
 EXECUTE definition;
END $$;
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.mqtt_submit(jsonb,text,uuid)'::regprocedure);
 marker:=' actor:=iam.require_capability(''gateway.update'');';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'network mqtt-submit baseline mismatch'; END IF;
 definition:=replace(definition,marker,marker||E'\n IF body->>''action'' IN (''ROTATE'',''RENEW'') AND NOT EXISTS(SELECT 1 FROM iot.mqtt_admin_requests WHERE actor_id=actor AND key_hash=idempotency_hash) THEN\n  IF NOT iam.capability_allows_gateway((body->>''gateway_id'')::uuid) THEN RAISE EXCEPTION ''HUAI_REASON:RESOURCE_NOT_FOUND''; END IF;\n  PERFORM pg_advisory_xact_lock(hashtextextended(body->>''gateway_id'',51706));\n  IF service_rpc.gateway_network_busy((body->>''gateway_id'')::uuid) THEN RAISE EXCEPTION ''HUAI_REASON:NETWORK_DEVICE_BUSY''; END IF;\n END IF;');
 EXECUTE definition;
END $$;
DO $$ DECLARE definition text; marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.sensor_address_change_create(uuid,uuid,text,text,integer,integer,boolean,uuid)'::regprocedure);
 marker:='  IF EXISTS(SELECT 1 FROM iot.sensor_address_changes WHERE gateway_id=target';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'network address-create baseline mismatch'; END IF;
 definition:=replace(definition,marker,E'  IF service_rpc.gateway_network_busy(target) THEN RAISE EXCEPTION ''HUAI_REASON:NETWORK_DEVICE_BUSY''; END IF;\n'||marker);
 EXECUTE definition;
 definition:=pg_get_functiondef('admin_rpc.sensor_diagnostic_create(uuid,uuid,text,integer,integer,integer,integer,uuid)'::regprocedure);
 marker:='  IF EXISTS(SELECT 1 FROM iot.sensor_diagnostic_reads WHERE gateway_id=target';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'network diagnostic-create baseline mismatch'; END IF;
 definition:=replace(definition,marker,E'  IF service_rpc.gateway_network_busy(target) THEN RAISE EXCEPTION ''HUAI_REASON:NETWORK_DEVICE_BUSY''; END IF;\n'||marker);
 EXECUTE definition;
 definition:=pg_get_functiondef('service_rpc.sensor_address_change_claim()'::regprocedure);
 marker:='    WHERE d.status=''PENDING'' AND d.expires_at>clock_timestamp()';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'network address-claim baseline mismatch'; END IF;
 definition:=replace(definition,marker,marker||E'\n      AND NOT service_rpc.gateway_network_busy(d.gateway_id)');
 EXECUTE definition;
 definition:=pg_get_functiondef('service_rpc.sensor_diagnostic_claim()'::regprocedure);
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION 'network diagnostic-claim baseline mismatch'; END IF;
 definition:=replace(definition,marker,marker||E'\n      AND NOT service_rpc.gateway_network_busy(d.gateway_id)');
 EXECUTE definition;
END $$;
COMMIT;
