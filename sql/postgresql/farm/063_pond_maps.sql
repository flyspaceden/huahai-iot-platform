-- Independent map documents and durable paid-attempt boundaries; no historical backfill.
BEGIN;
ALTER TABLE farm.media_assets ADD COLUMN upload_purpose text CHECK(upload_purpose IS NULL OR upload_purpose='POND_MAP');

CREATE TABLE farm.pond_map_documents (
 map_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 asset_id uuid NOT NULL,title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 image_sha256 text NOT NULL CHECK(image_sha256 ~ '^[a-f0-9]{64}$'),default_group_id uuid,
 version bigint NOT NULL DEFAULT 1 CHECK(version=1),created_by uuid NOT NULL REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(organization_id,map_id),UNIQUE(organization_id,asset_id),
 FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id),
 FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id),
 FOREIGN KEY(organization_id,station_id,default_group_id) REFERENCES farm.management_groups(organization_id,station_id,group_id)
);
CREATE TABLE farm.pond_map_jobs (
 job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,map_id uuid NOT NULL,
 input_asset_id uuid NOT NULL,image_sha256 text NOT NULL,input_map_version bigint NOT NULL,
 created_by uuid NOT NULL REFERENCES farm.business_users,auth_origin text NOT NULL CHECK(auth_origin IN ('BUSINESS','IAM')),
 admin_user_id uuid REFERENCES iam.admin_users,
 CHECK((auth_origin='IAM')=(admin_user_id IS NOT NULL)),
 provider_code text NOT NULL,model text NOT NULL,processing_version text NOT NULL,provider_profile text NOT NULL,
 state text NOT NULL DEFAULT 'QUEUED' CHECK(state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED_BEFORE_ATTEMPT','UNKNOWN','HELD_PERMISSION')),
 version bigint NOT NULL DEFAULT 1,lease_token uuid,lease_until timestamptz,attempts integer NOT NULL DEFAULT 0,
 attempt_started_at timestamptz,error_code text,apply_state text NOT NULL DEFAULT 'PENDING',result_json jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),finished_at timestamptz,
 UNIQUE(organization_id,job_id),FOREIGN KEY(organization_id,map_id) REFERENCES farm.pond_map_documents(organization_id,map_id),
 FOREIGN KEY(organization_id,input_asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE INDEX pond_map_jobs_queue ON farm.pond_map_jobs(state,created_at);
CREATE INDEX pond_map_jobs_image ON farm.pond_map_jobs(organization_id,image_sha256,provider_profile);
CREATE TABLE farm.pond_map_items (
 item_id uuid PRIMARY KEY,organization_id uuid NOT NULL,job_id uuid NOT NULL,map_id uuid NOT NULL,
 position integer NOT NULL,code_text text,normalized_code text,area_text text,
 area_value numeric,area_unit text,bbox jsonb,source_text text,uncertainties jsonb NOT NULL,
 readable boolean NOT NULL,state text NOT NULL DEFAULT 'NEEDS_REVIEW',reason_codes jsonb NOT NULL,
 matched_unit_id uuid,version bigint NOT NULL DEFAULT 1,created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(job_id,position),UNIQUE(organization_id,item_id),
 FOREIGN KEY(organization_id,job_id) REFERENCES farm.pond_map_jobs(organization_id,job_id),
 FOREIGN KEY(organization_id,map_id) REFERENCES farm.pond_map_documents(organization_id,map_id),
 FOREIGN KEY(organization_id,matched_unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 CHECK(state IN ('NEEDS_REVIEW','AUTO_CREATED','MATCHED','CREATED','CORRECTED','KEPT_EXISTING','IGNORED'))
);
CREATE TABLE farm.pond_map_decisions (
 decision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,item_id uuid NOT NULL,
 actor_id uuid NOT NULL REFERENCES farm.business_users,decision text NOT NULL,payload jsonb NOT NULL,
 before_value jsonb NOT NULL,after_value jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,item_id) REFERENCES farm.pond_map_items(organization_id,item_id)
);
CREATE TABLE farm.unit_area_revisions (
 area_revision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,unit_id uuid NOT NULL,
 item_id uuid NOT NULL,actor_id uuid NOT NULL REFERENCES farm.business_users,
 old_area_value numeric(18,3),old_area_unit text,new_area_value numeric(18,3),new_area_unit text,
 previous_unit_version bigint NOT NULL,unit_version bigint NOT NULL,reason text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,item_id) REFERENCES farm.pond_map_items(organization_id,item_id)
);

CREATE FUNCTION farm.pond_map_member() RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT 1 FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE m.organization_id=farm.company() AND m.user_id=farm.actor() AND m.status='ACTIVE' AND b.status='ACTIVE')
$$;
REVOKE ALL ON FUNCTION farm.pond_map_member() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_map_member() TO huahai_farm_runtime;
DO $$ DECLARE target text; BEGIN
 FOREACH target IN ARRAY ARRAY['pond_map_documents','pond_map_jobs','pond_map_items','pond_map_decisions','unit_area_revisions'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',target);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',target);
  EXECUTE format('CREATE POLICY company_member ON farm.%I TO huahai_farm_runtime USING(organization_id=farm.company() AND farm.pond_map_member()) WITH CHECK(organization_id=farm.company() AND farm.pond_map_member())',target);
  EXECUTE format('CREATE POLICY pond_worker_internal ON farm.%I TO huahai_admin_rpc_owner USING(true) WITH CHECK(true)',target);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_farm_runtime',target);
  EXECUTE format('GRANT SELECT,INSERT,UPDATE ON farm.%I TO huahai_admin_rpc_owner',target);
 END LOOP;
