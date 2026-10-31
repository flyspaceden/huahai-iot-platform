-- 在途请求与已中断的未知结果分开，避免普通任务在响应回来前误判失败。
CREATE OR REPLACE FUNCTION farm.lab_dispatch_begin(p_org uuid,p_job uuid,p_version integer,p_request text,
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
 IF NOT FOUND OR s.source_sha256 IS DISTINCT FROM p_source OR s.evidence_sha256 IS DISTINCT FROM p_evidence
  OR EXISTS(SELECT 1 FROM farm.lab_dispatch_attempts a
   WHERE a.organization_id=p_org AND a.source_sha256=s.source_sha256) THEN RETURN NULL; END IF;
 identity := gen_random_uuid();
 -- 会话锁在尝试提交前取得，连接中断即释放；不能用另一笔请求的公司锁推断本笔在途。
 PERFORM pg_advisory_lock(hashtextextended('lab-attempt:'||identity::text,0));
 INSERT INTO farm.lab_dispatch_attempts(organization_id,source_sha256,attempt_id,job_id,accepted_version,
  evidence_sha256,request_profile,cache_profile,input_sha256,body_sha256,model)
 VALUES(p_org,s.source_sha256,identity,p_job,p_version,s.evidence_sha256,
  p_request,p_cache,p_input,p_body,p_model);
 RETURN identity;
END $$;

CREATE FUNCTION farm.lab_dispatch_in_flight(p_attempt uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT EXISTS(SELECT 1 FROM pg_locks l
  WHERE l.locktype='advisory' AND l.granted AND l.objsubid=1
   AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
   AND l.classid::bigint=((hashtextextended('lab-attempt:'||p_attempt::text,0)>>32)&4294967295::bigint)
   AND l.objid::bigint=(hashtextextended('lab-attempt:'||p_attempt::text,0)&4294967295::bigint))
$$;
REVOKE ALL ON FUNCTION farm.lab_dispatch_in_flight(uuid) FROM PUBLIC,huahai_farm_runtime,
 huahai_lab_api_authority,huahai_lab_egress_reader,huahai_lab_egress_writer;

CREATE OR REPLACE FUNCTION farm.lab_dispatch_receipt(p_org uuid,p_job uuid)
RETURNS TABLE(attempt_id uuid,outcome text,request_profile text,cache_profile text,input_sha256 text,
 model text,evidence_sha256 text,model_result jsonb,response_sha256 text,started_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT a.attempt_id,coalesce(r.outcome,CASE WHEN farm.lab_dispatch_in_flight(a.attempt_id)
  THEN 'IN_FLIGHT' ELSE 'UNKNOWN' END),a.request_profile,a.cache_profile,a.input_sha256,
  a.model,a.evidence_sha256,r.model_result,r.response_sha256,a.started_at
 FROM farm.lab_extraction_jobs j JOIN farm.lab_dispatch_attempts a
  ON a.organization_id=j.organization_id AND a.source_sha256=j.source_sha256
 LEFT JOIN farm.lab_dispatch_receipts r ON r.attempt_id=a.attempt_id
 WHERE p_org=farm.company() AND j.organization_id=p_org AND j.job_id=p_job
$$;
