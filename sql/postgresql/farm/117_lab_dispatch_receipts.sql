-- 独立出口独占尝试与响应记录；不启用账号、外发或公司开关，不回填旧记录。
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_lab_egress_writer') THEN
  CREATE ROLE huahai_lab_egress_writer NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_lab_egress_writer' AND
   (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit))
  OR pg_has_role('huahai_farm_runtime','huahai_lab_egress_writer','MEMBER')
  OR pg_has_role('huahai_farm_api','huahai_lab_egress_writer','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_EGRESS_WRITER_UNSAFE';
 END IF;
END $$;
GRANT USAGE ON SCHEMA farm TO huahai_lab_egress_writer;

CREATE TABLE farm.lab_dispatch_attempts (
 organization_id uuid NOT NULL,
 source_sha256 text NOT NULL CHECK(source_sha256~'^[a-f0-9]{64}$'),
 attempt_id uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE,
 job_id uuid NOT NULL,accepted_version integer NOT NULL,
 evidence_sha256 text NOT NULL CHECK(evidence_sha256~'^[a-f0-9]{64}$'),
 request_profile text NOT NULL CHECK(request_profile~'^[a-f0-9]{64}$'),
 cache_profile text NOT NULL CHECK(cache_profile~'^[a-f0-9]{64}$'),
 input_sha256 text NOT NULL CHECK(input_sha256~'^[a-f0-9]{64}$'),
 body_sha256 text NOT NULL CHECK(body_sha256~'^[a-f0-9]{64}$'),
 model text NOT NULL CHECK(model~'^[A-Za-z0-9_.:-]{1,128}$'),
 started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(organization_id,source_sha256),
 FOREIGN KEY(organization_id,job_id,accepted_version)
  REFERENCES farm.lab_dispatch_authorizations(organization_id,job_id,accepted_version)
);

CREATE TABLE farm.lab_dispatch_receipts (
 attempt_id uuid PRIMARY KEY REFERENCES farm.lab_dispatch_attempts(attempt_id),
 organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
 outcome text NOT NULL CHECK(outcome IN('SUCCEEDED','UNUSABLE','UNKNOWN')),
 response bytea CHECK(response IS NULL OR octet_length(response) BETWEEN 1 AND 1048576),
 response_sha256 text GENERATED ALWAYS AS (encode(sha256(response),'hex')) STORED,
 model_result jsonb CHECK(model_result IS NULL OR
  (jsonb_typeof(model_result)='object' AND octet_length(model_result::text)<=1048576)),
 completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK((outcome='SUCCEEDED')=(model_result IS NOT NULL)),
 CHECK(outcome<>'SUCCEEDED' OR response IS NOT NULL)
);

DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['lab_dispatch_attempts','lab_dispatch_receipts'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_farm_runtime,huahai_lab_api_authority,huahai_lab_egress_reader,huahai_lab_egress_writer',t);
  EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
 END LOOP;
END $$;

-- 共享当前来源判定；不向任何运行角色开放通用视图访问。
CREATE VIEW farm.lab_dispatch_current_sources AS
 SELECT g.organization_id,g.job_id,g.document_id,g.accepted_version,g.source_generation,
  g.source_asset_id,g.source_sha256,g.byte_size,g.content_type,g.evidence_sha256,g.accepted_by,g.accepted_at,
  (SELECT CASE WHEN prior.model_result IS NULL THEN 'UNKNOWN_STOP' ELSE 'VERIFICATION_WAIT' END
   FROM farm.lab_extraction_jobs prior WHERE prior.organization_id=g.organization_id
    AND prior.source_sha256=g.source_sha256 AND prior.model_attempted_at IS NOT NULL
   ORDER BY (prior.model_result IS NOT NULL),prior.created_at LIMIT 1) AS guard_state
 FROM farm.lab_dispatch_authorizations g
 JOIN iot.organizations o ON o.organization_id=g.organization_id AND o.status='ACTIVE'
 JOIN farm.lab_external_settings settings ON settings.organization_id=g.organization_id AND settings.enabled
 JOIN farm.lab_extraction_jobs j ON j.organization_id=g.organization_id AND j.job_id=g.job_id
 JOIN farm.lab_documents d ON d.organization_id=g.organization_id AND d.document_id=g.document_id
 JOIN farm.lab_document_versions v ON v.organization_id=g.organization_id AND v.document_id=g.document_id
  AND v.version=g.accepted_version
 JOIN farm.media_assets a ON a.organization_id=g.organization_id AND a.asset_id=g.source_asset_id
 WHERE d.status='ACTIVE' AND d.current_version=g.accepted_version AND j.status='PENDING'
  AND j.target_version=g.accepted_version AND j.document_id=g.document_id
  AND j.source_generation=g.source_generation AND j.source_asset_id=g.source_asset_id
  AND j.source_sha256=g.source_sha256 AND j.byte_size=g.byte_size AND j.content_type=g.content_type
  AND j.source_evidence->>'evidence_sha256'=g.evidence_sha256
  AND j.source_evidence->>'state'='VISUAL_REQUIRED'
  AND v.payload->'source'->>'generation'=g.source_generation::text
  AND v.payload->'source'->>'asset_id'=g.source_asset_id::text
  AND v.payload->'source'->>'sha256'=g.source_sha256
  AND v.payload->'source'->>'evidence_sha256'=g.evidence_sha256
  AND a.upload_state='VERIFIED' AND a.upload_purpose='LAB_REPORT'
  AND a.sha256=g.source_sha256 AND a.byte_size=g.byte_size AND a.content_type=g.content_type;
REVOKE ALL ON farm.lab_dispatch_current_sources FROM PUBLIC,huahai_farm_runtime,
 huahai_lab_api_authority,huahai_lab_egress_reader,huahai_lab_egress_writer;

CREATE OR REPLACE FUNCTION farm.lab_dispatch_pending()
RETURNS TABLE(organization_id uuid,job_id uuid,document_id uuid,accepted_version integer,
 source_generation uuid,source_asset_id uuid,source_sha256 text,byte_size bigint,content_type text,
 evidence_sha256 text,accepted_by uuid,guard_state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT s.organization_id,s.job_id,s.document_id,s.accepted_version,s.source_generation,
  s.source_asset_id,s.source_sha256,s.byte_size,s.content_type,s.evidence_sha256,s.accepted_by,s.guard_state
 FROM farm.lab_dispatch_current_sources s
 WHERE s.guard_state IS NULL AND NOT EXISTS(SELECT 1 FROM farm.lab_dispatch_attempts a
  WHERE a.organization_id=s.organization_id AND a.source_sha256=s.source_sha256)
 ORDER BY s.accepted_at,s.organization_id,s.job_id LIMIT 100
$$;

-- 开始函数与后台设置使用同一个公司锁；尝试必须提交成功后才能调用模型。
CREATE FUNCTION farm.lab_dispatch_begin(p_org uuid,p_job uuid,p_version integer,p_request text,
 p_cache text,p_input text,p_body text,p_model text,p_source text,p_evidence text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE s record; identity uuid;
BEGIN
 IF NOT pg_has_role(session_user,'huahai_lab_egress_writer','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_EGRESS_IDENTITY_REQUIRED';
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('lab-external:'||p_org::text,0));
 PERFORM 1 FROM farm.lab_extraction_jobs j JOIN farm.lab_documents d
  ON d.organization_id=j.organization_id AND d.document_id=j.document_id
  WHERE j.organization_id=p_org AND j.job_id=p_job FOR UPDATE OF d,j;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT * INTO s FROM farm.lab_dispatch_current_sources WHERE organization_id=p_org
  AND job_id=p_job AND accepted_version=p_version AND guard_state IS NULL;
 IF NOT FOUND OR s.source_sha256 IS DISTINCT FROM p_source OR s.evidence_sha256 IS DISTINCT FROM p_evidence THEN
  RETURN NULL;
 END IF;
 INSERT INTO farm.lab_dispatch_attempts(organization_id,source_sha256,job_id,accepted_version,
  evidence_sha256,request_profile,cache_profile,input_sha256,body_sha256,model)
 VALUES(p_org,s.source_sha256,p_job,p_version,s.evidence_sha256,p_request,p_cache,p_input,p_body,p_model)
 ON CONFLICT(organization_id,source_sha256) DO NOTHING RETURNING attempt_id INTO identity;
 RETURN identity;
END $$;

CREATE FUNCTION farm.lab_dispatch_finish(p_attempt uuid,p_outcome text,p_response bytea,p_result jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE a farm.lab_dispatch_attempts%ROWTYPE; existing farm.lab_dispatch_receipts%ROWTYPE;
BEGIN
 IF NOT pg_has_role(session_user,'huahai_lab_egress_writer','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_EGRESS_IDENTITY_REQUIRED';
 END IF;
 SELECT * INTO a FROM farm.lab_dispatch_attempts WHERE attempt_id=p_attempt FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:LAB_DISPATCH_ATTEMPT_NOT_FOUND'; END IF;
 SELECT * INTO existing FROM farm.lab_dispatch_receipts WHERE attempt_id=p_attempt;
 IF FOUND THEN
  IF ROW(existing.outcome,existing.response,existing.model_result) IS DISTINCT FROM
   ROW(p_outcome,p_response,p_result) THEN
   RAISE EXCEPTION 'HUAI_REASON:LAB_DISPATCH_RECEIPT_CONFLICT';
  END IF;
  RETURN false;
 END IF;
 IF p_outcome='SUCCEEDED' AND (
  p_result->'transcription'->>'schema' IS DISTINCT FROM 'LAB_VISUAL_TRANSCRIPTION_V1'
  OR p_result->'transcription'->>'request_profile' IS DISTINCT FROM a.request_profile
  OR p_result->'transcription'->>'input_sha256' IS DISTINCT FROM a.input_sha256
  OR p_result->'transcription'->'content' IS DISTINCT FROM
   (convert_from(p_response,'UTF8')::jsonb #>> '{choices,0,message,content}')::jsonb) THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_DISPATCH_RECEIPT_MISMATCH';
 END IF;
 INSERT INTO farm.lab_dispatch_receipts(attempt_id,organization_id,outcome,response,model_result)
 VALUES(p_attempt,a.organization_id,p_outcome,p_response,p_result);
 RETURN true;
END $$;

-- 只供服务内部处理；API仍须按原资料／基地范围鉴权，不向前端返回原始模型外壳。
CREATE FUNCTION farm.lab_dispatch_receipt(p_org uuid,p_job uuid)
RETURNS TABLE(attempt_id uuid,outcome text,request_profile text,cache_profile text,input_sha256 text,
 model text,evidence_sha256 text,model_result jsonb,response_sha256 text,started_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT a.attempt_id,coalesce(r.outcome,'UNKNOWN'),a.request_profile,a.cache_profile,a.input_sha256,
  a.model,a.evidence_sha256,r.model_result,r.response_sha256,a.started_at
 FROM farm.lab_extraction_jobs j JOIN farm.lab_dispatch_attempts a
  ON a.organization_id=j.organization_id AND a.source_sha256=j.source_sha256
 LEFT JOIN farm.lab_dispatch_receipts r ON r.attempt_id=a.attempt_id
 WHERE p_org=farm.company() AND j.organization_id=p_org AND j.job_id=p_job
$$;
REVOKE ALL ON FUNCTION farm.lab_dispatch_begin(uuid,uuid,integer,text,text,text,text,text,text,text),
 farm.lab_dispatch_finish(uuid,text,bytea,jsonb),farm.lab_dispatch_receipt(uuid,uuid) FROM PUBLIC,
 huahai_farm_runtime,huahai_lab_api_authority,huahai_lab_egress_reader,huahai_lab_egress_writer;
GRANT EXECUTE ON FUNCTION farm.lab_dispatch_begin(uuid,uuid,integer,text,text,text,text,text,text,text),
 farm.lab_dispatch_finish(uuid,text,bytea,jsonb) TO huahai_lab_egress_writer;
GRANT EXECUTE ON FUNCTION farm.lab_dispatch_receipt(uuid,uuid) TO huahai_farm_runtime;
