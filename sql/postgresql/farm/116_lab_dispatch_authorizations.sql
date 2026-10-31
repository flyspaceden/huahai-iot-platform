-- 由独立后台身份封存已受理资料；普通任务身份不能伪造或撤销。
-- 不赋予任何账号新角色，不启用图片发送，不回填历史任务。
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_lab_api_authority') THEN
  CREATE ROLE huahai_lab_api_authority NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_lab_api_authority' AND
   (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit))
  OR pg_has_role('huahai_farm_runtime','huahai_lab_api_authority','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_API_AUTHORITY_UNSAFE';
 END IF;
END $$;
-- 登录能力和凭据由部署单独配置；迁移不会创建可立即登录的新账号。
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_api') THEN
  CREATE ROLE huahai_farm_api NOLOGIN INHERIT NOBYPASSRLS;
 END IF;
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_api' AND
   (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication))
  OR pg_has_role('huahai_farm_runtime','huahai_farm_api','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_API_IDENTITY_UNSAFE';
 END IF;
END $$;
GRANT huahai_farm_runtime,huahai_lab_api_authority TO huahai_farm_api;
-- 公司开关同样只能由后台身份写入，worker不能直接改库重新放行。
REVOKE INSERT,UPDATE,DELETE,TRUNCATE ON farm.lab_external_settings FROM huahai_farm_runtime;
REVOKE INSERT ON farm.lab_external_setting_versions FROM huahai_farm_runtime;
GRANT SELECT,INSERT,UPDATE ON farm.lab_external_settings TO huahai_lab_api_authority;
GRANT SELECT,INSERT ON farm.lab_external_setting_versions TO huahai_lab_api_authority;

CREATE TABLE farm.lab_dispatch_authorizations (
 organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
 job_id uuid NOT NULL,
 document_id uuid NOT NULL,
 accepted_version integer NOT NULL CHECK(accepted_version>0),
 source_generation uuid NOT NULL,
 source_asset_id uuid NOT NULL,
 source_sha256 text NOT NULL CHECK(source_sha256~'^[a-f0-9]{64}$'),
 byte_size bigint NOT NULL CHECK(byte_size>0 AND byte_size<=20000000),
 content_type text NOT NULL CHECK(content_type IN('application/pdf','image/png','image/jpeg')),
 evidence_sha256 text NOT NULL CHECK(evidence_sha256~'^[a-f0-9]{64}$'),
 unit_ids uuid[] NOT NULL CHECK(cardinality(unit_ids)>0),
 accepted_by uuid NOT NULL REFERENCES farm.business_users(user_id),
 accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(organization_id,job_id,accepted_version),
 FOREIGN KEY(organization_id,job_id) REFERENCES farm.lab_extraction_jobs(organization_id,job_id),
 FOREIGN KEY(organization_id,document_id,accepted_version)
  REFERENCES farm.lab_document_versions(organization_id,document_id,version),
 FOREIGN KEY(organization_id,source_asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
ALTER TABLE farm.lab_dispatch_authorizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.lab_dispatch_authorizations FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.lab_dispatch_authorizations
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.lab_dispatch_authorizations FROM PUBLIC,huahai_farm_runtime,huahai_lab_api_authority;
GRANT USAGE ON SCHEMA farm TO huahai_lab_api_authority;
GRANT SELECT,INSERT ON farm.lab_dispatch_authorizations TO huahai_lab_api_authority;

CREATE FUNCTION farm.guard_lab_dispatch_authorization() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,farm AS $$
DECLARE j farm.lab_extraction_jobs%ROWTYPE; d farm.lab_documents%ROWTYPE; v jsonb; a farm.media_assets%ROWTYPE;
BEGIN
 IF NOT pg_has_role(session_user,'huahai_lab_api_authority','MEMBER')
  OR NEW.accepted_by IS DISTINCT FROM farm.actor()
  OR NOT EXISTS(SELECT 1 FROM farm.business_users u WHERE u.user_id=NEW.accepted_by AND u.status='ACTIVE') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_API_AUTHORITY_REQUIRED';
 END IF;
 SELECT * INTO j FROM farm.lab_extraction_jobs WHERE organization_id=NEW.organization_id AND job_id=NEW.job_id;
 SELECT * INTO d FROM farm.lab_documents WHERE organization_id=NEW.organization_id AND document_id=NEW.document_id;
 SELECT payload INTO v FROM farm.lab_document_versions WHERE organization_id=NEW.organization_id
  AND document_id=NEW.document_id AND version=NEW.accepted_version;
 SELECT * INTO a FROM farm.media_assets WHERE organization_id=NEW.organization_id AND asset_id=NEW.source_asset_id;
 IF j.job_id IS NULL OR d.document_id IS NULL OR v IS NULL OR a.asset_id IS NULL
  OR d.status<>'ACTIVE' OR d.current_version<>NEW.accepted_version
  OR j.document_id IS DISTINCT FROM NEW.document_id OR j.target_version<>NEW.accepted_version
  OR j.source_generation IS DISTINCT FROM NEW.source_generation
  OR j.source_asset_id IS DISTINCT FROM NEW.source_asset_id OR j.source_sha256 IS DISTINCT FROM NEW.source_sha256
  OR j.byte_size IS DISTINCT FROM NEW.byte_size OR j.content_type IS DISTINCT FROM NEW.content_type
  OR j.source_evidence->>'evidence_sha256' IS DISTINCT FROM NEW.evidence_sha256
  OR a.upload_state<>'VERIFIED' OR a.upload_purpose<>'LAB_REPORT'
  OR a.sha256 IS DISTINCT FROM NEW.source_sha256 OR a.byte_size IS DISTINCT FROM NEW.byte_size
  OR a.content_type IS DISTINCT FROM NEW.content_type OR d.unit_ids IS DISTINCT FROM NEW.unit_ids
  OR v->'source'->>'generation' IS DISTINCT FROM NEW.source_generation::text
  OR v->'source'->>'asset_id' IS DISTINCT FROM NEW.source_asset_id::text
  OR v->'source'->>'sha256' IS DISTINCT FROM NEW.source_sha256
  OR v->'source'->>'evidence_sha256' IS DISTINCT FROM NEW.evidence_sha256 THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_DISPATCH_SOURCE_MISMATCH';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER lab_dispatch_authorization_source BEFORE INSERT ON farm.lab_dispatch_authorizations
 FOR EACH ROW EXECUTE FUNCTION farm.guard_lab_dispatch_authorization();
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.lab_dispatch_authorizations
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
REVOKE ALL ON FUNCTION farm.guard_lab_dispatch_authorization() FROM PUBLIC;

DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_lab_egress_reader') THEN
  CREATE ROLE huahai_lab_egress_reader NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_lab_egress_reader' AND
   (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication OR rolinherit))
  OR pg_has_role('huahai_farm_runtime','huahai_lab_egress_reader','MEMBER')
  OR pg_has_role('huahai_farm_api','huahai_lab_egress_reader','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_EGRESS_READER_UNSAFE';
 END IF;
END $$;
GRANT USAGE ON SCHEMA farm TO huahai_lab_egress_reader;

-- 出口自主读取受理记录，不接受普通worker传入的公司、人员或文件路径。
-- 此函数只读，不领取、不标记发送、不返回文件内容或模型凭据。
CREATE FUNCTION farm.lab_dispatch_pending()
RETURNS TABLE(organization_id uuid,job_id uuid,document_id uuid,accepted_version integer,
 source_generation uuid,source_asset_id uuid,source_sha256 text,byte_size bigint,content_type text,
 evidence_sha256 text,accepted_by uuid,guard_state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT g.organization_id,g.job_id,g.document_id,g.accepted_version,g.source_generation,
  g.source_asset_id,g.source_sha256,g.byte_size,g.content_type,g.evidence_sha256,g.accepted_by,
  (SELECT CASE WHEN prior.model_result IS NULL THEN 'UNKNOWN_STOP' ELSE 'VERIFICATION_WAIT' END
   FROM farm.lab_extraction_jobs prior WHERE prior.organization_id=g.organization_id
    AND prior.source_sha256=g.source_sha256 AND prior.model_attempted_at IS NOT NULL
   ORDER BY (prior.model_result IS NOT NULL),prior.created_at LIMIT 1)
 FROM farm.lab_dispatch_authorizations g
 JOIN iot.organizations o ON o.organization_id=g.organization_id AND o.status='ACTIVE'
 JOIN farm.lab_external_settings settings ON settings.organization_id=g.organization_id AND settings.enabled
 JOIN farm.lab_extraction_jobs j ON j.organization_id=g.organization_id AND j.job_id=g.job_id
 JOIN farm.lab_documents d ON d.organization_id=g.organization_id AND d.document_id=g.document_id
 JOIN farm.lab_document_versions v ON v.organization_id=g.organization_id AND v.document_id=g.document_id
  AND v.version=g.accepted_version
 JOIN farm.media_assets a ON a.organization_id=g.organization_id AND a.asset_id=g.source_asset_id
 WHERE d.status='ACTIVE' AND d.current_version=g.accepted_version AND j.status='PENDING'
  AND j.document_id=g.document_id AND j.source_generation=g.source_generation
  AND j.source_asset_id=g.source_asset_id AND j.source_sha256=g.source_sha256
  AND j.byte_size=g.byte_size AND j.content_type=g.content_type
  AND j.source_evidence->>'evidence_sha256'=g.evidence_sha256
  AND j.source_evidence->>'state'='VISUAL_REQUIRED'
  AND v.payload->'source'->>'generation'=g.source_generation::text
  AND v.payload->'source'->>'asset_id'=g.source_asset_id::text
  AND v.payload->'source'->>'sha256'=g.source_sha256
  AND a.upload_state='VERIFIED' AND a.upload_purpose='LAB_REPORT'
  AND a.sha256=g.source_sha256 AND a.byte_size=g.byte_size AND a.content_type=g.content_type
 ORDER BY g.accepted_at,g.organization_id,g.job_id LIMIT 100
$$;
REVOKE ALL ON FUNCTION farm.lab_dispatch_pending() FROM PUBLIC,huahai_farm_runtime,huahai_lab_api_authority;
GRANT EXECUTE ON FUNCTION farm.lab_dispatch_pending() TO huahai_lab_egress_reader;
