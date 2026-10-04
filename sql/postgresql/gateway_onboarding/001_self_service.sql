-- Apply after mqtt/001-013 and sensor_config/001-018. Opt-in, no data backfill.
BEGIN;
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_gateway_onboarding_worker') THEN
  CREATE ROLE huahai_gateway_onboarding_worker NOLOGIN NOSUPERUSER NOBYPASSRLS;
 END IF;
END $$;
GRANT USAGE ON SCHEMA iot,service_rpc TO huahai_gateway_onboarding_worker;
GRANT EXECUTE ON FUNCTION iot.simple_device_management_enabled() TO huahai_gateway_onboarding_worker;
GRANT EXECUTE ON FUNCTION service_rpc.sensor_control_require_identity(text) TO huahai_gateway_onboarding_worker;
ALTER TABLE iot.sensor_app_gateway_baselines DROP CONSTRAINT sensor_app_gateway_baselines_commissioned_by_check;
ALTER TABLE iot.sensor_app_gateway_baselines ADD CONSTRAINT sensor_app_gateway_baselines_commissioned_by_check
 CHECK(commissioned_by IN ('OPERATOR_CLI','ONBOARDING_PROOF'));
GRANT SELECT,INSERT ON iot.sensor_app_gateway_baselines TO huahai_gateway_onboarding_worker;
CREATE POLICY onboarding_baseline ON iot.sensor_app_gateway_baselines TO huahai_gateway_onboarding_worker USING(true) WITH CHECK(true);
ALTER TABLE iot.gateways ADD COLUMN display_name varchar(120), ADD COLUMN install_position varchar(200);
CREATE OR REPLACE FUNCTION admin_rpc.gateway_json(row_value iot.gateways)
RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('gateway_id',row_value.gateway_id,'station_id',row_value.station_id,
 'gateway_code',row_value.gateway_code,'node_id',row_value.node_id,'serial_no',row_value.serial_no,
 'firmware_version',row_value.firmware_version,'auth_status',row_value.auth_status,'version',row_value.version)
 || CASE WHEN row_value.display_name IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
 'display_name',row_value.display_name,'install_position',row_value.install_position) END
