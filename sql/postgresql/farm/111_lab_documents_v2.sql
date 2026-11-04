-- 多样本机构资料候选。不得直接应用；旧版本 payload 不回填，旧命令模型不变。
BEGIN;
SET LOCAL lock_timeout='10s';

ALTER TABLE farm.lab_documents ADD COLUMN model_version smallint NOT NULL DEFAULT 1;
ALTER TABLE farm.lab_documents ADD CONSTRAINT lab_document_model_version CHECK(model_version IN(1,2));
DO $$ DECLARE target_name text; matched integer; BEGIN
 SELECT count(*),min(conname) INTO matched,target_name FROM pg_constraint
 WHERE conrelid='farm.lab_documents'::regclass AND contype='c'
 AND regexp_replace(pg_get_expr(conbin,conrelid),'[[:space:]]','','g')=
 '((unit_idISNULL)<>(batch_idISNULL))';
 IF matched<>1 THEN RAISE EXCEPTION 'HUAI_REASON:LAB_LEGACY_SUBJECT_CONSTRAINT_REQUIRED'; END IF;
 EXECUTE format('ALTER TABLE farm.lab_documents DROP CONSTRAINT %I',target_name);
END $$;
ALTER TABLE farm.lab_documents ADD CONSTRAINT lab_document_subject_shape CHECK(
 (model_version=1 AND (unit_id IS NULL)<>(batch_id IS NULL)) OR
 (model_version=2 AND unit_id IS NULL AND batch_id IS NULL)
);

-- 当前样本身份/范围投影；移除仍留墓碑，不能用重建相同ID绕过旧范围。
CREATE TABLE farm.lab_document_samples (
 organization_id uuid NOT NULL,document_id uuid NOT NULL,sample_id uuid NOT NULL,
 sample_version integer NOT NULL CHECK(sample_version>0),unit_id uuid,batch_id uuid,
 unit_ids uuid[] NOT NULL CHECK(cardinality(unit_ids)>0),active boolean NOT NULL DEFAULT true,
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),last_change_version integer NOT NULL,
 PRIMARY KEY(organization_id,document_id,sample_id),
 FOREIGN KEY(organization_id,document_id) REFERENCES farm.lab_documents(organization_id,document_id),
 FOREIGN KEY(organization_id,document_id,last_change_version)
 REFERENCES farm.lab_document_versions(organization_id,document_id,version),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id),
 CHECK((unit_id IS NULL)<>(batch_id IS NULL)),
 CHECK(payload->>'sample_id' IS NOT NULL AND payload->>'sample_id'=sample_id::text)
);
CREATE INDEX lab_sample_current_batch ON farm.lab_document_samples(organization_id,batch_id) WHERE active;
CREATE INDEX lab_sample_current_units ON farm.lab_document_samples USING gin(unit_ids) WHERE active;

CREATE TABLE farm.lab_extraction_jobs (
 organization_id uuid NOT NULL,job_id uuid NOT NULL DEFAULT gen_random_uuid(),document_id uuid NOT NULL,
 source_version integer NOT NULL, target_version integer NOT NULL CHECK(target_version>=source_version),
 source_generation uuid NOT NULL,source_asset_id uuid NOT NULL,
 source_sha256 text NOT NULL CHECK(source_sha256~'^[a-f0-9]{64}$'),
 byte_size bigint NOT NULL CHECK(byte_size>0 AND byte_size<=20000000),
 content_type text NOT NULL CHECK(content_type IN('application/pdf','image/png','image/jpeg')),
 extractor_profile text NOT NULL CHECK(length(extractor_profile) BETWEEN 1 AND 128),
 status text NOT NULL DEFAULT 'PENDING' CHECK(status IN('PENDING','RUNNING','SUCCEEDED','FAILED','STALE')),
 phase text NOT NULL DEFAULT 'LOCAL_PARSE'
 CHECK(phase IN('LOCAL_PARSE','EVIDENCE_READY','APPLY_READY','DONE')),
 source_evidence jsonb CHECK(source_evidence IS NULL OR jsonb_typeof(source_evidence)='object'),
 extraction_result jsonb CHECK(extraction_result IS NULL OR jsonb_typeof(extraction_result)='object'),
 lease_token uuid,lease_owner uuid REFERENCES farm.business_users,lease_until timestamptz,
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
 provider_profile text CHECK(length(provider_profile) BETWEEN 1 AND 128),
 model_input_sha256 text CHECK(model_input_sha256~'^[a-f0-9]{64}$'),model_attempted_at timestamptz,
 model_result jsonb CHECK(model_result IS NULL OR jsonb_typeof(model_result)='object'),
 model_reference_job_id uuid,applied_document_version integer,
 error_code text,error text NOT NULL DEFAULT '',created_by uuid NOT NULL REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,job_id),UNIQUE(job_id),
 UNIQUE(organization_id,document_id,source_generation,extractor_profile),
 FOREIGN KEY(organization_id,document_id,source_version)
 REFERENCES farm.lab_document_versions(organization_id,document_id,version),
 FOREIGN KEY(organization_id,source_asset_id) REFERENCES farm.media_assets(organization_id,asset_id),
 FOREIGN KEY(organization_id,model_reference_job_id) REFERENCES farm.lab_extraction_jobs(organization_id,job_id),
 FOREIGN KEY(organization_id,document_id,applied_document_version)
 REFERENCES farm.lab_document_versions(organization_id,document_id,version),
 CHECK(status<>'RUNNING' OR (lease_token IS NOT NULL AND lease_owner IS NOT NULL AND lease_until IS NOT NULL)),
 CHECK(status<>'SUCCEEDED' OR applied_document_version IS NOT NULL),
 CHECK(model_attempted_at IS NULL OR (model_input_sha256 IS NOT NULL AND provider_profile IS NOT NULL)),
 CHECK(model_reference_job_id IS NULL OR model_attempted_at IS NULL)
);
CREATE INDEX lab_extraction_claim ON farm.lab_extraction_jobs(organization_id,status,lease_until,created_at);
CREATE UNIQUE INDEX lab_extraction_one_model_attempt
 ON farm.lab_extraction_jobs(organization_id,document_id,source_sha256,provider_profile,model_input_sha256)
 WHERE model_attempted_at IS NOT NULL;

