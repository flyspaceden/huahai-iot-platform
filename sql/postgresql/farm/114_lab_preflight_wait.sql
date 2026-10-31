-- 只补偿已证明没有进入外发登记的准备失败；历史尝试与未知结果保持不变。
ALTER TABLE farm.lab_extraction_jobs ADD COLUMN preflight_failures integer NOT NULL DEFAULT 0;
ALTER TABLE farm.lab_extraction_jobs ADD COLUMN preflight_retry_at timestamptz;
ALTER TABLE farm.lab_extraction_jobs ADD CONSTRAINT lab_preflight_failures_bounded
 CHECK(preflight_failures>=0 AND preflight_failures<=attempts);

CREATE FUNCTION farm.guard_lab_preflight_failures() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,farm AS $$ BEGIN
 IF NEW.preflight_failures<OLD.preflight_failures OR NEW.preflight_failures>OLD.preflight_failures+1 THEN
  RAISE EXCEPTION 'HUAI_REASON:LAB_PREFLIGHT_COUNTER_INVALID';
 END IF;
 IF NEW.preflight_failures>OLD.preflight_failures THEN
  IF OLD.status<>'RUNNING' OR OLD.model_attempted_at IS NOT NULL OR NEW.model_attempted_at IS NOT NULL
   OR OLD.model_reference_job_id IS NOT NULL OR OLD.extraction_result IS NOT NULL THEN
   RAISE EXCEPTION 'HUAI_REASON:LAB_PREFLIGHT_COUNTER_INVALID';
  END IF;
  IF NOT ((NEW.status='PENDING' AND NEW.lease_token IS NULL AND NEW.preflight_retry_at IS NOT NULL)
    OR (NEW.status='RUNNING' AND OLD.lease_until<clock_timestamp()
        AND NEW.lease_token IS DISTINCT FROM OLD.lease_token)) THEN
   RAISE EXCEPTION 'HUAI_REASON:LAB_PREFLIGHT_COUNTER_INVALID';
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER lab_preflight_counter BEFORE UPDATE ON farm.lab_extraction_jobs
 FOR EACH ROW EXECUTE FUNCTION farm.guard_lab_preflight_failures();
REVOKE ALL ON FUNCTION farm.guard_lab_preflight_failures() FROM PUBLIC;