END $$;
GRANT UPDATE ON farm.pond_map_items TO huahai_farm_runtime;
CREATE TRIGGER immutable_document BEFORE UPDATE OR DELETE ON farm.pond_map_documents FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
CREATE FUNCTION farm.pond_map_source_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
 IF TG_TABLE_NAME='media_assets' THEN
  IF NEW.upload_purpose IS DISTINCT FROM OLD.upload_purpose THEN RAISE EXCEPTION 'HUAI_REASON:POND_MAP_SOURCE_IMMUTABLE'; END IF;
 ELSIF TG_TABLE_NAME='pond_map_documents' THEN
  IF NOT EXISTS(SELECT 1 FROM farm.media_assets a WHERE a.organization_id=NEW.organization_id AND a.asset_id=NEW.asset_id
   AND a.upload_purpose='POND_MAP' AND a.upload_state='VERIFIED' AND a.sha256=NEW.image_sha256
   AND a.content_type IN ('image/png','image/jpeg') AND a.byte_size<=8388608) THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_MAP_INPUT_INVALID'; END IF;
 ELSIF TG_OP='INSERT' THEN
  IF NOT EXISTS(SELECT 1 FROM farm.pond_map_documents d WHERE d.organization_id=NEW.organization_id AND d.map_id=NEW.map_id
   AND d.asset_id=NEW.input_asset_id AND d.image_sha256=NEW.image_sha256 AND d.version=NEW.input_map_version) THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_MAP_INPUT_INVALID'; END IF;
 ELSE
  IF (to_jsonb(NEW)-ARRAY['state','version','lease_token','lease_until','attempts','attempt_started_at','error_code','apply_state','result_json','finished_at'])
   IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','version','lease_token','lease_until','attempts','attempt_started_at','error_code','apply_state','result_json','finished_at'])
   OR (OLD.result_json IS NOT NULL AND NEW.result_json IS DISTINCT FROM OLD.result_json)
   OR (OLD.attempt_started_at IS NOT NULL AND NEW.attempt_started_at IS DISTINCT FROM OLD.attempt_started_at) THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_MAP_SOURCE_IMMUTABLE'; END IF;
 END IF; RETURN NEW;
END $$;
CREATE TRIGGER immutable_map_purpose BEFORE UPDATE OF upload_purpose ON farm.media_assets FOR EACH ROW EXECUTE FUNCTION farm.pond_map_source_guard();
CREATE TRIGGER map_input_boundary BEFORE INSERT ON farm.pond_map_documents FOR EACH ROW EXECUTE FUNCTION farm.pond_map_source_guard();
CREATE TRIGGER immutable_job_input BEFORE INSERT OR UPDATE ON farm.pond_map_jobs FOR EACH ROW EXECUTE FUNCTION farm.pond_map_source_guard();
CREATE TRIGGER immutable_decision BEFORE UPDATE OR DELETE ON farm.pond_map_decisions FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
CREATE TRIGGER immutable_area_history BEFORE UPDATE OR DELETE ON farm.unit_area_revisions FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
CREATE FUNCTION farm.pond_map_item_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
 IF (to_jsonb(NEW)-ARRAY['state','reason_codes','matched_unit_id','version']) IS DISTINCT FROM
    (to_jsonb(OLD)-ARRAY['state','reason_codes','matched_unit_id','version']) THEN
  RAISE EXCEPTION 'HUAI_REASON:POND_MAP_SOURCE_IMMUTABLE';
 END IF; RETURN NEW;