$$;
CREATE TABLE iot.gateway_install_bundles (
 bundle_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 release_id uuid NOT NULL REFERENCES iot.sensor_app_releases(release_id),
 hardware text NOT NULL CHECK(hardware='ED1-V2'),
 vendor_firmware text NOT NULL CHECK(vendor_firmware='2.1.6'),
 manifest jsonb NOT NULL CHECK(jsonb_typeof(manifest)='object'),
 files jsonb NOT NULL CHECK(jsonb_typeof(files)='array'),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(release_id,hardware,vendor_firmware)
);
GRANT SELECT,INSERT ON iot.gateway_install_bundles TO huahai_config_dispatch_owner;
CREATE FUNCTION operator_rpc.gateway_install_bundle_register(m jsonb,f jsonb,apply_value boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE r iot.sensor_app_releases%ROWTYPE; old_bundle iot.gateway_install_bundles%ROWTYPE; id_value uuid;
DECLARE item jsonb; raw bytea; path_value text; seen text[]:=ARRAY[]::text[]; measured bigint:=0;
DECLARE canonical_files text; canonical_factory text; canonical text; expected jsonb;
BEGIN
 IF jsonb_typeof(m) IS DISTINCT FROM 'object' OR jsonb_typeof(f) IS DISTINCT FROM 'array'
 OR jsonb_array_length(f) NOT BETWEEN 1 AND 40 OR octet_length(f::text)>600000 OR apply_value IS NULL
 OR m->>'target_hardware' IS DISTINCT FROM 'ED1-V2'
 OR m->>'vendor_firmware_min' IS DISTINCT FROM '2.1.6'
 OR m->>'vendor_firmware_max' IS DISTINCT FROM '2.1.6'
 OR coalesce(m->>'install_sha256','') !~ '^[0-9a-f]{64}$'
 OR coalesce(m->>'template_sha256','') !~ '^[0-9a-f]{64}$'
 OR (apply_value AND coalesce(m->>'review_evidence_sha256','') !~ '^[0-9a-f]{64}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:INSTALL_BUNDLE_INVALID';
 END IF;
 SELECT * INTO r FROM iot.sensor_app_releases WHERE version=m->>'version';
 IF NOT FOUND OR r.package_sha256 IS DISTINCT FROM m->>'package_sha256' THEN
  RAISE EXCEPTION 'HUAI_REASON:REVIEWED_RELEASE_REQUIRED';
 END IF;
 IF m-ARRAY['package_sha256','template_sha256','allowed_factory_main_sha256','install_sha256','review_evidence_sha256']
 IS DISTINCT FROM r.manifest_raw::jsonb THEN RAISE EXCEPTION 'HUAI_REASON:INSTALL_BUNDLE_INVALID'; END IF;
 IF jsonb_typeof(coalesce(m->'allowed_factory_main_sha256','[]'::jsonb)) IS DISTINCT FROM 'array'
 OR jsonb_array_length(coalesce(m->'allowed_factory_main_sha256','[]'::jsonb))>32 THEN
  RAISE EXCEPTION 'HUAI_REASON:INSTALL_BUNDLE_INVALID';
 END IF;
 FOR item IN SELECT value FROM jsonb_array_elements(coalesce(m->'allowed_factory_main_sha256','[]'::jsonb)) LOOP
  IF jsonb_typeof(item) IS DISTINCT FROM 'string' OR (item#>>'{}') !~ '^[0-9a-f]{64}$' THEN
   RAISE EXCEPTION 'HUAI_REASON:INSTALL_BUNDLE_INVALID';
  END IF;
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(f) LOOP
  path_value:=item->>'path';
  IF jsonb_typeof(item) IS DISTINCT FROM 'object'
  OR item-ARRAY['path','size','sha256','body_b64']<>'{}'::jsonb
  OR jsonb_typeof(item->'path') IS DISTINCT FROM 'string'
  OR coalesce(path_value,'') !~ '^[A-Za-z0-9_./-]{1,160}$'
  OR string_to_array(path_value,'/') && ARRAY['','.','..'] OR path_value=ANY(seen)
  OR NOT (path_value IN ('main.py','app_slots.py','config_store.py','isrgrootx1.pem','ed1/manifest.json')
   OR path_value LIKE 'ed1/support/%' OR path_value LIKE 'ed1/apps/candidate/%')
  OR jsonb_typeof(item->'size') IS DISTINCT FROM 'number'
  OR coalesce(item->>'size','') !~ '^[0-9]{1,5}$'
  OR (item->>'size')::integer>98304
  OR coalesce(item->>'sha256','') !~ '^[0-9a-f]{64}$'
  OR jsonb_typeof(item->'body_b64') IS DISTINCT FROM 'string'
  OR length(item->>'body_b64')>131072 OR length(item->>'body_b64')%4<>0
  OR coalesce(item->>'body_b64','!') !~ '^[A-Za-z0-9+/]*={0,2}$' THEN
   RAISE EXCEPTION 'HUAI_REASON:INSTALL_FILE_INVALID';
  END IF;
  BEGIN raw:=decode(item->>'body_b64','base64'); EXCEPTION WHEN others THEN
   RAISE EXCEPTION 'HUAI_REASON:INSTALL_FILE_INVALID'; END;
  IF octet_length(raw)<>(item->>'size')::integer
  OR encode(public.digest(raw,'sha256'),'hex')<>item->>'sha256' THEN
   RAISE EXCEPTION 'HUAI_REASON:INSTALL_FILE_INVALID';
  END IF;
  IF path_value='ed1/manifest.json' AND item->>'sha256'<>r.package_sha256 THEN
   RAISE EXCEPTION 'HUAI_REASON:INSTALL_FILE_INVALID';
  END IF;
  IF path_value LIKE 'ed1/apps/candidate/%' THEN
   SELECT value INTO expected FROM jsonb_array_elements(r.manifest_raw::jsonb->'files')
    WHERE value->>'path'=substring(path_value FROM length('ed1/apps/candidate/')+1);
   IF expected IS NULL OR expected->>'sha256' IS DISTINCT FROM item->>'sha256'
   OR expected->>'size' IS DISTINCT FROM item->>'size' THEN
    RAISE EXCEPTION 'HUAI_REASON:INSTALL_FILE_INVALID';
   END IF;
  END IF;
  measured:=measured+octet_length(raw); seen:=array_append(seen,path_value);
 END LOOP;
 IF measured>393216 OR NOT seen @> ARRAY['main.py','app_slots.py','config_store.py','isrgrootx1.pem','ed1/manifest.json']
 OR EXISTS(SELECT 1 FROM jsonb_array_elements(r.manifest_raw::jsonb->'files')
  WHERE NOT ('ed1/apps/candidate/'||(value->>'path'))=ANY(seen)) THEN
  RAISE EXCEPTION 'HUAI_REASON:INSTALL_BUNDLE_INVALID';
 END IF;
 SELECT string_agg('{"path":"'||(value->>'path')||'","sha256":"'||(value->>'sha256')
 ||'","size":'||(value->>'size')||'}',',' ORDER BY (value->>'path') COLLATE "C") INTO canonical_files
 FROM jsonb_array_elements(f);
 SELECT '['||coalesce(string_agg('"'||(value#>>'{}')||'"',',' ORDER BY ordinality),'')||']' INTO canonical_factory
 FROM jsonb_array_elements(coalesce(m->'allowed_factory_main_sha256','[]'::jsonb)) WITH ORDINALITY;
 canonical:='{"allowed_factory_main_sha256":'||canonical_factory||',"files":['||canonical_files
 ||'],"package_sha256":"'||r.package_sha256||'","template_sha256":"'||(m->>'template_sha256')||'"}';
 IF encode(public.digest(convert_to(canonical,'UTF8'),'sha256'),'hex') IS DISTINCT FROM m->>'install_sha256' THEN
  RAISE EXCEPTION 'HUAI_REASON:INSTALL_DIGEST_INVALID';
 END IF;
 IF NOT apply_value THEN RETURN jsonb_build_object('verified',true,'registered',false); END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(r.release_id::text,73401));
 SELECT * INTO old_bundle FROM iot.gateway_install_bundles WHERE release_id=r.release_id
 AND hardware='ED1-V2' AND vendor_firmware='2.1.6';
 IF FOUND THEN
  IF old_bundle.manifest IS DISTINCT FROM m OR old_bundle.files IS DISTINCT FROM f THEN
   RAISE EXCEPTION 'HUAI_REASON:INSTALL_BUNDLE_IMMUTABLE';
  END IF;
  id_value:=old_bundle.bundle_id;
 ELSE
  INSERT INTO iot.gateway_install_bundles(release_id,hardware,vendor_firmware,manifest,files)
  VALUES(r.release_id,'ED1-V2','2.1.6',m,f) RETURNING bundle_id INTO id_value;
 END IF;
 RETURN jsonb_build_object('verified',true,'registered',true,'bundle_id',id_value);
END $$;
ALTER FUNCTION operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean) TO huahai_release_operator;
CREATE TABLE iot.gateway_onboardings (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 station_id uuid NOT NULL REFERENCES iot.stations(station_id), actor_id uuid NOT NULL REFERENCES iam.admin_users(user_id),
 phase text NOT NULL DEFAULT 'DRAFT' CHECK(phase IN ('DRAFT','DETECTED','PROVISIONING','INSTALL_READY','INSTALLING','WAITING_DEVICE','READY','CANCEL_PENDING','CANCELLED','EXPIRED')),
 version bigint NOT NULL DEFAULT 1 CHECK(version>0), key_hash text NOT NULL,
 display_name text NOT NULL DEFAULT '网关', install_position text NOT NULL DEFAULT '',
 hardware_hash text, probe jsonb, bundle_id uuid REFERENCES iot.gateway_install_bundles(bundle_id),
 mqtt_request_id uuid REFERENCES iot.mqtt_admin_requests(id), credential_version integer,
 previous_session_id uuid REFERENCES iot.gateway_onboardings(id), previous_approval_id uuid, previous_credential_version integer,
 install_nonce text NOT NULL DEFAULT encode(public.gen_random_bytes(24),'hex'),
 delivery_hash text, delivery_expires_at timestamptz, delivered_at timestamptz,
 control_epoch bigint NOT NULL DEFAULT 1, error_code text,
 next_attempt_at timestamptz NOT NULL DEFAULT now(),
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL DEFAULT now()+interval '24 hours',
 ready_at timestamptz, proof_boot_id text,
 UNIQUE(actor_id,key_hash)
);
CREATE UNIQUE INDEX gateway_onboarding_one_active ON iot.gateway_onboardings(gateway_id)
 WHERE phase NOT IN ('CANCELLED','EXPIRED');
CREATE UNIQUE INDEX gateway_onboarding_hardware_binding ON iot.gateway_onboardings(hardware_hash)
 WHERE hardware_hash IS NOT NULL AND phase NOT IN ('CANCELLED','EXPIRED');
CREATE TABLE iot.gateway_onboarding_actions (
 session_id uuid NOT NULL REFERENCES iot.gateway_onboardings(id), key_hash text NOT NULL,
 body_hash text NOT NULL, result jsonb NOT NULL, PRIMARY KEY(session_id,key_hash)
);
ALTER TABLE iot.gateway_onboardings ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_onboardings FORCE ROW LEVEL SECURITY;
CREATE POLICY onboarding_admin ON iot.gateway_onboardings TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_station(station_id)) WITH CHECK(iam.capability_allows_station(station_id));
CREATE POLICY onboarding_worker ON iot.gateway_onboardings TO huahai_gateway_onboarding_worker USING(true) WITH CHECK(true);
REVOKE ALL ON iot.gateway_onboardings,iot.gateway_onboarding_actions,iot.gateway_install_bundles FROM PUBLIC,huahai_admin_login;
GRANT SELECT,INSERT,UPDATE ON iot.gateway_onboardings,iot.gateway_onboarding_actions TO huahai_admin_data_rpc_owner;
GRANT SELECT ON iot.gateway_install_bundles TO huahai_admin_data_rpc_owner;
GRANT UPDATE(status) ON iot.mqtt_identities TO huahai_admin_data_rpc_owner;
GRANT SELECT,UPDATE ON iot.gateway_onboardings TO huahai_gateway_onboarding_worker;
GRANT SELECT ON iot.stations,iot.gateway_install_bundles,iot.gateways,iot.mqtt_admin_requests,iot.mqtt_identities,iot.sensor_app_releases TO huahai_gateway_onboarding_worker;
GRANT SELECT,INSERT,UPDATE ON iot.sensor_app_gateway_state,iot.sensor_app_gateway_capabilities TO huahai_gateway_onboarding_worker;
CREATE POLICY onboarding_state ON iot.sensor_app_gateway_state TO huahai_gateway_onboarding_worker USING(true) WITH CHECK(true);
CREATE POLICY onboarding_capabilities ON iot.sensor_app_gateway_capabilities TO huahai_gateway_onboarding_worker USING(true) WITH CHECK(true);

CREATE TABLE iot.gateway_onboarding_events (
 event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 session_id uuid NOT NULL REFERENCES iot.gateway_onboardings(id),
 source text NOT NULL, previous_phase text, phase text NOT NULL, credential_version integer,
 bundle_id uuid, reason_code text, occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON iot.gateway_onboarding_events FROM PUBLIC,huahai_admin_login;
GRANT SELECT,INSERT ON iot.gateway_onboarding_events TO huahai_admin_data_rpc_owner,
 huahai_gateway_onboarding_worker,huahai_mqtt_provisioner;
GRANT USAGE ON SEQUENCE iot.gateway_onboarding_events_event_id_seq TO huahai_admin_data_rpc_owner,
 huahai_gateway_onboarding_worker,huahai_mqtt_provisioner;
ALTER TABLE iot.gateway_onboarding_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.gateway_onboarding_events FORCE ROW LEVEL SECURITY;
CREATE POLICY onboarding_events_read ON iot.gateway_onboarding_events FOR SELECT TO huahai_admin_data_rpc_owner
 USING(EXISTS(SELECT 1 FROM iot.gateway_onboardings s WHERE s.id=session_id AND iam.capability_allows_station(s.station_id)));
CREATE POLICY onboarding_events_admin_insert ON iot.gateway_onboarding_events FOR INSERT TO huahai_admin_data_rpc_owner
 WITH CHECK(EXISTS(SELECT 1 FROM iot.gateway_onboardings s WHERE s.id=session_id AND iam.capability_allows_station(s.station_id)));
CREATE POLICY onboarding_events_service ON iot.gateway_onboarding_events TO huahai_gateway_onboarding_worker,huahai_mqtt_provisioner USING(true) WITH CHECK(true);
CREATE FUNCTION iot.gateway_onboarding_audit() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
BEGIN
 IF TG_OP='INSERT' OR OLD.phase IS DISTINCT FROM NEW.phase OR OLD.error_code IS DISTINCT FROM NEW.error_code THEN
  INSERT INTO iot.gateway_onboarding_events(session_id,source,previous_phase,phase,credential_version,bundle_id,reason_code)
  VALUES(NEW.id,current_user,CASE WHEN TG_OP='INSERT' THEN NULL ELSE OLD.phase END,
    NEW.phase,NEW.credential_version,NEW.bundle_id,coalesce(NEW.error_code,'ONBOARDING_'||NEW.phase));
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.gateway_onboarding_audit() FROM PUBLIC;
CREATE TRIGGER gateway_onboarding_audit AFTER INSERT OR UPDATE ON iot.gateway_onboardings
 FOR EACH ROW EXECUTE FUNCTION iot.gateway_onboarding_audit();

CREATE FUNCTION iot.gateway_onboarding_json(s iot.gateway_onboardings) RETURNS jsonb
LANGUAGE sql STABLE AS $$ SELECT jsonb_build_object('id',s.id,'gateway_id',s.gateway_id,'station_id',s.station_id,
 'phase',s.phase,'version',s.version,'bundle_id',s.bundle_id,'error_code',s.error_code,
 'expires_at',s.expires_at,'ready_at',s.ready_at,'created_at',s.created_at,'name',s.display_name,'install_position',s.install_position,
 'events',(SELECT coalesce(jsonb_agg(to_jsonb(e)),'[]') FROM (SELECT previous_phase,phase,reason_code,occurred_at FROM iot.gateway_onboarding_events WHERE session_id=s.id ORDER BY event_id DESC LIMIT 20) e)) $$;

CREATE FUNCTION admin_rpc.gateway_onboarding_begin(gateway uuid,name_value text,position_value text,key_hash_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam,admin_rpc AS $$
DECLARE actor uuid; g iot.gateways%ROWTYPE; s iot.gateway_onboardings%ROWTYPE; prior iot.gateway_onboardings%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.update');
 SELECT * INTO g FROM iot.gateways WHERE gateway_id=gateway;
 IF NOT FOUND OR NOT iam.capability_allows_station(g.station_id) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(gateway::text,73211));
 SELECT * INTO s FROM iot.gateway_onboardings WHERE actor_id=actor AND key_hash=key_hash_value;
 IF FOUND THEN
  IF s.gateway_id<>gateway OR s.display_name<>name_value OR s.install_position<>position_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  RETURN iot.gateway_onboarding_json(s);
 END IF;
 SELECT old.* INTO prior FROM iot.gateway_onboardings old
 LEFT JOIN iot.mqtt_identities i ON i.gateway_id=old.gateway_id
 WHERE old.gateway_id=gateway AND old.actor_id=actor AND old.ready_at IS NULL
 AND old.phase IN ('CANCELLED','EXPIRED') AND
 ((i.gateway_id IS NULL AND old.credential_version IS NULL) OR
  (i.status='REVOKED' AND i.sync_status='SYNCED' AND i.approval_id=old.mqtt_request_id AND i.credential_version=old.credential_version))
 ORDER BY old.created_at DESC LIMIT 1;
 IF EXISTS(SELECT 1 FROM iot.gateway_onboardings old WHERE old.gateway_id=gateway AND old.ready_at IS NOT NULL)
  OR ((g.auth_status<>'PENDING' OR EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=gateway)) AND prior.id IS NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
 IF EXISTS(SELECT 1 FROM iot.gateway_onboardings WHERE gateway_id=gateway AND phase NOT IN ('CANCELLED','EXPIRED')) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_ALREADY_STARTED'; END IF;
 INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,display_name,install_position)
 VALUES(gateway,g.station_id,actor,key_hash_value,name_value,position_value) RETURNING * INTO s;
 UPDATE iot.gateway_onboardings SET previous_session_id=prior.id,previous_approval_id=prior.mqtt_request_id,previous_credential_version=prior.credential_version WHERE id=s.id RETURNING * INTO s;
 UPDATE iot.gateway_onboardings SET control_epoch=coalesce((SELECT max(control_epoch)+1 FROM iot.gateway_onboardings old WHERE old.gateway_id=gateway AND old.id<>s.id),1) WHERE id=s.id RETURNING * INTO s;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.onboarding.begin',
  'audit_event',jsonb_build_object('occurred_at',now(),'trace_id',trace,'reason_code','GATEWAY_ONBOARDING_CREATED','station_id',g.station_id)),
  'gateway_onboarding',s.id::text,NULL,iot.gateway_onboarding_json(s));
 RETURN iot.gateway_onboarding_json(s);
END $$;

CREATE FUNCTION admin_rpc.gateway_onboarding_create(station uuid,name_value text,position_value text,serial_value text,key_hash_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam,admin_rpc AS $$
DECLARE actor uuid; s iot.gateway_onboardings%ROWTYPE; g uuid; suffix text;
BEGIN
 actor:=iam.require_capability('gateway.create');
 IF NOT iam.capability_allows_station(station) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(actor::text||key_hash_value,73212));
 SELECT * INTO s FROM iot.gateway_onboardings WHERE actor_id=actor AND key_hash=key_hash_value;
 IF FOUND THEN
  IF s.station_id<>station OR s.display_name<>name_value OR s.install_position<>position_value
    OR (SELECT serial_no FROM iot.gateways WHERE gateway_id=s.gateway_id) IS DISTINCT FROM serial_value THEN
   RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  RETURN iot.gateway_onboarding_json(s);
 END IF;
 suffix:=substr(encode(public.digest(actor::text||key_hash_value,'sha256'),'hex'),1,24);
 INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status,display_name,install_position)
 VALUES(station,'HH-GW-'||suffix,'pending-node-'||suffix,serial_value,'PENDING',name_value,position_value) RETURNING gateway_id INTO g;
 INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,display_name,install_position)
 VALUES(g,station,actor,key_hash_value,name_value,position_value) RETURNING * INTO s;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.onboarding.create',
  'audit_event',jsonb_build_object('occurred_at',now(),'trace_id',trace,'reason_code','GATEWAY_ONBOARDING_CREATED','station_id',station)),
  'gateway_onboarding',s.id::text,NULL,iot.gateway_onboarding_json(s));
 RETURN iot.gateway_onboarding_json(s);
