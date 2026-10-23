-- 仅增加公司预警资料与待核对候选；不解析原件、不生效规则、不回填历史。
BEGIN;
SET LOCAL lock_timeout='10s';

ALTER TABLE farm.media_assets DROP CONSTRAINT media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
 CHECK(upload_purpose IS NULL OR upload_purpose IN('POND_MAP','ALERT_RULE_IMPORT'));

CREATE TABLE farm.alert_rule_imports (
 organization_id uuid NOT NULL REFERENCES iot.organizations,
 import_id uuid NOT NULL,asset_id uuid NOT NULL,asset_sha256 text NOT NULL CHECK(asset_sha256 ~ '^[0-9a-f]{64}$'),
 byte_size bigint NOT NULL CHECK(byte_size BETWEEN 1 AND 20000000),title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 state text NOT NULL CHECK(state IN('QUEUED','RUNNING','READY','TEXT_REQUIRED','FAILED','CANCELLED')),
 version bigint NOT NULL DEFAULT 1 CHECK(version>0),extractor_version text,
 page_count integer CHECK(page_count BETWEEN 0 AND 50),char_count integer CHECK(char_count BETWEEN 0 AND 500000),
 error_code text,created_by uuid NOT NULL REFERENCES farm.business_users,
 updated_by uuid NOT NULL REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),finished_at timestamptz,
 lease_token uuid,lease_until timestamptz,attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
 PRIMARY KEY(organization_id,import_id),
 FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id),
 CHECK((state='RUNNING')=(lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX alert_rule_import_queue ON farm.alert_rule_imports(state,lease_until,created_at,import_id);

CREATE TABLE farm.alert_rule_import_segments (
 organization_id uuid NOT NULL,import_id uuid NOT NULL,segment_id uuid NOT NULL,
 page_no integer NOT NULL CHECK(page_no BETWEEN 1 AND 50),position integer NOT NULL CHECK(position>=0),
 start_offset integer NOT NULL CHECK(start_offset>=0),end_offset integer NOT NULL CHECK(end_offset>start_offset),
 quote text NOT NULL CHECK(length(quote) BETWEEN 1 AND 5000),
 PRIMARY KEY(organization_id,import_id,segment_id),UNIQUE(organization_id,segment_id),
 UNIQUE(organization_id,import_id,page_no,position),
 FOREIGN KEY(organization_id,import_id) REFERENCES farm.alert_rule_imports(organization_id,import_id),
 CHECK(end_offset-start_offset=length(quote))
);

CREATE TABLE farm.alert_rule_import_candidates (
 organization_id uuid NOT NULL,import_id uuid NOT NULL,candidate_id uuid NOT NULL,
 version bigint NOT NULL DEFAULT 1 CHECK(version>0),
 state text NOT NULL CHECK(state IN('NEEDS_REVIEW','SKIPPED','DRAFT_CREATED')),
 definition jsonb NOT NULL CHECK(jsonb_typeof(definition)='object'),
 unresolved jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(unresolved)='array'),
 source_refs jsonb NOT NULL CHECK(jsonb_typeof(source_refs)='array' AND jsonb_array_length(source_refs)>0),
 rule_id uuid,rule_version bigint,updated_by uuid NOT NULL REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,candidate_id),
 FOREIGN KEY(organization_id,import_id) REFERENCES farm.alert_rule_imports(organization_id,import_id),
 FOREIGN KEY(organization_id,rule_id,rule_version) REFERENCES farm.company_alert_rule_versions(organization_id,rule_id,version),
 CHECK((state='DRAFT_CREATED')=(rule_id IS NOT NULL AND rule_version IS NOT NULL))
);
CREATE INDEX alert_rule_import_candidate_list ON farm.alert_rule_import_candidates(organization_id,import_id,created_at,candidate_id);