CREATE FUNCTION farm.guard_lab_sample_identity() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,farm AS $$ BEGIN
 IF ROW(NEW.organization_id,NEW.document_id,NEW.sample_id) IS DISTINCT FROM
 ROW(OLD.organization_id,OLD.document_id,OLD.sample_id) THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_SAMPLE_IDENTITY_IMMUTABLE';
 END IF;
 IF NEW.sample_version<OLD.sample_version OR NEW.last_change_version<OLD.last_change_version THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_SAMPLE_VERSION_CONFLICT';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER lab_sample_identity BEFORE UPDATE ON farm.lab_document_samples
 FOR EACH ROW EXECUTE FUNCTION farm.guard_lab_sample_identity();

CREATE FUNCTION farm.guard_lab_extraction_source() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,farm AS $$ DECLARE prior farm.lab_extraction_jobs%ROWTYPE; BEGIN
 IF TG_OP='UPDATE' THEN
  IF ROW(NEW.organization_id,NEW.job_id,NEW.document_id,NEW.source_version,NEW.source_generation,
    NEW.source_asset_id,NEW.source_sha256,NEW.byte_size,NEW.content_type,NEW.extractor_profile) IS DISTINCT FROM
   ROW(OLD.organization_id,OLD.job_id,OLD.document_id,OLD.source_version,OLD.source_generation,
    OLD.source_asset_id,OLD.source_sha256,OLD.byte_size,OLD.content_type,OLD.extractor_profile) THEN
   RAISE EXCEPTION 'HUAI_REASON:LAB_EXTRACTION_SOURCE_IMMUTABLE';
  END IF;
  IF (OLD.model_attempted_at IS NOT NULL AND NEW.model_attempted_at IS DISTINCT FROM OLD.model_attempted_at)
   OR (OLD.model_input_sha256 IS NOT NULL AND NEW.model_input_sha256 IS DISTINCT FROM OLD.model_input_sha256)
   OR (OLD.provider_profile IS NOT NULL AND NEW.provider_profile IS DISTINCT FROM OLD.provider_profile)
   OR (OLD.model_result IS NOT NULL AND NEW.model_result IS DISTINCT FROM OLD.model_result)
   OR (OLD.extraction_result IS NOT NULL AND NEW.extraction_result IS DISTINCT FROM OLD.extraction_result)
   OR (OLD.source_evidence IS NOT NULL AND NEW.source_evidence IS DISTINCT FROM OLD.source_evidence)
   OR (OLD.model_reference_job_id IS NOT NULL AND NEW.model_reference_job_id IS DISTINCT FROM OLD.model_reference_job_id)
   OR NEW.target_version<OLD.target_version OR NEW.attempts<OLD.attempts THEN
   RAISE EXCEPTION 'HUAI_REASON:LAB_EXTRACTION_RESULT_IMMUTABLE';
  END IF;
 END IF;
 IF NEW.model_reference_job_id IS NOT NULL THEN
  SELECT * INTO prior FROM farm.lab_extraction_jobs WHERE organization_id=NEW.organization_id
  AND job_id=NEW.model_reference_job_id;
  IF NOT FOUND OR prior.job_id=NEW.job_id OR prior.model_attempted_at IS NULL
   OR ROW(prior.document_id,prior.source_sha256,prior.provider_profile,prior.model_input_sha256) IS DISTINCT FROM
    ROW(NEW.document_id,NEW.source_sha256,NEW.provider_profile,NEW.model_input_sha256)
   OR (NEW.model_result IS NOT NULL AND NEW.model_result IS DISTINCT FROM prior.model_result) THEN
   RAISE EXCEPTION 'HUAI_REASON:LAB_EXTRACTION_MODEL_REFERENCE_INVALID';
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER lab_extraction_source BEFORE INSERT OR UPDATE ON farm.lab_extraction_jobs
 FOR EACH ROW EXECUTE FUNCTION farm.guard_lab_extraction_source();

DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['lab_document_samples','lab_extraction_jobs'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_farm_runtime',t);
  EXECUTE format('GRANT SELECT,INSERT,UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
END $$;
REVOKE ALL ON FUNCTION farm.guard_lab_sample_identity(),farm.guard_lab_extraction_source() FROM PUBLIC;
COMMIT;
