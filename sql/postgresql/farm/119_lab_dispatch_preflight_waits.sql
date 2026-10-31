-- 准备失败是调度状态，不是模型发送尝试；退避并轮转，避免最早100份坏文件堵塞所有公司。
CREATE TABLE farm.lab_dispatch_preflight_waits (
 organization_id uuid NOT NULL,job_id uuid NOT NULL,accepted_version integer NOT NULL,
 failures integer NOT NULL CHECK(failures>0),
 retry_at timestamptz NOT NULL,last_prepared_at timestamptz NOT NULL,
 safe_message text NOT NULL CHECK(length(safe_message) BETWEEN 1 AND 1000),
 PRIMARY KEY(organization_id,job_id,accepted_version),
 FOREIGN KEY(organization_id,job_id,accepted_version)
  REFERENCES farm.lab_dispatch_authorizations(organization_id,job_id,accepted_version)
);
ALTER TABLE farm.lab_dispatch_preflight_waits ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.lab_dispatch_preflight_waits FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.lab_dispatch_preflight_waits
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.lab_dispatch_preflight_waits FROM PUBLIC,huahai_farm_runtime,huahai_lab_api_authority,
 huahai_lab_egress_reader,huahai_lab_egress_writer;

CREATE FUNCTION farm.lab_dispatch_preflight_wait(p_org uuid,p_job uuid,p_version integer,p_message text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF NOT pg_has_role(session_user,'huahai_lab_egress_writer','MEMBER') THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_EGRESS_IDENTITY_REQUIRED';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.lab_dispatch_current_sources s WHERE s.organization_id=p_org
  AND s.job_id=p_job AND s.accepted_version=p_version AND s.guard_state IS NULL
  AND NOT EXISTS(SELECT 1 FROM farm.lab_dispatch_attempts a
   WHERE a.organization_id=p_org AND a.source_sha256=s.source_sha256)) THEN RETURN false; END IF;
 INSERT INTO farm.lab_dispatch_preflight_waits AS w
  (organization_id,job_id,accepted_version,failures,retry_at,last_prepared_at,safe_message)
 VALUES(p_org,p_job,p_version,1,clock_timestamp()+interval '30 seconds',clock_timestamp(),p_message)
 ON CONFLICT(organization_id,job_id,accepted_version) DO UPDATE
  SET failures=least(w.failures,2147483646)+1,retry_at=clock_timestamp()+interval '30 seconds',
   last_prepared_at=clock_timestamp(),safe_message=excluded.safe_message;
 RETURN true;
END $$;

CREATE OR REPLACE FUNCTION farm.lab_dispatch_pending()
RETURNS TABLE(organization_id uuid,job_id uuid,document_id uuid,accepted_version integer,
 source_generation uuid,source_asset_id uuid,source_sha256 text,byte_size bigint,content_type text,
 evidence_sha256 text,accepted_by uuid,guard_state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT s.organization_id,s.job_id,s.document_id,s.accepted_version,s.source_generation,
  s.source_asset_id,s.source_sha256,s.byte_size,s.content_type,s.evidence_sha256,s.accepted_by,s.guard_state
 FROM farm.lab_dispatch_current_sources s LEFT JOIN farm.lab_dispatch_preflight_waits w
  ON w.organization_id=s.organization_id AND w.job_id=s.job_id AND w.accepted_version=s.accepted_version
 WHERE s.guard_state IS NULL AND (w.retry_at IS NULL OR w.retry_at<=clock_timestamp())
  AND NOT EXISTS(SELECT 1 FROM farm.lab_dispatch_attempts a
   WHERE a.organization_id=s.organization_id AND a.source_sha256=s.source_sha256)
 ORDER BY coalesce(w.last_prepared_at,s.accepted_at),s.organization_id,s.job_id LIMIT 100
$$;

CREATE FUNCTION farm.lab_dispatch_preflight_state(p_org uuid,p_job uuid)
RETURNS TABLE(safe_message text,retry_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT w.safe_message,w.retry_at FROM farm.lab_dispatch_preflight_waits w
 JOIN farm.lab_extraction_jobs j USING(organization_id,job_id)
 JOIN farm.lab_documents d ON d.organization_id=j.organization_id AND d.document_id=j.document_id
 WHERE p_org=farm.company() AND w.organization_id=p_org AND w.job_id=p_job
  AND d.status='ACTIVE' AND d.current_version=w.accepted_version AND j.target_version=w.accepted_version
  AND j.status='PENDING' AND NOT EXISTS(SELECT 1 FROM farm.lab_dispatch_attempts a
   WHERE a.organization_id=j.organization_id AND a.source_sha256=j.source_sha256)
  AND NOT EXISTS(SELECT 1 FROM farm.lab_extraction_jobs prior WHERE prior.organization_id=j.organization_id
   AND prior.source_sha256=j.source_sha256 AND prior.model_attempted_at IS NOT NULL)
$$;
REVOKE ALL ON FUNCTION farm.lab_dispatch_preflight_wait(uuid,uuid,integer,text),
 farm.lab_dispatch_preflight_state(uuid,uuid) FROM PUBLIC,huahai_farm_runtime,huahai_lab_api_authority,
 huahai_lab_egress_reader,huahai_lab_egress_writer;
GRANT EXECUTE ON FUNCTION farm.lab_dispatch_preflight_wait(uuid,uuid,integer,text) TO huahai_lab_egress_writer;
GRANT EXECUTE ON FUNCTION farm.lab_dispatch_preflight_state(uuid,uuid) TO huahai_farm_runtime;