END $$;

CREATE FUNCTION admin_rpc.gateway_onboarding_list(station uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
BEGIN
 PERFORM iam.require_capability('gateway.read');
 IF NOT iam.capability_allows_station(station) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN (SELECT coalesce(jsonb_agg(iot.gateway_onboarding_json(s) ORDER BY s.created_at DESC),'[]')
 FROM (SELECT * FROM iot.gateway_onboardings WHERE station_id=station ORDER BY created_at DESC LIMIT 100) s);
END $$;
CREATE FUNCTION admin_rpc.gateway_onboarding_get(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
DECLARE s iot.gateway_onboardings%ROWTYPE;
BEGIN
 PERFORM iam.require_capability('gateway.read');
 SELECT * INTO s FROM iot.gateway_onboardings WHERE id=target;
 IF NOT FOUND OR NOT iam.capability_allows_station(s.station_id) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN iot.gateway_onboarding_json(s);
END $$;
CREATE FUNCTION admin_rpc.gateway_install_bundles() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
BEGIN
 PERFORM iam.require_capability('gateway.read');
 RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('bundle_id',b.bundle_id,'hardware',b.hardware,
 'vendor_firmware',b.vendor_firmware,'version',r.version,'package_sha256',r.package_sha256)),'[]')
 FROM iot.gateway_install_bundles b JOIN iot.sensor_app_releases r USING(release_id));
