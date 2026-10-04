\set ON_ERROR_STOP on
-- Internal, first durable DEVICE observation activation. No anonymous access,
-- telemetry/quality rewrite, old-screen replacement or historical enrollment.
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_screen_activation_owner') THEN
  CREATE ROLE huahai_screen_activation_owner NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
END $$;
GRANT USAGE ON SCHEMA iot,admin_rpc,public TO huahai_screen_activation_owner;

CREATE TABLE iot.screen_auto_publication_policy (
 station_id UUID PRIMARY KEY REFERENCES iot.stations(station_id),
 enabled BOOLEAN NOT NULL DEFAULT true,
 reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE iot.screen_auto_publication_jobs (
 station_id UUID PRIMARY KEY REFERENCES iot.screen_auto_publication_policy(station_id),
 proof_event_id UUID NOT NULL REFERENCES iot.channel_ingest(event_id),
 status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','DONE','SKIPPED')),
 attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 revision_id UUID,
 last_reason TEXT,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 finished_at TIMESTAMPTZ
);
ALTER TABLE iot.screen_auto_publication_policy OWNER TO huahai_schema_owner;
ALTER TABLE iot.screen_auto_publication_jobs OWNER TO huahai_schema_owner;
ALTER TABLE iot.screen_auto_publication_policy ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.screen_auto_publication_policy FORCE ROW LEVEL SECURITY;
ALTER TABLE iot.screen_auto_publication_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.screen_auto_publication_jobs FORCE ROW LEVEL SECURITY;
CREATE POLICY activation_policy_owner ON iot.screen_auto_publication_policy
 TO huahai_screen_activation_owner USING(true) WITH CHECK(true);
CREATE POLICY activation_job_owner ON iot.screen_auto_publication_jobs
 TO huahai_screen_activation_owner USING(true) WITH CHECK(true);
GRANT SELECT,INSERT ON iot.screen_auto_publication_policy TO huahai_screen_activation_owner;
GRANT SELECT,INSERT,UPDATE ON iot.screen_auto_publication_jobs TO huahai_screen_activation_owner;
REVOKE ALL ON iot.screen_auto_publication_policy,iot.screen_auto_publication_jobs FROM PUBLIC,huahai_admin_login;

-- New NOLOGIN owner is not granted to a login. Only the fixed processing RPC
-- is executable by the existing persistence worker role.
DO $$ DECLARE table_value TEXT; BEGIN
 FOREACH table_value IN ARRAY ARRAY['organizations','stations','gateways','mqtt_identities',
  'sensor_configuration_state','sensor_configuration_versions','channel_ingest','channel_public_latest'] LOOP
  EXECUTE format('GRANT SELECT ON iot.%I TO huahai_screen_activation_owner',table_value);
  EXECUTE format('CREATE POLICY screen_activation_read ON iot.%I FOR SELECT TO huahai_screen_activation_owner USING(true)',table_value);
 END LOOP;
END $$;
GRANT SELECT,INSERT,UPDATE ON iot.screen_configuration_state TO huahai_screen_activation_owner;
CREATE POLICY screen_activation_state ON iot.screen_configuration_state
 TO huahai_screen_activation_owner USING(true) WITH CHECK(kind='station');
GRANT INSERT ON iot.audit_logs TO huahai_screen_activation_owner;
GRANT USAGE ON SEQUENCE iot.audit_logs_audit_id_seq TO huahai_screen_activation_owner;
CREATE POLICY screen_activation_audit ON iot.audit_logs FOR INSERT TO huahai_screen_activation_owner
 WITH CHECK(actor_type='SYSTEM' AND action='screen.auto_publish');
GRANT EXECUTE ON FUNCTION admin_rpc.screen_validate_config(JSONB,UUID) TO huahai_screen_activation_owner;

CREATE FUNCTION iot.screen_auto_enroll_new_station() RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN
 INSERT INTO iot.screen_auto_publication_policy(station_id,reason)
 VALUES(NEW.station_id,'New station: enable internal display after first durable DEVICE sample');
 RETURN NEW;
END $$;
ALTER FUNCTION iot.screen_auto_enroll_new_station() OWNER TO huahai_screen_activation_owner;
REVOKE ALL ON FUNCTION iot.screen_auto_enroll_new_station() FROM PUBLIC;
CREATE TRIGGER screen_auto_enroll_new_station AFTER INSERT ON iot.stations
 FOR EACH ROW EXECUTE FUNCTION iot.screen_auto_enroll_new_station();

CREATE FUNCTION iot.screen_auto_enqueue_stored() RETURNS TRIGGER
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN
 IF NEW.state='STORED' AND NEW.frozen->>'source_type'='DEVICE'
  AND EXISTS(SELECT 1 FROM iot.screen_auto_publication_policy p WHERE p.station_id=NEW.station_id AND p.enabled) THEN
  INSERT INTO iot.screen_auto_publication_jobs(station_id,proof_event_id)
  VALUES(NEW.station_id,NEW.event_id) ON CONFLICT(station_id) DO NOTHING;
 END IF;
 RETURN NEW;
EXCEPTION WHEN OTHERS THEN
 -- Display queue failure must never roll back durable telemetry. The separate
 -- worker reconciles eligible latest STORED rows before processing jobs.
 RAISE LOG 'screen auto activation enqueue failed: SQLSTATE %',SQLSTATE;
 RETURN NEW;
END $$;
ALTER FUNCTION iot.screen_auto_enqueue_stored() OWNER TO huahai_screen_activation_owner;
REVOKE ALL ON FUNCTION iot.screen_auto_enqueue_stored() FROM PUBLIC;
CREATE TRIGGER screen_auto_enqueue_stored AFTER INSERT OR UPDATE OF state ON iot.channel_ingest
 FOR EACH ROW WHEN(NEW.state='STORED') EXECUTE FUNCTION iot.screen_auto_enqueue_stored();

CREATE FUNCTION iot.screen_auto_valid_proof(proof UUID,target UUID) RETURNS BOOLEAN
LANGUAGE SQL STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT EXISTS(
  SELECT 1 FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations s ON s.station_id=g.station_id
  JOIN iot.organizations org USING(organization_id)
  JOIN iot.mqtt_identities m ON m.gateway_id=g.gateway_id
  JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  WHERE e.event_id=proof AND e.station_id=target AND g.station_id=target AND v.station_id=target
   AND v.node_id=g.node_id AND cs.reported_hash=v.payload_hash
   AND e.state='STORED' AND e.stored_at IS NOT NULL AND e.frozen->>'source_type'='DEVICE'
   AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND org.status='ACTIVE'
   AND s.source_type='DEVICE' AND s.data_truth IN ('FIELD_UNVERIFIED','FIELD_VERIFIED')
   AND m.source_policy='DEVICE' AND m.status='ACTIVE' AND m.sync_status='SYNCED'
   AND m.node_id=g.node_id AND m.expires_at>now()
   AND e.frozen->>'config_revision'=v.revision::text
   AND e.frozen->>'channel_id'=c->>'channel_id'
   AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND d->>'enabled'='true' AND c->>'enabled'='true'
 );
$$;
ALTER FUNCTION iot.screen_auto_valid_proof(UUID,UUID) OWNER TO huahai_screen_activation_owner;
REVOKE ALL ON FUNCTION iot.screen_auto_valid_proof(UUID,UUID) FROM PUBLIC;

CREATE FUNCTION service_rpc.screen_auto_publish_once() RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,admin_rpc,public AS $$
DECLARE job iot.screen_auto_publication_jobs; current_row iot.screen_configuration_state;
 station_row iot.stations; org_row iot.organizations; previous JSONB; result JSONB;
 config JSONB; profile JSONB; revision JSONB; proof UUID; new_revision_id UUID; count_value INTEGER;
BEGIN
 -- Latest projection reconciliation repairs a missed enqueue, without scanning
 -- legacy history or enrolling any pre-existing station implicitly.
 INSERT INTO iot.screen_auto_publication_jobs(station_id,proof_event_id)
 SELECT DISTINCT ON (p.station_id) p.station_id,x.event_id
 FROM iot.channel_public_latest x JOIN iot.screen_auto_publication_policy p USING(station_id)
 JOIN iot.channel_ingest e ON e.event_id=x.event_id
 WHERE p.enabled AND e.state='STORED' AND e.frozen->>'source_type'='DEVICE'
  AND NOT EXISTS(SELECT 1 FROM iot.screen_auto_publication_jobs j WHERE j.station_id=p.station_id)
 ORDER BY p.station_id,e.received_at DESC LIMIT 20 ON CONFLICT(station_id) DO NOTHING;
 SELECT * INTO job FROM iot.screen_auto_publication_jobs
 WHERE status='PENDING' AND next_attempt_at<=now() ORDER BY next_attempt_at,created_at
 FOR UPDATE SKIP LOCKED LIMIT 1;
 IF NOT FOUND THEN RETURN NULL; END IF;
 UPDATE iot.screen_auto_publication_jobs SET attempts=attempts+1 WHERE station_id=job.station_id;
 SELECT * INTO station_row FROM iot.stations WHERE station_id=job.station_id;
 SELECT * INTO org_row FROM iot.organizations WHERE organization_id=station_row.organization_id;
 SELECT * INTO current_row FROM iot.screen_configuration_state
 WHERE kind='station' AND target_id=job.station_id FOR UPDATE;
 previous:=current_row.state;
 IF station_row.status<>'ACTIVE' OR org_row.status<>'ACTIVE'
  OR NOT EXISTS(SELECT 1 FROM iot.screen_auto_publication_policy WHERE station_id=job.station_id AND enabled)
  OR previous#>>'{screen,status}'='DISABLED' OR previous#>>'{screen,published_revision_id}' IS NOT NULL THEN
  UPDATE iot.screen_auto_publication_jobs SET status='SKIPPED',last_reason='MANUAL_OR_INACTIVE_SCREEN',finished_at=now() WHERE station_id=job.station_id;
  RETURN jsonb_build_object('station_id',job.station_id,'status','SKIPPED');
 END IF;
 proof:=job.proof_event_id;
 IF NOT iot.screen_auto_valid_proof(proof,job.station_id) THEN
  SELECT e.event_id INTO proof FROM iot.channel_public_latest x JOIN iot.channel_ingest e USING(event_id)
  WHERE x.station_id=job.station_id AND iot.screen_auto_valid_proof(e.event_id,job.station_id)
  ORDER BY e.received_at DESC LIMIT 1;
 END IF;
 IF proof IS NULL OR NOT iot.screen_auto_valid_proof(proof,job.station_id) THEN
  UPDATE iot.screen_auto_publication_jobs SET next_attempt_at=now()+interval '15 seconds',last_reason='WAITING_VALID_APPLIED_DEVICE_PROOF' WHERE station_id=job.station_id;
  RETURN jsonb_build_object('station_id',job.station_id,'status','WAITING_DEVICE_PROOF');
 END IF;
 config:=jsonb_build_object('schema_version',1,'title',left(station_row.name,100),
  'company_name',left(org_row.name,100),'footer','','theme','ocean','font_size','normal','layout','standard',
  'modules',jsonb_build_array('overview','metrics','trends','devices','alerts'),
  'channel_refs','[]'::jsonb,'metric_codes','[]'::jsonb,'refresh_seconds',30,'trend_hours',6);
 SELECT state INTO profile FROM iot.screen_configuration_state WHERE kind='organization' AND target_id=station_row.organization_id;
 IF profile->>'published_revision_id' IS NOT NULL THEN
  SELECT r->'config' INTO config FROM jsonb_array_elements(profile->'revisions') r
  WHERE r->>'revision_id'=profile->>'published_revision_id';
  config:=jsonb_set(config,'{title}',to_jsonb(left(station_row.name,100)));
  config:=jsonb_set(config,'{channel_refs}','[]'::jsonb);
  config:=jsonb_set(config,'{metric_codes}','[]'::jsonb);
 END IF;
 PERFORM admin_rpc.screen_validate_config(config,job.station_id);
 new_revision_id:=gen_random_uuid();
 count_value:=coalesce(jsonb_array_length(previous->'revisions'),0);
 revision:=jsonb_build_object('revision_id',new_revision_id,'revision_no',count_value+1,'config',config,
  'published_by',NULL,'publisher_kind','SYSTEM','published_at',now(),'proof_event_id',proof,
  'hash',encode(public.digest(config::text,'sha256'),'hex'),'hash_format','POSTGRES_JSONB_SHA256_V1');
 IF previous IS NULL THEN
  result:=jsonb_build_object('storage_version',1,'screen',jsonb_build_object('station_id',job.station_id,
   'organization_id',station_row.organization_id,'station_name',station_row.name,'slug',job.station_id,
   'status','ACTIVE','version',1,'published_revision_id',new_revision_id,'publication_source','FIRST_STORED'),
   'draft',jsonb_build_object('version',1,'config',config),'revisions',jsonb_build_array(revision),'idempotency','{}'::jsonb);
 ELSE
  result:=jsonb_set(previous,'{storage_version}',to_jsonb(current_row.version+1));
  result:=jsonb_set(result,'{screen,version}',to_jsonb((previous#>>'{screen,version}')::bigint+1));
  result:=jsonb_set(result,'{screen,published_revision_id}',to_jsonb(new_revision_id));
  result:=jsonb_set(result,'{screen,publication_source}','"FIRST_STORED"'::jsonb);
  result:=jsonb_set(result,'{revisions}',coalesce(previous->'revisions','[]'::jsonb)||jsonb_build_array(revision));
 END IF;
 INSERT INTO iot.screen_configuration_state(kind,target_id,station_id,version,state)
 VALUES('station',job.station_id,job.station_id,coalesce(current_row.version,0)+1,result)
 ON CONFLICT(kind,target_id) DO NOTHING;
 IF NOT FOUND THEN
  -- A concurrently created manual screen must never be overwritten blindly.
  IF current_row.target_id IS NULL THEN
   UPDATE iot.screen_auto_publication_jobs SET next_attempt_at=now()+interval '1 second',last_reason='CONCURRENT_MANUAL_SCREEN' WHERE station_id=job.station_id;
   RETURN jsonb_build_object('station_id',job.station_id,'status','RETRY');
  END IF;
  UPDATE iot.screen_configuration_state SET version=current_row.version+1,state=result
  WHERE kind='station' AND target_id=job.station_id AND version=current_row.version;
 END IF;
 INSERT INTO iot.audit_logs(trace_id,actor_type,actor_id,action,object_type,object_id,before_hash,after_hash,context)
 VALUES(gen_random_uuid(),'SYSTEM','screen-first-stored','screen.auto_publish','screen',job.station_id::text,
  CASE WHEN previous IS NULL THEN NULL ELSE encode(public.digest(previous::text,'sha256'),'hex') END,
  encode(public.digest(result::text,'sha256'),'hex'),jsonb_build_object('organization_id',station_row.organization_id,
   'station_id',job.station_id,'proof_event_id',proof,'revision_id',new_revision_id,'source','FIRST_STORED'));
 UPDATE iot.screen_auto_publication_jobs SET status='DONE',proof_event_id=proof,revision_id=new_revision_id,last_reason=NULL,finished_at=now() WHERE station_id=job.station_id;
 RETURN jsonb_build_object('station_id',job.station_id,'status','PUBLISHED','revision_id',new_revision_id);
END $$;
ALTER FUNCTION service_rpc.screen_auto_publish_once() OWNER TO huahai_screen_activation_owner;
REVOKE ALL ON FUNCTION service_rpc.screen_auto_publish_once() FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION service_rpc.screen_auto_publish_once() TO huahai_worker;
GRANT USAGE ON SCHEMA service_rpc TO huahai_worker;
COMMIT;