END $$;
CREATE TRIGGER immutable_extraction BEFORE UPDATE ON farm.pond_map_items FOR EACH ROW EXECUTE FUNCTION farm.pond_map_item_guard();

-- This resolver returns current IAM facts, never an authorization snapshot saved by the caller.
CREATE FUNCTION farm.pond_map_iam_context(actor_ref uuid,admin_ref uuid,org uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,farm AS $$
DECLARE roles text[]; station_ids uuid[]; restricted boolean; company_write boolean; settings iam.function_permission_sets%ROWTYPE;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM farm.business_users b JOIN iam.admin_users a ON a.user_id=b.linked_admin_user_id
  WHERE b.user_id=actor_ref AND b.status='ACTIVE' AND a.user_id=admin_ref AND a.status='ACTIVE') THEN RETURN NULL; END IF;
 SELECT coalesce(array_agg(r.role_code),'{}') INTO roles FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
 WHERE ur.user_id=admin_ref AND r.status='ACTIVE' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now());
 IF cardinality(roles)=0 THEN RETURN NULL; END IF;
 SELECT ('PLATFORM_SUPER_ADMIN'=ANY(roles)) OR EXISTS(
  SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=admin_ref AND s.organization_id=org
  AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) INTO company_write;
 IF NOT company_write AND NOT ('AUDITOR'=ANY(roles)) THEN RETURN NULL; END IF;
 IF ((roles && ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER','CONTROL_OPERATOR']) OR EXISTS(
  SELECT 1 FROM iam.admin_users WHERE user_id=admin_ref AND mfa_status='ENROLLED')) AND NOT EXISTS(
  SELECT 1 FROM iam.admin_users a JOIN iam.admin_mfa_credentials c USING(user_id)
  WHERE a.user_id=admin_ref AND a.mfa_status='ENROLLED' AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL) THEN RETURN NULL; END IF;
 SELECT * INTO settings FROM iam.function_permission_sets WHERE user_id=admin_ref AND organization_id=org;
 IF FOUND AND (settings.surface_mode='SCREEN_ONLY' OR EXISTS(SELECT 1 FROM jsonb_array_elements(settings.grants) g
   WHERE g->>'permission_code'='surface.backend.access' AND g->'allowed'='false'::jsonb)) THEN RETURN NULL; END IF;
 SELECT EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=admin_ref) INTO restricted;
 SELECT coalesce(array_agg(station_id),'{}') INTO station_ids FROM iam.user_station_scopes
 WHERE user_id=admin_ref AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now());
 RETURN jsonb_build_object('admin_user_id',admin_ref,'iam_stations',CASE WHEN restricted THEN to_jsonb(station_ids) ELSE 'null'::jsonb END,
  'platform_super_admin','PLATFORM_SUPER_ADMIN'=ANY(roles),'company_write_allowed',company_write,
  'company_permission_owner',iam.company_permission_owner_active(admin_ref,org));