END $$;

CREATE FUNCTION admin_rpc.gateway_onboarding_mutate(target uuid,expected bigint,operation text,body jsonb,key_hash_value text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam,admin_rpc AS $$
DECLARE actor uuid; s iot.gateway_onboardings%ROWTYPE; old_value jsonb; response jsonb; replay iot.gateway_onboarding_actions%ROWTYPE;
 digest_value text; request_value jsonb; bundle iot.gateway_install_bundles%ROWTYPE;
BEGIN
 actor:=iam.require_capability('gateway.update');
 SELECT * INTO s FROM iot.gateway_onboardings WHERE id=target;
 IF NOT FOUND OR s.actor_id<>actor OR NOT iam.capability_allows_station(s.station_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(s.gateway_id::text,73211));
 SELECT * INTO s FROM iot.gateway_onboardings WHERE id=target FOR UPDATE;
 digest_value:=encode(public.digest(operation||body::text,'sha256'),'hex');
 SELECT * INTO replay FROM iot.gateway_onboarding_actions WHERE session_id=target AND key_hash=key_hash_value;
 IF FOUND THEN
  IF replay.body_hash<>digest_value THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
  IF operation='delivery' THEN
   IF s.phase NOT IN ('INSTALLING','WAITING_DEVICE') OR s.delivery_expires_at<=now() THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DELIVERY_EXPIRED'; END IF;
  END IF;
  RETURN replay.result;
 END IF;
 IF s.version<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF s.expires_at<=now() OR s.phase IN ('READY','CANCEL_PENDING','CANCELLED','EXPIRED') THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_SESSION_CLOSED'; END IF;
 old_value:=iot.gateway_onboarding_json(s);
 IF operation='probe' THEN
  IF s.phase NOT IN ('DRAFT','DETECTED') THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_PHASE_INVALID'; END IF;
  IF body->>'vendor_firmware' IS DISTINCT FROM '2.1.6' OR body->>'hardware' IS DISTINCT FROM 'ED1-V2'
   OR coalesce(body->>'uid','') !~ '^[0-9a-f]{12,64}$' OR coalesce((body->>'free_bytes')::bigint,0)<524288
   OR (coalesce((body->>'existing_identity')::boolean,true) AND NOT EXISTS(
    SELECT 1 FROM iot.gateway_onboardings old WHERE old.id=(body->>'previous_session_id')::uuid
    AND old.gateway_id=s.gateway_id AND old.actor_id=actor AND old.ready_at IS NULL
    AND old.phase IN ('CANCELLED','EXPIRED')
    AND old.hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex'))) THEN
   RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
  IF body->>'previous_session_id' IS NOT NULL AND NOT EXISTS(
   SELECT 1 FROM iot.gateway_onboardings old WHERE old.id=(body->>'previous_session_id')::uuid
   AND old.gateway_id=s.gateway_id AND old.actor_id=actor
   AND old.phase IN ('CANCELLED','EXPIRED') AND old.ready_at IS NULL
   AND old.hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex')) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_DEVICE_NOT_COMPATIBLE'; END IF;
  UPDATE iot.gateway_onboardings SET phase='DETECTED',probe=body,
   hardware_hash=encode(public.digest(body->>'uid','sha256'),'hex') WHERE id=target;
 ELSIF operation='prepare' THEN
  IF s.phase<>'DETECTED' THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_PHASE_INVALID'; END IF;
  SELECT * INTO bundle FROM iot.gateway_install_bundles WHERE bundle_id=(body->>'bundle_id')::uuid;
  IF NOT FOUND OR bundle.hardware<>s.probe->>'hardware' OR bundle.vendor_firmware<>s.probe->>'vendor_firmware' THEN
   RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_NOT_COMPATIBLE'; END IF;
  IF EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id) THEN
   IF NOT EXISTS(SELECT 1 FROM iot.mqtt_identities i WHERE i.gateway_id=s.gateway_id AND i.status='REVOKED'
     AND i.sync_status='SYNCED' AND i.approval_id=s.previous_approval_id AND i.credential_version=s.previous_credential_version) THEN
    RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_EXISTING_GATEWAY'; END IF;
   UPDATE iot.mqtt_identities SET status='PENDING' WHERE gateway_id=s.gateway_id AND status='REVOKED';
  END IF;
  request_value:=admin_rpc.mqtt_submit(jsonb_build_object('gateway_id',s.gateway_id,'station_id',s.station_id,
   'action',CASE WHEN EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id) THEN 'ROTATE' ELSE 'ENROLL' END,
   'expected_version',coalesce((SELECT credential_version FROM iot.mqtt_identities WHERE gateway_id=s.gateway_id),0),'reason','后台新网关接入'),
   encode(public.digest('onboarding:'||target::text,'sha256'),'hex'),trace);
  UPDATE iot.gateway_onboardings SET phase='PROVISIONING',bundle_id=bundle.bundle_id,
   mqtt_request_id=(request_value->>'id')::uuid WHERE id=target;
 ELSIF operation='delivery' THEN
  IF s.phase NOT IN ('INSTALL_READY','INSTALLING','WAITING_DEVICE') OR coalesce(body->>'delivery_token','') !~ '^[A-Za-z0-9_-]{43,128}$' THEN
   RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_PHASE_INVALID'; END IF;
  UPDATE iot.gateway_onboardings SET delivery_hash=encode(public.digest(body->>'delivery_token','sha256'),'hex'),
   delivery_expires_at=now()+interval '15 minutes',phase='INSTALLING' WHERE id=target;
 ELSIF operation='installation-report' THEN
  IF s.phase NOT IN ('INSTALLING','WAITING_DEVICE') THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_PHASE_INVALID'; END IF;
  UPDATE iot.gateway_onboardings SET phase='WAITING_DEVICE',error_code=CASE WHEN body->>'success'='true' THEN NULL ELSE 'LOCAL_INSTALL_INTERRUPTED' END WHERE id=target;
 ELSIF operation='cancel' THEN
  UPDATE iot.gateway_onboardings SET phase='CANCEL_PENDING',delivery_hash=NULL WHERE id=target;
 ELSE RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_OPERATION_INVALID'; END IF;
 UPDATE iot.gateway_onboardings SET version=version+1 WHERE id=target RETURNING * INTO s;
 response:=iot.gateway_onboarding_json(s);
 INSERT INTO iot.gateway_onboarding_actions VALUES(target,key_hash_value,digest_value,response);
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','gateway.onboarding.'||operation,
  'audit_event',jsonb_build_object('occurred_at',now(),'trace_id',trace,'reason_code','GATEWAY_ONBOARDING_UPDATED','station_id',s.station_id)),
  'gateway_onboarding',s.id::text,old_value,response);
 RETURN response;
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_HARDWARE_ALREADY_BOUND';
END $$;
DO $$ DECLARE sig text; BEGIN
 FOREACH sig IN ARRAY ARRAY['gateway_onboarding_create(uuid,text,text,text,text,uuid)','gateway_onboarding_begin(uuid,text,text,text,uuid)','gateway_onboarding_list(uuid)',
 'gateway_onboarding_get(uuid)','gateway_install_bundles()',
 'gateway_onboarding_mutate(uuid,bigint,text,jsonb,text,uuid)'] LOOP
  EXECUTE 'ALTER FUNCTION admin_rpc.'||sig||' OWNER TO huahai_admin_data_rpc_owner';
  EXECUTE 'REVOKE ALL ON FUNCTION admin_rpc.'||sig||' FROM PUBLIC';
  EXECUTE 'GRANT EXECUTE ON FUNCTION admin_rpc.'||sig||' TO huahai_admin_login';
 END LOOP;