CREATE TABLE farm.alert_rule_import_candidate_versions (
 organization_id uuid NOT NULL,candidate_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
 state text NOT NULL CHECK(state IN('NEEDS_REVIEW','SKIPPED','DRAFT_CREATED')),
 definition jsonb NOT NULL CHECK(jsonb_typeof(definition)='object'),
 unresolved jsonb NOT NULL CHECK(jsonb_typeof(unresolved)='array'),
 source_refs jsonb NOT NULL CHECK(jsonb_typeof(source_refs)='array'),
 rule_id uuid,rule_version bigint,changed_by uuid NOT NULL REFERENCES farm.business_users,
 changed_at timestamptz NOT NULL DEFAULT now(),reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 review_requirement text NOT NULL DEFAULT 'NONE' CHECK(review_requirement='NONE'),
 PRIMARY KEY(organization_id,candidate_id,version),
 FOREIGN KEY(organization_id,candidate_id) REFERENCES farm.alert_rule_import_candidates(organization_id,candidate_id),
 FOREIGN KEY(organization_id,rule_id,rule_version) REFERENCES farm.company_alert_rule_versions(organization_id,rule_id,version)
);

CREATE TABLE farm.alert_rule_source_references (
 organization_id uuid NOT NULL,rule_id uuid NOT NULL,rule_version bigint NOT NULL,
 candidate_id uuid NOT NULL,candidate_version bigint NOT NULL,
 source_refs jsonb NOT NULL CHECK(jsonb_typeof(source_refs)='array'),
 rule_definition_hash text NOT NULL CHECK(rule_definition_hash ~ '^[0-9a-f]{64}$'),
 derived_from_rule_version bigint NOT NULL CHECK(derived_from_rule_version>0),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,rule_id,rule_version,candidate_id,candidate_version),
 FOREIGN KEY(organization_id,rule_id,rule_version) REFERENCES farm.company_alert_rule_versions(organization_id,rule_id,version),
 FOREIGN KEY(organization_id,candidate_id,candidate_version) REFERENCES farm.alert_rule_import_candidate_versions(organization_id,candidate_id,version)
);

DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['alert_rule_imports','alert_rule_import_segments','alert_rule_import_candidates',
 'alert_rule_import_candidate_versions','alert_rule_source_references'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['alert_rule_imports','alert_rule_import_candidates'] LOOP
  EXECUTE format('GRANT UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['alert_rule_import_segments','alert_rule_import_candidate_versions','alert_rule_source_references'] LOOP
  EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
 END LOOP;
END $$;

-- 原件身份与解析输入固定；重试与取消只更新任务状态，不可替换原件。
CREATE FUNCTION farm.alert_rule_import_source_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NOT EXISTS(SELECT 1 FROM farm.media_assets a WHERE a.organization_id=NEW.organization_id
   AND a.asset_id=NEW.asset_id AND a.upload_purpose='ALERT_RULE_IMPORT' AND a.upload_state='VERIFIED'
   AND a.sha256=NEW.asset_sha256 AND a.byte_size=NEW.byte_size AND a.content_type='application/pdf') THEN
   RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_INVALID';
  END IF;
 ELSIF ROW(NEW.organization_id,NEW.import_id,NEW.asset_id,NEW.asset_sha256,NEW.byte_size,NEW.title,NEW.created_by,NEW.created_at)
  IS DISTINCT FROM ROW(OLD.organization_id,OLD.import_id,OLD.asset_id,OLD.asset_sha256,OLD.byte_size,OLD.title,OLD.created_by,OLD.created_at) THEN
  RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_IMMUTABLE';
 ELSIF OLD.state IN('READY','TEXT_REQUIRED') AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_IMMUTABLE';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_import_source BEFORE INSERT OR UPDATE ON farm.alert_rule_imports
 FOR EACH ROW EXECUTE FUNCTION farm.alert_rule_import_source_guard();
CREATE FUNCTION farm.alert_rule_candidate_source_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected_refs jsonb;
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.version<>1 OR NEW.state<>'NEEDS_REVIEW' OR jsonb_typeof(NEW.source_refs)<>'array'
   OR jsonb_array_length(NEW.source_refs) NOT BETWEEN 1 AND 16 THEN
   RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_INVALID';
  END IF;
  SELECT jsonb_agg(jsonb_build_object('segment_id',s.segment_id,'page_no',s.page_no,
   'start_offset',s.start_offset,'end_offset',s.end_offset,'quote',s.quote,
   'asset_id',p.asset_id,'asset_sha256',p.asset_sha256,'extractor_version',p.extractor_version)
   ORDER BY s.page_no,s.position) INTO expected_refs
  FROM farm.alert_rule_import_segments s JOIN farm.alert_rule_imports p USING(organization_id,import_id)
  WHERE s.organization_id=NEW.organization_id AND s.import_id=NEW.import_id AND p.state='READY'
   AND s.segment_id::text IN(SELECT ref->>'segment_id' FROM jsonb_array_elements(NEW.source_refs) ref);
  IF expected_refs IS DISTINCT FROM NEW.source_refs THEN
   RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_INVALID';
  END IF;
 ELSIF ROW(NEW.organization_id,NEW.import_id,NEW.candidate_id,NEW.source_refs,NEW.created_at)
  IS DISTINCT FROM ROW(OLD.organization_id,OLD.import_id,OLD.candidate_id,OLD.source_refs,OLD.created_at)
  OR NEW.version<>OLD.version+1 OR OLD.state='DRAFT_CREATED' THEN
  RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_IMMUTABLE';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_candidate_source BEFORE INSERT OR UPDATE ON farm.alert_rule_import_candidates
 FOR EACH ROW EXECUTE FUNCTION farm.alert_rule_candidate_source_guard();

CREATE FUNCTION farm.alert_rule_import_reference_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_candidate farm.alert_rule_import_candidates%ROWTYPE;
DECLARE candidate_version farm.alert_rule_import_candidate_versions%ROWTYPE;original_hash text;
BEGIN
 IF TG_TABLE_NAME='alert_rule_import_candidate_versions' THEN
  SELECT * INTO current_candidate FROM farm.alert_rule_import_candidates
   WHERE organization_id=NEW.organization_id AND candidate_id=NEW.candidate_id AND version=NEW.version;
  IF current_candidate.candidate_id IS NULL OR ROW(NEW.state,NEW.definition,NEW.unresolved,NEW.source_refs,NEW.rule_id,NEW.rule_version)
   IS DISTINCT FROM ROW(current_candidate.state,current_candidate.definition,current_candidate.unresolved,
    current_candidate.source_refs,current_candidate.rule_id,current_candidate.rule_version) THEN
   RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_INVALID';
  END IF;
 ELSE
  SELECT * INTO candidate_version FROM farm.alert_rule_import_candidate_versions
   WHERE organization_id=NEW.organization_id AND candidate_id=NEW.candidate_id AND version=NEW.candidate_version;
  IF candidate_version.candidate_id IS NULL OR candidate_version.state<>'DRAFT_CREATED'
   OR candidate_version.rule_id IS DISTINCT FROM NEW.rule_id
   OR candidate_version.rule_version IS DISTINCT FROM NEW.derived_from_rule_version
   OR candidate_version.source_refs IS DISTINCT FROM NEW.source_refs THEN
   RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_INVALID';
  END IF;
  IF NEW.rule_version<>NEW.derived_from_rule_version THEN
   SELECT rule_definition_hash INTO original_hash FROM farm.alert_rule_source_references
    WHERE organization_id=NEW.organization_id AND rule_id=NEW.rule_id
     AND rule_version=NEW.derived_from_rule_version AND candidate_id=NEW.candidate_id
     AND candidate_version=NEW.candidate_version;
   IF original_hash IS DISTINCT FROM NEW.rule_definition_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:ALERT_RULE_IMPORT_SOURCE_INVALID';
   END IF;
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER candidate_version_matches_current BEFORE INSERT ON farm.alert_rule_import_candidate_versions
 FOR EACH ROW EXECUTE FUNCTION farm.alert_rule_import_reference_guard();
CREATE TRIGGER source_reference_matches_candidate BEFORE INSERT ON farm.alert_rule_source_references
 FOR EACH ROW EXECUTE FUNCTION farm.alert_rule_import_reference_guard();
COMMIT;