END $$;
ALTER FUNCTION farm.pond_map_iam_context(uuid,uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.pond_map_iam_context(uuid,uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_map_iam_context(uuid,uuid,uuid) TO huahai_farm_runtime;

-- Internal worker capabilities have no HTTP route and cannot write production_units.
CREATE FUNCTION farm.pond_map_claim(allow_attempt boolean DEFAULT false,requested uuid DEFAULT NULL) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE selected farm.pond_map_jobs%ROWTYPE;
BEGIN
 UPDATE farm.pond_map_jobs SET state='UNKNOWN',error_code='POND_MAP_ATTEMPT_UNKNOWN',version=version+1
 WHERE state='RUNNING' AND lease_until<=clock_timestamp() AND attempt_started_at IS NOT NULL AND (requested IS NULL OR job_id=requested);
 SELECT * INTO selected FROM farm.pond_map_jobs WHERE (requested IS NULL OR job_id=requested) AND ((allow_attempt IS TRUE AND (state='QUEUED' OR
  (state='RUNNING' AND lease_until<=clock_timestamp() AND attempt_started_at IS NULL)))
  OR (state='SUCCEEDED' AND apply_state='PENDING' AND result_json IS NOT NULL AND lease_until<=clock_timestamp()))
 ORDER BY created_at,job_id FOR UPDATE SKIP LOCKED LIMIT 1;
 IF NOT FOUND THEN RETURN NULL; END IF;
 UPDATE farm.pond_map_jobs SET state=CASE WHEN state='SUCCEEDED' THEN state ELSE 'RUNNING' END,
  lease_token=gen_random_uuid(),lease_until=clock_timestamp()+interval '90 seconds',
  attempts=attempts+CASE WHEN state='SUCCEEDED' THEN 0 ELSE 1 END,version=version+1 WHERE job_id=selected.job_id RETURNING * INTO selected;
 RETURN to_jsonb(selected);
END $$;
CREATE FUNCTION farm.pond_map_transition(target uuid,token uuid,operation text,body jsonb DEFAULT '{}'::jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE selected farm.pond_map_jobs%ROWTYPE; item jsonb;
BEGIN
 SELECT * INTO selected FROM farm.pond_map_jobs WHERE job_id=target AND lease_token=token FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:POND_MAP_LEASE_CONFLICT'; END IF;
 IF operation='READ' THEN RETURN to_jsonb(selected);
 ELSIF operation='STARTED' THEN
  IF selected.state<>'RUNNING' OR selected.lease_until<=clock_timestamp() OR selected.attempt_started_at IS NOT NULL THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_MAP_LEASE_CONFLICT'; END IF;
  UPDATE farm.pond_map_jobs SET attempt_started_at=clock_timestamp(),version=version+1 WHERE job_id=target;
 ELSIF operation='EXTRACTION' THEN
  IF selected.state NOT IN ('RUNNING','UNKNOWN') OR selected.attempt_started_at IS NULL OR selected.result_json IS NOT NULL
   OR body->>'image_sha256' IS DISTINCT FROM selected.image_sha256
   OR body->>'provider_code' IS DISTINCT FROM selected.provider_code OR body->>'model' IS DISTINCT FROM selected.model
   OR body->>'processing_version' IS DISTINCT FROM selected.processing_version
   OR jsonb_typeof(body->'items') IS DISTINCT FROM 'array' OR jsonb_array_length(body->'items')>1000 OR pg_column_size(body)>2000000 THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_MAP_RESULT_BINDING_INVALID'; END IF;
  UPDATE farm.pond_map_jobs SET state='SUCCEEDED',result_json=body,error_code=NULL,finished_at=clock_timestamp(),version=version+1 WHERE job_id=target;
  FOR item IN SELECT value FROM jsonb_array_elements(body->'items') LOOP
   INSERT INTO farm.pond_map_items(item_id,organization_id,job_id,map_id,position,code_text,normalized_code,area_text,
    area_value,area_unit,bbox,source_text,uncertainties,readable,reason_codes)
   VALUES((item->>'item_id')::uuid,selected.organization_id,target,selected.map_id,(item->>'position')::int,
    item->>'code_text',item->>'normalized_code',item->>'area_text',(item->>'area_value')::numeric,item->>'area_unit',
    item->'bbox',item->>'source_text',item->'uncertainties',(item->>'readable')::boolean,item->'reason_codes');
  END LOOP;
 ELSIF operation IN ('FAILED_BEFORE_ATTEMPT','UNKNOWN') THEN
  IF selected.state<>'RUNNING' OR (operation='FAILED_BEFORE_ATTEMPT' AND selected.attempt_started_at IS NOT NULL) THEN
   RAISE EXCEPTION 'HUAI_REASON:POND_MAP_LEASE_CONFLICT'; END IF;
  UPDATE farm.pond_map_jobs SET state=operation,error_code=left(body->>'error_code',100),finished_at=clock_timestamp(),version=version+1 WHERE job_id=target;
 ELSIF operation IN ('HELD_PERMISSION','FINISH') THEN
  IF selected.state<>'SUCCEEDED' OR selected.result_json IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:POND_MAP_LEASE_CONFLICT'; END IF;
  UPDATE farm.pond_map_jobs SET state=CASE WHEN operation='HELD_PERMISSION' THEN operation ELSE state END,
   apply_state=CASE WHEN operation='HELD_PERMISSION' THEN 'HELD_PERMISSION'
    WHEN EXISTS(SELECT 1 FROM farm.pond_map_items WHERE job_id=target AND state='NEEDS_REVIEW') THEN 'REVIEW_REQUIRED'
    ELSE 'COMPLETE' END,version=version+1 WHERE job_id=target;
 ELSE RAISE EXCEPTION 'HUAI_REASON:POND_MAP_LEASE_CONFLICT'; END IF;
 SELECT * INTO selected FROM farm.pond_map_jobs WHERE job_id=target;
 RETURN to_jsonb(selected);
END $$;
ALTER FUNCTION farm.pond_map_claim(boolean,uuid) OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION farm.pond_map_transition(uuid,uuid,text,jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.pond_map_claim(boolean,uuid),farm.pond_map_transition(uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.pond_map_claim(boolean,uuid),farm.pond_map_transition(uuid,uuid,text,jsonb) TO huahai_farm_runtime;
COMMIT;