END $$;
CREATE POLICY onboarding_station_read ON iot.stations FOR SELECT TO huahai_gateway_onboarding_worker USING(true);
CREATE POLICY onboarding_gateway_read ON iot.gateways FOR SELECT TO huahai_gateway_onboarding_worker USING(true);
CREATE POLICY onboarding_request_read ON iot.mqtt_admin_requests FOR SELECT TO huahai_gateway_onboarding_worker USING(true);
CREATE POLICY onboarding_request_cancel ON iot.mqtt_admin_requests FOR UPDATE TO huahai_gateway_onboarding_worker USING(true) WITH CHECK(true);
GRANT UPDATE(status,version) ON iot.mqtt_admin_requests TO huahai_gateway_onboarding_worker;
CREATE POLICY onboarding_release_read ON iot.sensor_app_releases FOR SELECT TO huahai_gateway_onboarding_worker USING(true);
CREATE POLICY onboarding_mqtt_cleanup ON iot.gateway_onboardings TO huahai_mqtt_provisioner USING(true) WITH CHECK(true);
GRANT SELECT,UPDATE ON iot.gateway_onboardings TO huahai_mqtt_provisioner;
CREATE FUNCTION iot.gateway_onboarding_binding_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
BEGIN
 IF (NEW.station_id,NEW.node_id) IS DISTINCT FROM (OLD.station_id,OLD.node_id)
  AND EXISTS(SELECT 1 FROM iot.gateway_onboardings WHERE gateway_id=OLD.gateway_id AND phase NOT IN ('CANCELLED','EXPIRED')) THEN
  RAISE EXCEPTION 'HUAI_REASON:ONBOARDING_BINDING_FROZEN';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER gateway_onboarding_binding_guard BEFORE UPDATE OF station_id,node_id ON iot.gateways
 FOR EACH ROW EXECUTE FUNCTION iot.gateway_onboarding_binding_guard();
COMMIT;
