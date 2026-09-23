-- Same-document/version/profile reuse. No cross-organization or file rebinding.
BEGIN;
ALTER TABLE iot.sensor_extraction_jobs ADD COLUMN IF NOT EXISTS processing_profile TEXT
  CHECK (processing_profile IS NULL OR processing_profile ~ '^[0-9a-f]{64}$');
CREATE INDEX IF NOT EXISTS sensor_extraction_reuse_idx
  ON iot.sensor_extraction_jobs(document_id,expected_document_revision,processing_profile);
DO $migration$
DECLARE definition TEXT; marker TEXT := '''job_id'', job.job_id';
BEGIN
  definition := pg_get_functiondef('service_rpc.sensor_extraction_worker_job_json(uuid)'::regprocedure);
  IF position('''processing_profile'', job.processing_profile' in definition)=0 THEN
    IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_MIGRATION_DEFINITION_MISMATCH';
    END IF;
    EXECUTE replace(definition,marker,'''processing_profile'', job.processing_profile, ' || marker);
  END IF;
END $migration$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_extraction_enqueue_profiled(
  target_document UUID, expected_revision BIGINT, key_hash_value TEXT,
  request_hash_value TEXT, trace UUID, profile TEXT, expected_provider TEXT, expected_model TEXT
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
DECLARE actor UUID; document iot.sensor_documents%ROWTYPE;
DECLARE cached JSONB; cached_hash CHAR(64); result JSONB; chosen UUID; reused BOOLEAN := false;
BEGIN
  actor := iam.require_capability('sensor.update');
  IF target_document IS NULL OR expected_revision IS NULL OR expected_revision <= 0 OR trace IS NULL
     OR key_hash_value IS NULL OR key_hash_value !~ '^[0-9a-f]{64}$'
     OR request_hash_value IS NULL OR request_hash_value !~ '^[0-9a-f]{64}$'
     OR profile IS NULL OR profile !~ '^[0-9a-f]{64}$'
     OR expected_provider IS NULL OR expected_provider !~ '^[A-Za-z0-9_.:-]{1,64}$'
     OR expected_model IS NULL OR expected_model !~ '^[A-Za-z0-9_.:-]{1,128}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:EXTRACTION_REQUEST_INVALID';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(actor::text || ':' || key_hash_value, 73250));
  SELECT writes.result,writes.request_hash INTO cached,cached_hash FROM iot.sensor_document_writes writes
    WHERE writes.actor_id=actor AND writes.key_hash=key_hash_value::char(64) FOR UPDATE;
  IF cached IS NOT NULL THEN
    IF cached_hash <> request_hash_value::char(64) THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_CONFLICT'; END IF;
    RETURN jsonb_build_object('value',cached,'replayed',true);
  END IF;
  SELECT * INTO document FROM iot.sensor_documents WHERE document_id=target_document FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows(document.organization_id,NULL) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF document.revision <> expected_revision THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF document.state <> 'READY' AND NOT coalesce((document.state='QUARANTINED'
    AND document.quarantine_reason='PARSER_UNSUPPORTED' AND document.media_type IN
    ('application/pdf','application/vnd.openxmlformats-officedocument.wordprocessingml.document')),false)
  THEN RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_PARSER_UNSUPPORTED'; END IF;
  SELECT job_id INTO chosen FROM iot.sensor_extraction_jobs
    WHERE document_id=target_document AND organization_id=document.organization_id
      AND expected_document_revision=expected_revision AND processing_profile=profile
      AND (status IN ('PENDING','RUNNING') OR (status='SUCCEEDED' AND draft_payload IS NOT NULL
        AND provider_code=expected_provider AND provider_model=expected_model))
    ORDER BY created_at DESC,job_id DESC LIMIT 1;
  reused := chosen IS NOT NULL;
  IF chosen IS NULL THEN
    chosen := gen_random_uuid();
    INSERT INTO iot.sensor_extraction_jobs(job_id,document_id,organization_id,expected_document_revision,requested_by,processing_profile)
    VALUES(chosen,target_document,document.organization_id,expected_revision,actor,profile);
  END IF;
  result := admin_rpc.sensor_extraction_job_json(chosen) || jsonb_build_object('reused',reused);
  INSERT INTO iot.sensor_document_writes(actor_id,organization_id,key_hash,request_hash,result)
    VALUES(actor,document.organization_id,key_hash_value::char(64),request_hash_value::char(64),result);
  PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object(
    'route_key','sensor.document.extract.enqueue','idempotency_key_hash',key_hash_value,
    'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',now(),'organization_id',document.organization_id,
    'reason_code',CASE WHEN reused THEN 'SENSOR_EXTRACTION_REUSED' ELSE 'SENSOR_EXTRACTION_QUEUED' END)),
    'sensor_extraction_job',chosen::text,NULL,result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;
ALTER FUNCTION admin_rpc.sensor_extraction_enqueue_profiled(UUID,BIGINT,TEXT,TEXT,UUID,TEXT,TEXT,TEXT) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_extraction_enqueue_profiled(UUID,BIGINT,TEXT,TEXT,UUID,TEXT,TEXT,TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_extraction_enqueue_profiled(UUID,BIGINT,TEXT,TEXT,UUID,TEXT,TEXT,TEXT) TO huahai_admin_login;
COMMIT;
