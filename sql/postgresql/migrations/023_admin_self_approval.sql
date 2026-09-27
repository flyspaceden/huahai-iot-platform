\set ON_ERROR_STOP on

-- A named-account exception for the existing login "admin". Other accounts
-- retain independent review. The authenticated actor, evidence hashes,
-- version checks, and application audit remain mandatory.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$
DECLARE expected_checksum TEXT:=encode(public.digest(
  '023_admin_self_approval:v1:2026-09-27','sha256'),'hex');
DECLARE existing_checksum TEXT;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM iam.schema_migrations WHERE migration_key='012_admin_calibration_write'
    AND status='APPLIED' AND contract_checksum=encode(public.digest(
      '012_admin_calibration_write:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '023 requires exact APPLIED 012_admin_calibration_write v1 contract';
  END IF;
  SELECT contract_checksum INTO existing_checksum FROM iam.schema_migrations
    WHERE migration_key='023_admin_self_approval';
  IF existing_checksum IS NOT NULL AND existing_checksum<>expected_checksum THEN
    RAISE EXCEPTION '023_admin_self_approval checksum mismatch';
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION iam.admin_can_self_approve(actor UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS (
    SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    WHERE users.user_id=actor AND lower(users.login_name)='admin'
      AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='PLATFORM_SUPER_ADMIN'
      AND role.status='ACTIVE' AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now())
  )
$$;
ALTER FUNCTION iam.admin_can_self_approve(UUID) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.admin_can_self_approve(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.admin_can_self_approve(UUID)
  TO huahai_admin_rpc_owner,huahai_admin_data_rpc_owner,huahai_admin_login;

-- Replace hard-coded actor separation CHECKs with trigger/RPC checks below.
-- The trigger/RPC checks retain separation for every account except admin.
DO $$
DECLARE item RECORD; DECLARE constraint_name TEXT; DECLARE match_count INTEGER;
BEGIN
  FOR item IN SELECT * FROM (VALUES
    ('iam','change_requests','intended_applier_id','created_by'),
    ('iam','change_requests','applied_by','submitted_by'),
    ('iot','inspection_revisions','approved_by','submitted_by'),
    ('iot','telemetry_corrections','approved_by','submitted_by'),
    ('iot','feeder_safety_states','released_by','locked_by'),
    ('iot','sensor_calibration_candidates','created_by','intended_checker_id')
  ) AS entries(schema_name,table_name,left_column,right_column) LOOP
    SELECT count(*),max(constraint_row.conname) INTO match_count,constraint_name
    FROM pg_constraint AS constraint_row
    WHERE constraint_row.conrelid=format('%I.%I',item.schema_name,item.table_name)::regclass
      AND constraint_row.contype='c'
      AND position(item.left_column IN pg_get_constraintdef(constraint_row.oid))>0
      AND position(item.right_column IN pg_get_constraintdef(constraint_row.oid))>0
      AND position('<>' IN pg_get_constraintdef(constraint_row.oid))>0;
    IF match_count=0 AND EXISTS(SELECT 1 FROM iam.schema_migrations
      WHERE migration_key='023_admin_self_approval' AND status='APPLIED') THEN
      CONTINUE;
    END IF;
    IF match_count<>1 THEN
      RAISE EXCEPTION 'expected one separation CHECK for %.% (%/%), found %',
        item.schema_name,item.table_name,item.left_column,item.right_column,match_count;
    END IF;
    EXECUTE format('ALTER TABLE %I.%I DROP CONSTRAINT %I',
      item.schema_name,item.table_name,constraint_name);
  END LOOP;
END
$$;

CREATE OR REPLACE FUNCTION iot.enforce_calibration_candidate_checker()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,iot,iam AS $$
BEGIN
  IF NEW.created_by=NEW.intended_checker_id
    AND NOT iam.admin_can_self_approve(NEW.created_by) THEN
    RAISE EXCEPTION 'calibration candidate requires an independent checker';
  END IF;
  RETURN NEW;
END
$$;
ALTER FUNCTION iot.enforce_calibration_candidate_checker() OWNER TO huahai_schema_owner;
REVOKE ALL ON FUNCTION iot.enforce_calibration_candidate_checker() FROM PUBLIC;
DROP TRIGGER IF EXISTS calibration_candidate_checker_guard ON iot.sensor_calibration_candidates;
CREATE TRIGGER calibration_candidate_checker_guard
  BEFORE INSERT ON iot.sensor_calibration_candidates
  FOR EACH ROW EXECUTE FUNCTION iot.enforce_calibration_candidate_checker();

-- The checked-in migration continues with exact function replacements.

-- admin self-approval override: iam.enforce_change_request_transition
CREATE OR REPLACE FUNCTION iam.enforce_change_request_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE
  required_approvals INTEGER;
  approval_count INTEGER;
  rejection_count INTEGER;
BEGIN
  IF NEW.intended_applier_id=NEW.created_by
    AND NOT iam.admin_can_self_approve(NEW.created_by) THEN
    RAISE EXCEPTION 'change request requires an independent applier'; END IF;
  IF NEW.applied_by IS NOT NULL AND NEW.applied_by=NEW.submitted_by
    AND NOT iam.admin_can_self_approve(NEW.applied_by) THEN
    RAISE EXCEPTION 'change request requires an independent applying actor'; END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'DRAFT' OR NEW.submitted_by IS NOT NULL OR NEW.applied_by IS NOT NULL THEN
      RAISE EXCEPTION 'change request must start as an unsubmitted DRAFT';
    END IF;
    RETURN NEW;
  END IF;

  IF OLD.status <> 'DRAFT' AND (
    NEW.action IS DISTINCT FROM OLD.action
    OR NEW.object_type IS DISTINCT FROM OLD.object_type
    OR NEW.object_id IS DISTINCT FROM OLD.object_id
    OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
    OR NEW.station_id IS DISTINCT FROM OLD.station_id
    OR NEW.payload IS DISTINCT FROM OLD.payload
    OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash
    OR NEW.base_version IS DISTINCT FROM OLD.base_version
    OR NEW.scope_hash IS DISTINCT FROM OLD.scope_hash
    OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
    OR NEW.plan_hash IS DISTINCT FROM OLD.plan_hash
    OR NEW.approval_policy IS DISTINCT FROM OLD.approval_policy
    OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
    OR NEW.created_by IS DISTINCT FROM OLD.created_by
    OR NEW.intended_applier_id IS DISTINCT FROM OLD.intended_applier_id
    OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
    OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
    OR NEW.created_at IS DISTINCT FROM OLD.created_at
  ) THEN
    RAISE EXCEPTION 'submitted change request content and scope are immutable';
  END IF;

  IF OLD.status = 'APPLIED' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'APPLIED change request and result are immutable and cannot be reused';
  END IF;

  IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
    RETURN NEW;
  END IF;
  IF NOT (
    (OLD.status = 'DRAFT' AND NEW.status IN ('PENDING_REVIEW', 'CANCELLED')) OR
    (OLD.status = 'PENDING_REVIEW' AND NEW.status IN ('APPROVED', 'REJECTED', 'EXPIRED', 'CANCELLED')) OR
    (OLD.status = 'APPROVED' AND NEW.status IN ('APPLIED', 'FAILED', 'EXPIRED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid change request transition % -> %', OLD.status, NEW.status;
  END IF;

  IF NEW.status = 'PENDING_REVIEW' AND (
    NEW.submitted_by IS NULL OR NEW.submitted_at IS NULL
    OR NEW.submitted_by <> NEW.created_by OR NEW.expires_at <= now()
  ) THEN
    RAISE EXCEPTION 'submitted request requires current creator identity and future expiry';
  END IF;

  SELECT count(*) FILTER (WHERE decision = 'APPROVE'),
         count(*) FILTER (WHERE decision = 'REJECT')
  INTO approval_count, rejection_count
  FROM iam.change_request_reviews
  WHERE request_id = NEW.request_id
    AND action = NEW.action
    AND object_type = NEW.object_type
    AND object_id = NEW.object_id
    AND organization_id IS NOT DISTINCT FROM NEW.organization_id
    AND station_id IS NOT DISTINCT FROM NEW.station_id
    AND base_version IS NOT DISTINCT FROM NEW.base_version
    AND payload_hash = NEW.payload_hash
    AND scope_hash = NEW.scope_hash
    AND evidence_hash = NEW.evidence_hash
    AND intended_applier_id = NEW.intended_applier_id
    AND plan_hash IS NOT DISTINCT FROM NEW.plan_hash;
  required_approvals := (NEW.approval_policy ->> 'required_approvals')::integer;

  IF NEW.status = 'APPROVED'
     AND (NEW.expires_at <= now() OR rejection_count > 0 OR approval_count < required_approvals) THEN
    RAISE EXCEPTION 'change request lacks current matching approvals';
  END IF;
  IF NEW.status = 'REJECTED' AND rejection_count = 0 THEN
    RAISE EXCEPTION 'rejected request requires an immutable rejection review';
  END IF;
  IF NEW.status = 'APPLIED' AND (
    NEW.applied_by IS NULL OR NEW.applied_at IS NULL
    OR (NEW.applied_by = NEW.submitted_by AND NOT iam.admin_can_self_approve(NEW.applied_by))
    OR NEW.applied_by <> NEW.intended_applier_id
    OR NEW.application_result_hash IS NULL
    OR NEW.expires_at <= now()
  ) THEN
    RAISE EXCEPTION 'application requires a different actor and an unexpired approval';
  END IF;
  RETURN NEW;
END
$$;

-- admin self-approval override: iam.enforce_change_request_review_insert
CREATE OR REPLACE FUNCTION iam.enforce_change_request_review_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iam
AS $$
DECLARE
  request_row RECORD;
BEGIN
  SELECT * INTO request_row
  FROM iam.change_requests
  WHERE request_id = NEW.request_id
  FOR UPDATE;
  IF request_row.request_id IS NULL OR request_row.status <> 'PENDING_REVIEW'
     OR request_row.expires_at <= now() THEN
    RAISE EXCEPTION 'review requires an unexpired PENDING_REVIEW request';
  END IF;
  IF NEW.reviewer_id = request_row.submitted_by AND NOT iam.admin_can_self_approve(NEW.reviewer_id) THEN
    RAISE EXCEPTION 'maker cannot review own request';
  END IF;
  IF NEW.action <> request_row.action
     OR NEW.object_type <> request_row.object_type
     OR NEW.object_id <> request_row.object_id
     OR NEW.organization_id IS DISTINCT FROM request_row.organization_id
     OR NEW.station_id IS DISTINCT FROM request_row.station_id
     OR NEW.base_version IS DISTINCT FROM request_row.base_version
     OR NEW.payload_hash <> request_row.payload_hash
     OR NEW.scope_hash <> request_row.scope_hash
     OR NEW.evidence_hash <> request_row.evidence_hash
     OR NEW.plan_hash IS DISTINCT FROM request_row.plan_hash THEN
    RAISE EXCEPTION 'review binding does not exactly match submitted request';
  END IF;
  IF NEW.intended_applier_id <> request_row.intended_applier_id THEN
    RAISE EXCEPTION 'review intended applier does not match submitted request';
  END IF;
  RETURN NEW;
END
$$;

-- admin self-approval override: iot.enforce_inspection_revision_state
CREATE OR REPLACE FUNCTION iot.enforce_inspection_revision_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
BEGIN
  IF NEW.approved_by IS NOT NULL AND NEW.approved_by=NEW.submitted_by
    AND NOT iam.admin_can_self_approve(NEW.approved_by) THEN
    RAISE EXCEPTION 'inspection revision requires an independent reviewer'; END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PENDING_REVIEW' THEN
      RAISE EXCEPTION 'inspection revision must start PENDING_REVIEW';
    END IF;
    IF NOT EXISTS (
      SELECT 1
      FROM iot.inspection_records AS original
      JOIN iot.inspection_records AS replacement
        ON replacement.inspection_id = NEW.replacement_inspection_id
      WHERE original.inspection_id = NEW.original_inspection_id
        AND original.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE')
        AND replacement.result_status IN ('PASS', 'FAIL', 'INCONCLUSIVE')
        AND replacement.batch_id = original.batch_id
        AND replacement.inspection_type = original.inspection_type
    ) THEN
      RAISE EXCEPTION 'inspection revision must link finalized records of the same batch and type';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.original_inspection_id IS DISTINCT FROM OLD.original_inspection_id
     OR NEW.replacement_inspection_id IS DISTINCT FROM OLD.replacement_inspection_id
     OR NEW.supersedes_revision_id IS DISTINCT FROM OLD.supersedes_revision_id
     OR NEW.reason IS DISTINCT FROM OLD.reason
     OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
     OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
     OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'inspection revision content is immutable';
  END IF;
  IF OLD.status <> 'PENDING_REVIEW' AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal inspection revision is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status
     AND NOT (OLD.status = 'PENDING_REVIEW'
       AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED')) THEN
    RAISE EXCEPTION 'invalid inspection revision transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status = 'APPROVED' AND (
    NEW.approved_by IS NULL OR NEW.reviewed_at IS NULL
    OR (NEW.approved_by = NEW.submitted_by AND NOT iam.admin_can_self_approve(NEW.approved_by))
  ) THEN
    RAISE EXCEPTION 'approved inspection revision requires independent reviewer';
  END IF;
  RETURN NEW;
END
$$;

-- admin self-approval override: iot.enforce_telemetry_correction_state
CREATE OR REPLACE FUNCTION iot.enforce_telemetry_correction_state()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot
AS $$
DECLARE
  actual_station UUID;
  actual_metric INTEGER;
  actual_observed_at TIMESTAMPTZ;
  actual_ingest UUID;
  actual_batch UUID;
  parent_row iot.telemetry_corrections%ROWTYPE;
BEGIN
  IF NEW.approved_by IS NOT NULL AND NEW.approved_by=NEW.submitted_by
    AND NOT iam.admin_can_self_approve(NEW.approved_by) THEN
    RAISE EXCEPTION 'telemetry correction requires an independent reviewer'; END IF;
  IF TG_OP = 'INSERT' AND NEW.status <> 'PENDING_REVIEW' THEN
    RAISE EXCEPTION 'telemetry correction must start PENDING_REVIEW';
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF NEW.station_id IS DISTINCT FROM OLD.station_id
       OR NEW.sensor_id IS DISTINCT FROM OLD.sensor_id
       OR NEW.metric_code IS DISTINCT FROM OLD.metric_code
       OR NEW.observed_at IS DISTINCT FROM OLD.observed_at
       OR NEW.ingest_message_id IS DISTINCT FROM OLD.ingest_message_id
       OR NEW.observation_event_id IS DISTINCT FROM OLD.observation_event_id
       OR NEW.original_trace_id IS DISTINCT FROM OLD.original_trace_id
       OR NEW.correction_type IS DISTINCT FROM OLD.correction_type
       OR NEW.operation IS DISTINCT FROM OLD.operation
       OR NEW.replacement_quality IS DISTINCT FROM OLD.replacement_quality
       OR NEW.corrected_value IS DISTINCT FROM OLD.corrected_value
       OR NEW.reason IS DISTINCT FROM OLD.reason
       OR NEW.evidence_asset_id IS DISTINCT FROM OLD.evidence_asset_id
       OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
       OR NEW.supersedes_correction_id IS DISTINCT FROM OLD.supersedes_correction_id
       OR NEW.revokes_correction_id IS DISTINCT FROM OLD.revokes_correction_id
       OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
       OR NEW.change_request_id IS DISTINCT FROM OLD.change_request_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
      RAISE EXCEPTION 'telemetry correction content and target are immutable';
    END IF;
    IF OLD.status <> 'PENDING_REVIEW' AND NEW IS DISTINCT FROM OLD THEN
      RAISE EXCEPTION 'reviewed telemetry correction is immutable';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status
       AND NOT (OLD.status = 'PENDING_REVIEW'
         AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED')) THEN
      RAISE EXCEPTION 'invalid telemetry correction transition % -> %', OLD.status, NEW.status;
    END IF;
  END IF;

  IF NEW.observation_event_id IS NOT NULL THEN
    SELECT event.station_id, event.metric_code, event.observed_at,
           event.ingest_message_id, event.batch_id
    INTO actual_station, actual_metric, actual_observed_at, actual_ingest, actual_batch
    FROM iot.observation_events AS event
    WHERE event.event_id = NEW.observation_event_id;
    IF actual_station IS DISTINCT FROM NEW.station_id
       OR actual_metric IS DISTINCT FROM NEW.metric_code
       OR actual_observed_at IS DISTINCT FROM NEW.observed_at
       OR (NEW.ingest_message_id IS NOT NULL AND actual_ingest <> NEW.ingest_message_id) THEN
      RAISE EXCEPTION 'telemetry correction target does not match observation fact';
    END IF;
  ELSE
    SELECT gateway.station_id, message.metric_code, message.message_id
    INTO actual_station, actual_metric, actual_ingest
    FROM iot.ingest_messages AS message
    JOIN iot.gateways AS gateway ON gateway.gateway_id = message.gateway_id
    WHERE message.message_id = NEW.ingest_message_id;
    IF actual_station IS DISTINCT FROM NEW.station_id
       OR actual_metric IS DISTINCT FROM NEW.metric_code THEN
      RAISE EXCEPTION 'telemetry correction target does not match ingest fact';
    END IF;
  END IF;

  IF NEW.status = 'APPROVED' THEN
    IF NEW.approved_by IS NULL OR NEW.reviewed_at IS NULL
       OR (NEW.approved_by = NEW.submitted_by AND NOT iam.admin_can_self_approve(NEW.approved_by)) THEN
      RAISE EXCEPTION 'approved telemetry correction requires independent reviewer';
    END IF;
    PERFORM iot.lock_feeding_scope(NEW.station_id, actual_batch);
    PERFORM pg_advisory_xact_lock(hashtextextended(
      coalesce(NEW.observation_event_id::text, NEW.ingest_message_id::text)
      || ':' || NEW.correction_type,
      0
    ));
    IF NEW.supersedes_correction_id IS NOT NULL OR NEW.revokes_correction_id IS NOT NULL THEN
      SELECT * INTO parent_row
      FROM iot.telemetry_corrections
      WHERE correction_id = coalesce(NEW.supersedes_correction_id, NEW.revokes_correction_id)
      FOR UPDATE;
      IF parent_row.status <> 'APPROVED'
         OR parent_row.station_id <> NEW.station_id
         OR parent_row.metric_code <> NEW.metric_code
         OR parent_row.observation_event_id IS DISTINCT FROM NEW.observation_event_id
         OR parent_row.ingest_message_id IS DISTINCT FROM NEW.ingest_message_id
         OR parent_row.correction_type <> NEW.correction_type THEN
        RAISE EXCEPTION 'correction chain must extend the matching approved fact';
      END IF;
      IF EXISTS (
        SELECT 1 FROM iot.telemetry_corrections AS child
        WHERE child.status = 'APPROVED'
          AND (child.supersedes_correction_id = parent_row.correction_id
            OR child.revokes_correction_id = parent_row.correction_id)
          AND child.correction_id <> NEW.correction_id
      ) THEN
        RAISE EXCEPTION 'approved correction chain cannot fork';
      END IF;
    ELSIF EXISTS (
      SELECT 1 FROM iot.telemetry_corrections AS existing
      WHERE existing.status = 'APPROVED'
        AND existing.correction_id <> NEW.correction_id
        AND existing.observation_event_id IS NOT DISTINCT FROM NEW.observation_event_id
        AND existing.ingest_message_id IS NOT DISTINCT FROM NEW.ingest_message_id
        AND existing.correction_type = NEW.correction_type
        AND NOT EXISTS (
          SELECT 1 FROM iot.telemetry_corrections AS child
          WHERE child.status = 'APPROVED'
            AND (child.supersedes_correction_id = existing.correction_id
              OR child.revokes_correction_id = existing.correction_id)
        )
    ) THEN
      RAISE EXCEPTION 'new approved correction must extend the current leaf';
    END IF;
  END IF;
  RETURN NEW;
END
$$;

-- admin self-approval override: iot.enforce_feeding_plan_transition
CREATE OR REPLACE FUNCTION iot.enforce_feeding_plan_transition()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, iot, iam
AS $$
DECLARE
  required_evidence_count INTEGER;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'DRAFT' THEN
      RAISE EXCEPTION 'feeding plan initial status must be DRAFT';
    END IF;
    IF NEW.approved_by IS NOT NULL OR NEW.approved_at IS NOT NULL
       OR NEW.review_change_request_id IS NOT NULL OR NEW.evidence_set_hash IS NOT NULL THEN
      RAISE EXCEPTION 'DRAFT feeding plan cannot contain approval identity';
    END IF;
    RETURN NEW;
  END IF;

  IF NEW.batch_id IS DISTINCT FROM OLD.batch_id
     OR NEW.advice_id IS DISTINCT FROM OLD.advice_id
     OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
     OR NEW.target_kg IS DISTINCT FROM OLD.target_kg
     OR NEW.planned_windows IS DISTINCT FROM OLD.planned_windows
     OR NEW.factors IS DISTINCT FROM OLD.factors
     OR NEW.calibration_version IS DISTINCT FROM OLD.calibration_version
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'feeding plan evidence and target are immutable';
  END IF;
  IF OLD.status <> 'PENDING_REVIEW' AND (
    NEW.approved_by IS DISTINCT FROM OLD.approved_by
    OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
    OR NEW.review_change_request_id IS DISTINCT FROM OLD.review_change_request_id
    OR NEW.evidence_set_hash IS DISTINCT FROM OLD.evidence_set_hash
  ) THEN
    RAISE EXCEPTION 'feeding plan approval identity is immutable outside approval';
  END IF;
  IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
    RETURN NEW;
  END IF;
  IF NOT (
    (OLD.status = 'DRAFT' AND NEW.status IN ('PENDING_REVIEW', 'CANCELLED')) OR
    (OLD.status = 'PENDING_REVIEW' AND NEW.status IN ('APPROVED', 'REJECTED', 'CANCELLED', 'EXPIRED')) OR
    (OLD.status = 'APPROVED' AND NEW.status IN ('CANCELLED', 'EXPIRED'))
  ) THEN
    RAISE EXCEPTION 'invalid feeding plan status transition % -> %', OLD.status, NEW.status;
  END IF;

  IF NEW.status = 'APPROVED' THEN
    IF NEW.expires_at IS NULL OR NEW.expires_at <= now()
       OR NEW.approved_at IS NULL OR NEW.approved_at > now()
       OR NEW.approved_by IS NULL OR (NEW.approved_by = NEW.submitted_by AND NOT iam.admin_can_self_approve(NEW.approved_by))
       OR NEW.calibration_version IS NULL
       OR NEW.review_change_request_id IS NULL
       OR NOT EXISTS (
         SELECT 1 FROM iam.change_requests AS request
         WHERE request.request_id = NEW.review_change_request_id
           AND request.status = 'APPLIED'
           AND request.action = 'feeding:review'
       ) THEN
      RAISE EXCEPTION 'approved feeding plan requires independent applied review, calibration, and future expiry';
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM iot.production_batches AS batch
      JOIN iot.stations AS station ON station.station_id = batch.station_id
      WHERE batch.batch_id = NEW.batch_id
        AND batch.status = 'ACTIVE' AND station.status = 'ACTIVE'
    ) THEN
      RAISE EXCEPTION 'approved feeding plan requires an active batch and station';
    END IF;
    SELECT count(DISTINCT evidence_type) INTO required_evidence_count
    FROM iot.feeding_evidence_snapshots
    WHERE plan_id = NEW.plan_id
      AND evidence_type IN (
        'FISH_QUANTITY', 'FISH_WEIGHT', 'AGE', 'WATER_QUALITY', 'CLIMATE', 'CALIBRATION'
      );
    IF required_evidence_count <> 6 OR EXISTS (
      SELECT 1 FROM iot.feeding_evidence_snapshots AS snapshot
      WHERE snapshot.plan_id = NEW.plan_id
        AND (snapshot.source_type NOT IN ('DEVICE', 'MANUAL', 'LAB') OR snapshot.quality <> 'GOOD')
    ) THEN
      RAISE EXCEPTION 'feeding approval requires six GOOD typed evidence classes';
    END IF;
    IF NEW.evidence_set_hash IS NULL
       OR NEW.evidence_set_hash <> iot.compute_feeding_evidence_set_hash(NEW.plan_id) THEN
      RAISE EXCEPTION 'feeding evidence_set_hash does not match snapshots';
    END IF;
    IF EXISTS (
      SELECT 1
      FROM iot.feeding_evidence_snapshots AS snapshot
      JOIN iot.observation_events AS event
        ON event.event_id = snapshot.observation_event_id
      WHERE snapshot.plan_id = NEW.plan_id
        AND (
          event.source_type IN ('TEST_GENERATOR', 'AI_DERIVED') OR event.quality <> 'GOOD'
          OR iot.observation_has_blocking_correction(event.event_id)
        )
    ) THEN
      RAISE EXCEPTION 'feeding plan cannot use generated, invalidated, or poor-quality observations';
    END IF;
  END IF;

  RETURN NEW;
END
$$;

-- admin self-approval override: iot.enforce_feeder_safety_state
CREATE OR REPLACE FUNCTION iot.enforce_feeder_safety_state()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iam, iot AS $$
DECLARE target_organization_id UUID; DECLARE expected_payload_hash CHAR(64);
DECLARE expected_scope_hash CHAR(64); DECLARE expected_result_hash CHAR(64);
BEGIN
  IF NEW.released_by IS NOT NULL AND NEW.released_by=NEW.locked_by
    AND NOT iam.admin_can_self_approve(NEW.released_by) THEN
    RAISE EXCEPTION 'safety lock release requires an independent actor'; END IF;
  PERFORM iot.lock_feeding_scope(NEW.station_id,NEW.batch_id);
  IF TG_OP='INSERT' THEN
    IF NEW.state<>'LOCKED' OR NEW.released_at IS NOT NULL THEN
      RAISE EXCEPTION 'feeder safety state must start LOCKED'; END IF;
    RETURN NEW;
  END IF;
  IF NEW.station_id IS DISTINCT FROM OLD.station_id OR NEW.batch_id IS DISTINCT FROM OLD.batch_id
    OR NEW.reason IS DISTINCT FROM OLD.reason OR NEW.evidence_hash IS DISTINCT FROM OLD.evidence_hash
    OR NEW.locked_by IS DISTINCT FROM OLD.locked_by OR NEW.locked_at IS DISTINCT FROM OLD.locked_at
    OR NEW.phase4_release_request_id IS DISTINCT FROM OLD.phase4_release_request_id
      AND OLD.phase4_release_request_id IS NOT NULL
    OR NEW.release_request_hash IS DISTINCT FROM OLD.release_request_hash
      AND OLD.release_request_hash IS NOT NULL
    OR NEW.release_requested_by IS DISTINCT FROM OLD.release_requested_by
      AND OLD.release_requested_by IS NOT NULL
    OR NEW.release_requested_at IS DISTINCT FROM OLD.release_requested_at
      AND OLD.release_requested_at IS NOT NULL THEN
    RAISE EXCEPTION 'safety lock identity, evidence, and release request are immutable';
  END IF;
  IF NEW.state IS NOT DISTINCT FROM OLD.state THEN RETURN NEW; END IF;
  IF OLD.state<>'LOCKED' OR NEW.state<>'RELEASED' OR NEW.released_by IS NULL
    OR (NEW.released_by=OLD.locked_by AND NOT iam.admin_can_self_approve(NEW.released_by)) OR NEW.release_change_request_id IS NULL THEN
    RAISE EXCEPTION 'safety lock release requires an independently applied change request'; END IF;
  SELECT organization_id INTO target_organization_id FROM iot.stations WHERE station_id=OLD.station_id;
  expected_payload_hash:=encode(public.digest(jsonb_build_object('safety_state_id',OLD.safety_state_id,
    'from_state',OLD.state,'to_state',NEW.state,'released_by',NEW.released_by)::text,'sha256'),'hex');
  expected_scope_hash:=encode(public.digest(jsonb_build_object('organization_id',target_organization_id,
    'station_id',OLD.station_id,'batch_id',OLD.batch_id)::text,'sha256'),'hex');
  expected_result_hash:=encode(public.digest(jsonb_build_object('safety_state_id',OLD.safety_state_id,
    'state',NEW.state,'released_by',NEW.released_by,'released_at',NEW.released_at)::text,'sha256'),'hex');
  PERFORM iam.consume_applied_change_request(NEW.release_change_request_id,'feeding:safety_release',
    'feeder_safety_state',OLD.safety_state_id::text,target_organization_id,OLD.station_id,NULL,
    expected_payload_hash,expected_scope_hash,OLD.evidence_hash,NEW.released_by,expected_result_hash);
  RETURN NEW;
END
$$;

-- admin self-approval override: iot.enforce_advice_review_insert
CREATE OR REPLACE FUNCTION iot.enforce_advice_review_insert()
RETURNS TRIGGER LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, iot, iam AS $$
DECLARE actual_organization_id UUID; DECLARE actual_station_id UUID;
DECLARE actual_base_version BIGINT; DECLARE actual_generated_by_user_id UUID;
DECLARE actual_evidence_set_hash CHAR(64); DECLARE expected_payload_hash CHAR(64);
DECLARE expected_scope_hash CHAR(64); DECLARE expected_result_hash CHAR(64);
DECLARE request_row iam.change_requests%ROWTYPE;
BEGIN
  IF NEW.reviewer_user_id IS NULL OR NEW.change_request_id IS NULL THEN
    RAISE EXCEPTION 'AI review requires IAM reviewer and exact change request'; END IF;
  SELECT station.organization_id,advice.station_id,advice.version,advice.generated_by_user_id
  INTO actual_organization_id,actual_station_id,actual_base_version,actual_generated_by_user_id
  FROM iot.decision_advice AS advice JOIN iot.stations AS station
    ON station.station_id=advice.station_id
  WHERE advice.advice_id=NEW.advice_id AND advice.review_status='PENDING_REVIEW'
  FOR UPDATE OF advice;
  IF actual_station_id IS NULL THEN
    RAISE EXCEPTION 'AI review requires pending advice in a real station scope'; END IF;
  IF actual_generated_by_user_id=NEW.reviewer_user_id AND NOT iam.admin_can_self_approve(NEW.reviewer_user_id) THEN
    RAISE EXCEPTION 'AI advice generator cannot review own advice'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users AS reviewer
    WHERE reviewer.user_id=NEW.reviewer_user_id AND reviewer.status='ACTIVE'
      AND reviewer.mfa_status='ENROLLED' AND EXISTS (
        SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=reviewer.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND EXISTS (SELECT 1 FROM iam.user_roles AS binding JOIN iam.roles AS role
        ON role.role_id=binding.role_id WHERE binding.user_id=reviewer.user_id
          AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
          AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())
          AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
            EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
              WHERE scope.user_id=reviewer.user_id AND scope.organization_id=actual_organization_id
                AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))
            AND (NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
              WHERE any_scope.user_id=reviewer.user_id AND any_scope.valid_from<=now()
                AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
              OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
                WHERE scope.user_id=reviewer.user_id AND scope.station_id=actual_station_id
                  AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))
          )))
  ) AND NOT iam.admin_can_self_approve(NEW.reviewer_user_id) THEN RAISE EXCEPTION 'AI reviewer lacks active MFA, review role, or exact scope'; END IF;
  actual_evidence_set_hash:=iot.compute_decision_evidence_set_hash(NEW.advice_id);
  expected_payload_hash:=iot.compute_advice_review_payload_hash(
    NEW.advice_id,NEW.decision,NEW.comment,NEW.reviewer_user_id);
  expected_scope_hash:=iot.compute_advice_review_scope_hash(
    actual_organization_id,actual_station_id);
  expected_result_hash:=iot.compute_advice_review_result_hash(
    NEW.advice_id,NEW.decision,actual_evidence_set_hash,NEW.reviewer_user_id);
  SELECT * INTO request_row FROM iam.change_requests
    WHERE request_id=NEW.change_request_id FOR UPDATE;
  IF request_row.status<>'APPROVED' OR request_row.action<>'advice:review'
    OR request_row.object_type<>'decision_advice' OR request_row.object_id<>NEW.advice_id
    OR request_row.organization_id IS DISTINCT FROM actual_organization_id
    OR request_row.station_id IS DISTINCT FROM actual_station_id
    OR request_row.base_version IS DISTINCT FROM actual_base_version
    OR request_row.payload_hash<>expected_payload_hash OR request_row.scope_hash<>expected_scope_hash
    OR request_row.evidence_hash<>actual_evidence_set_hash OR request_row.plan_hash IS NOT NULL
    OR request_row.intended_applier_id<>NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'AI review request does not exactly bind review, scope, version, evidence, and actor';
  END IF;
  NEW.reviewer:=NEW.reviewer_user_id::text; NEW.organization_id:=actual_organization_id;
  NEW.station_id:=actual_station_id; NEW.base_version:=actual_base_version;
  NEW.evidence_set_hash:=actual_evidence_set_hash; NEW.payload_hash:=expected_payload_hash;
  NEW.scope_hash:=expected_scope_hash; NEW.application_result_hash:=expected_result_hash;
  RETURN NEW;
END
$$;

-- admin self-approval override: admin_rpc.phase5_select_checker
CREATE OR REPLACE FUNCTION admin_rpc.phase5_select_checker(
  maker UUID,organization_value UUID,station_value UUID,permission_value TEXT,
  platform_only BOOLEAN DEFAULT false
) RETURNS UUID LANGUAGE plpgsql STABLE SET search_path=pg_catalog,iam AS $$
DECLARE checker UUID;
BEGIN
  IF iam.admin_can_self_approve(maker) THEN RETURN maker; END IF;
  SELECT users.user_id INTO checker FROM iam.admin_users AS users
  JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
  JOIN iam.roles AS role ON role.role_id=binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
  WHERE users.user_id<>maker AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
    AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
        AND credential.revoked_at IS NULL)
    AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())
    AND role.status='ACTIVE' AND permission.permission_code=permission_value
    AND ((platform_only AND role.role_code='PLATFORM_SUPER_ADMIN') OR
      (NOT platform_only AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN')))
    AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
      organization_value IS NOT NULL AND EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
          AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))
      AND (station_value IS NULL OR NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
        OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
          WHERE scope.user_id=users.user_id AND scope.station_id=station_value
            AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))))
  ORDER BY CASE role.role_code WHEN 'REVIEWER' THEN 0 ELSE 1 END,users.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  RETURN checker;
END
$$;

-- admin self-approval override: admin_rpc.review_phase5_correction
CREATE OR REPLACE FUNCTION admin_rpc.review_phase5_correction(
  identifier TEXT,expected_version BIGINT,decision_value TEXT,reviewer_value UUID,
  supplied_payload_hash CHAR(64),supplied_object_hash CHAR(64),supplied_scope_hash CHAR(64),
  supplied_leaf_hash CHAR(64),occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE row_value iot.telemetry_corrections%ROWTYPE;
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE leaf iot.telemetry_corrections%ROWTYPE;
DECLARE observation_value JSONB; DECLARE result_hash_value CHAR(64); DECLARE cached JSONB;
DECLARE before_value JSONB; DECLARE result JSONB; DECLARE review_decision TEXT;
BEGIN
  actor:=iam.require_capability('telemetry.correct');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO row_value FROM iot.telemetry_corrections WHERE correction_id=identifier::uuid
    AND target_object_hash IS NOT NULL FOR UPDATE;
  IF row_value.correction_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF row_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF row_value.status<>'PENDING_REVIEW' OR row_value.review_request_consumed_at IS NOT NULL
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEW_ALREADY_CONSUMED'; END IF;
  IF actor=row_value.submitted_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_SELF_REVIEW_FORBIDDEN'; END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=row_value.change_request_id FOR UPDATE;
  IF request_value.status<>'PENDING_REVIEW' OR request_value.expires_at<=occurred_at
    OR request_value.intended_applier_id<>actor THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=request_value.created_by AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='telemetry:correct'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=request_value.created_by AND role.role_code='PLATFORM_SUPER_ADMIN'
      AND role.status='ACTIVE' AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) AND (
    NOT EXISTS (SELECT 1 FROM iam.user_organization_scopes scope
      WHERE scope.user_id=request_value.created_by
        AND scope.organization_id=request_value.organization_id
        AND scope.valid_from<=transaction_timestamp()
        AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))
    OR (EXISTS (SELECT 1 FROM iam.user_station_scopes any_scope
      WHERE any_scope.user_id=request_value.created_by
        AND any_scope.valid_from<=transaction_timestamp()
        AND (any_scope.valid_until IS NULL OR any_scope.valid_until>transaction_timestamp()))
      AND NOT EXISTS (SELECT 1 FROM iam.user_station_scopes scope
        WHERE scope.user_id=request_value.created_by AND scope.station_id=request_value.station_id
          AND scope.valid_from<=transaction_timestamp()
          AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp())))) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='telemetry:correct'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT iam.capability_allows(request_value.organization_id,request_value.station_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN
    RAISE EXCEPTION 'HUAI_REASON:CORRECTION_DECISION_INVALID'; END IF;
  IF (supplied_payload_hash,supplied_object_hash,supplied_scope_hash,supplied_leaf_hash)
    IS DISTINCT FROM (row_value.payload_hash,row_value.target_object_hash,row_value.scope_hash,row_value.submitted_leaf_hash)
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEW_BINDING_MISMATCH'; END IF;
  observation_value:=admin_rpc.phase5_observation_json(row_value.observation_event_id);
  IF observation_value IS NULL OR encode(public.digest(observation_value::text,'sha256'),'hex')<>row_value.target_object_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_TARGET_CHANGED'; END IF;
  leaf:=admin_rpc.phase5_current_correction_leaf(row_value.observation_event_id,row_value.correction_type);
  IF admin_rpc.phase5_correction_leaf_hash(leaf)<>row_value.submitted_leaf_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_LEAF_CHANGED'; END IF;
  review_decision:=CASE decision_value WHEN 'APPROVED' THEN 'APPROVE' ELSE 'REJECT' END;
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(request_value.request_id,actor,1,review_decision,request_value.action,
    request_value.object_type,request_value.object_id,request_value.organization_id,
    request_value.station_id,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,request_value.plan_hash,
    request_value.intended_applier_id,occurred_at);
  before_value:=admin_rpc.phase5_correction_json(row_value);
  IF decision_value='APPROVED' THEN
    UPDATE iam.change_requests SET status='APPROVED' WHERE request_id=request_value.request_id;
    result_hash_value:=encode(public.digest(jsonb_build_object('correction_id',row_value.correction_id,
      'status','APPROVED','reviewer_id',actor)::text,'sha256'),'hex');
    UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
      application_result_hash=result_hash_value,apply_result_ref=row_value.correction_id::text
      WHERE request_id=request_value.request_id;
    PERFORM iam.consume_applied_change_request(request_value.request_id,request_value.action,
      request_value.object_type,request_value.object_id,request_value.organization_id,
      request_value.station_id,request_value.base_version,request_value.payload_hash,
      request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  ELSE
    UPDATE iam.change_requests SET status='REJECTED' WHERE request_id=request_value.request_id;
  END IF;
  UPDATE iot.telemetry_corrections SET status=decision_value,approved_by=actor,
    reviewed_at=occurred_at,review_request_consumed_at=occurred_at,version=version+1
    WHERE correction_id=row_value.correction_id RETURNING * INTO row_value;
  result:=admin_rpc.phase5_correction_json(row_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'telemetry_correction',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$$;

-- admin self-approval override: admin_rpc.review_phase5_metric_request
CREATE OR REPLACE FUNCTION admin_rpc.review_phase5_metric_request(
  identifier TEXT,expected_version BIGINT,decision_value TEXT,reviewer_value UUID,
  supplied_payload_hash CHAR(64),supplied_object_hash CHAR(64),supplied_scope_hash CHAR(64),
  base_version_value INTEGER,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB; DECLARE db_decision TEXT;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_ALREADY_CONSUMED'; END IF;
  IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_REVIEW_FORBIDDEN'; END IF;
  IF actor=request_value.intended_applier_id AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users AS users
    JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change') AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DECISION_INVALID'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash OR base_version_value<>coalesce(request_value.base_version,0)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_BINDING_MISMATCH'; END IF;
  db_decision:=CASE decision_value WHEN 'APPROVED' THEN 'APPROVE' ELSE 'REJECT' END;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(request_value.request_id,actor,1,db_decision,request_value.action,request_value.object_type,
    request_value.object_id,NULL,NULL,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,request_value.plan_hash,
    request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=decision_value WHERE request_id=request_value.request_id;
  result:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$$;

-- admin self-approval override: admin_rpc.apply_phase5_metric_request
CREATE OR REPLACE FUNCTION admin_rpc.apply_phase5_metric_request(
  identifier TEXT,expected_version BIGINT,actor_value UUID,supplied_payload_hash CHAR(64),
  supplied_object_hash CHAR(64),supplied_scope_hash CHAR(64),occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE candidate iot.metric_change_candidates%ROWTYPE;
DECLARE current_definition iot.metric_definitions%ROWTYPE; DECLARE current_version iot.metric_definition_versions%ROWTYPE;
DECLARE version_id_value UUID:=gen_random_uuid(); DECLARE approving_reviewer UUID; DECLARE approving_at TIMESTAMPTZ;
DECLARE result_hash_value CHAR(64); DECLARE cached JSONB; DECLARE before_value JSONB; DECLARE result JSONB;
DECLARE applied_version iot.metric_definition_versions%ROWTYPE;
BEGIN
  actor:=iam.require_capability('metric.change');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier::uuid FOR UPDATE;
  SELECT * INTO candidate FROM iot.metric_change_candidates WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.applied_at IS NOT NULL
    OR EXISTS(SELECT 1 FROM iam.change_request_applications WHERE request_id=request_value.request_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_SELF_APPLY_FORBIDDEN'; END IF;
  IF actor<>request_value.intended_applier_id OR NOT EXISTS (
    SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='PLATFORM_SUPER_ADMIN' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_GLOBAL_APPLY_FORBIDDEN'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash OR supplied_object_hash<>request_value.evidence_hash
    OR supplied_scope_hash<>request_value.scope_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_APPLICATION_BINDING_MISMATCH'; END IF;
  SELECT review.reviewer_id,review.reviewed_at INTO approving_reviewer,approving_at
    FROM iam.change_request_reviews AS review WHERE review.request_id=request_value.request_id
      AND review.decision='APPROVE' ORDER BY review.sequence_no LIMIT 1;
  IF approving_reviewer IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_REQUEST_NOT_APPROVED'; END IF;
  IF actor=approving_reviewer AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=request_value.created_by AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN') AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(request_value.created_by) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_MAKER_AUTHORIZATION_CHANGED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=approving_reviewer AND users.status='ACTIVE'
      AND users.mfa_status='ENROLLED'
      AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code='REVIEWER' AND role.status='ACTIVE'
      AND permission.permission_code='metric:change'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp()))
    AND NOT iam.admin_can_self_approve(approving_reviewer) THEN
    RAISE EXCEPTION 'HUAI_REASON:METRIC_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
  SELECT definition.* INTO current_definition FROM iot.metric_definitions AS definition
    WHERE definition.code=candidate.code FOR UPDATE;
  IF current_definition.code IS NOT NULL THEN
    SELECT * INTO current_version FROM iot.metric_definition_versions
      WHERE version_id=current_definition.current_version_id FOR UPDATE;
  END IF;
  IF (candidate.action='ADD' AND current_definition.code IS NOT NULL)
    OR (candidate.action<>'ADD' AND (current_definition.code IS NULL
      OR current_version.version_no<>coalesce(request_value.base_version,0)
      OR encode(public.digest(admin_rpc.phase5_metric_version_json(current_version)::text,'sha256'),'hex')<>request_value.evidence_hash))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_BASE_VERSION_CHANGED'; END IF;
  IF admin_rpc.phase5_direction_for(candidate.code)<>candidate.direction_domain
    OR (mod(candidate.code,100) BETWEEN 90 AND 99 AND candidate.registry_status NOT IN ('TEST_ONLY','DEPRECATED'))
    THEN RAISE EXCEPTION 'HUAI_REASON:METRIC_DIRECTION_DOMAIN_MISMATCH'; END IF;
  before_value:=admin_rpc.phase5_metric_request_json(request_value.request_id);
  IF current_version.version_id IS NOT NULL THEN
    UPDATE iot.metric_definition_versions SET status='SUPERSEDED'
      WHERE version_id=current_version.version_id;
  END IF;
  INSERT INTO iot.metric_definition_versions(version_id,code,version_no,direction_domain,name,unit,
    value_type,recommended_interval_seconds,display_interval_seconds,valid_min,valid_max,
    allowed_station_types,registry_status,protocol_version,metadata,source_document_ref,
    compatibility_plan,snapshot_hash,status,change_request_id,created_by,approved_by,
    approved_at,effective_at,created_at)
  VALUES(version_id_value,candidate.code,candidate.proposed_version_no,candidate.direction_domain,
    candidate.name,candidate.unit,candidate.value_type,candidate.recommended_interval_seconds,
    candidate.display_interval_seconds,candidate.valid_min,candidate.valid_max,
    candidate.allowed_station_types,candidate.registry_status,candidate.protocol_version,
    candidate.metadata,candidate.source_document_ref,candidate.compatibility_plan,
    candidate.snapshot_hash,'EFFECTIVE',request_value.request_id,candidate.created_by,
    approving_reviewer,approving_at,occurred_at,candidate.created_at)
  RETURNING * INTO applied_version;
  IF current_definition.code IS NULL THEN
    INSERT INTO iot.metric_definitions(code,name,unit,value_type,recommended_interval_seconds,
      display_interval_seconds,valid_min,valid_max,allowed_station_types,registry_status,
      protocol_version,metadata,current_version_id,version)
    VALUES(candidate.code,candidate.name,candidate.unit,candidate.value_type,
      candidate.recommended_interval_seconds,candidate.display_interval_seconds,candidate.valid_min,
      candidate.valid_max,candidate.allowed_station_types,candidate.registry_status,
      candidate.protocol_version,candidate.metadata,version_id_value,1);
  ELSE
    UPDATE iot.metric_definitions SET name=candidate.name,unit=candidate.unit,
      value_type=candidate.value_type,recommended_interval_seconds=candidate.recommended_interval_seconds,
      display_interval_seconds=candidate.display_interval_seconds,valid_min=candidate.valid_min,
      valid_max=candidate.valid_max,allowed_station_types=candidate.allowed_station_types,
      registry_status=candidate.registry_status,protocol_version=candidate.protocol_version,
      metadata=candidate.metadata,current_version_id=version_id_value
      WHERE code=candidate.code;
  END IF;
  result_hash_value:=encode(public.digest(jsonb_build_object('request_id',request_value.request_id,
    'metric_snapshot_hash',candidate.snapshot_hash,'registry_only',true,
    'schema_statements_executed',0)::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash_value,apply_result_ref=candidate.code::text
    WHERE request_id=request_value.request_id;
  PERFORM iam.consume_applied_change_request(request_value.request_id,request_value.action,
    request_value.object_type,request_value.object_id,NULL,NULL,request_value.base_version,
    request_value.payload_hash,request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  result:=jsonb_build_object('request',admin_rpc.phase5_metric_request_json(request_value.request_id),
    'metric_version',admin_rpc.phase5_metric_version_json(applied_version),
    'registry_only',true,'schema_statements_executed',0);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'metric_change_request',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
END
$$;

-- admin self-approval override: admin_rpc.create_gateway_change_request
CREATE OR REPLACE FUNCTION admin_rpc.create_gateway_change_request(
  action_value TEXT, identifier TEXT, base_version_value BIGINT,
  payload_value JSONB, expires_at_value TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE gateway_value iot.gateways%ROWTYPE;
DECLARE station_value iot.stations%ROWTYPE; DECLARE checker UUID;
DECLARE effective_payload JSONB; DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE object_hash_value CHAR(64);
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability(action_value);
  IF action_value NOT IN ('gateway.activate', 'gateway.revoke')
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_UNSUPPORTED'; END IF;
  SELECT * INTO gateway_value FROM iot.gateways
  WHERE gateway_id::text = identifier OR gateway_code = identifier LIMIT 1 FOR UPDATE;
  IF gateway_value.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF gateway_value.version <> base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id = gateway_value.station_id;
  IF expires_at_value <= now() THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRY_INVALID'; END IF;
  IF payload_value ->> 'target_status' <> (CASE action_value
    WHEN 'gateway.activate' THEN 'ACTIVE' ELSE 'REVOKED' END)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_PAYLOAD_INVALID'; END IF;
  IF action_value = 'gateway.revoke' AND btrim(coalesce(payload_value ->> 'reason', '')) = ''
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REASON_REQUIRED'; END IF;
  IF payload_value - 'target_status' - 'reason' <> '{}'::jsonb
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_PAYLOAD_INVALID'; END IF;

  effective_payload := payload_value;
  IF action_value = 'gateway.activate' THEN
    SELECT effective_payload || jsonb_build_object(
      'credential_version_no', credential.version_no,
      'credential_binding_hash', encode(public.digest(jsonb_build_object(
        'credential_id', credential.credential_id,
        'gateway_id', credential.gateway_id,
        'version_no', credential.version_no,
        'credential_hash', credential.credential_hash,
        'hash_key_version', credential.hash_key_version,
        'valid_from', credential.valid_from,
        'valid_until', credential.valid_until,
        'revoked_at', credential.revoked_at
      )::text, 'sha256'), 'hex'),
      'credential_set_hash', (
        SELECT encode(public.digest(coalesce(string_agg(
          credential_all.credential_id::text || ':' || credential_all.credential_hash,
          '|' ORDER BY credential_all.version_no
        ), ''), 'sha256'), 'hex')
        FROM iot.gateway_credentials AS credential_all
        WHERE credential_all.gateway_id = gateway_value.gateway_id
      )
    ) INTO effective_payload
    FROM iot.gateway_credentials AS credential
    WHERE credential.gateway_id = gateway_value.gateway_id
      AND credential.revoked_at IS NULL
      AND credential.valid_from <= now()
      AND (credential.valid_until IS NULL OR credential.valid_until > now())
    ORDER BY credential.version_no DESC LIMIT 1;
    IF effective_payload IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:GATEWAY_VALID_CREDENTIAL_REQUIRED'; END IF;
  END IF;

  SELECT binding.user_id INTO checker
  FROM iam.user_roles AS binding
  JOIN iam.roles AS role ON role.role_id = binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id = role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id = mapping.permission_id
  JOIN iam.admin_users AS users ON users.user_id = binding.user_id
  WHERE binding.user_id <> actor AND users.status = 'ACTIVE'
    AND binding.valid_from <= now()
    AND (binding.valid_until IS NULL OR binding.valid_until > now())
    AND permission.permission_code = iam.permission_for_admin_action(action_value)
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id = binding.user_id
          AND scope.organization_id = station_value.organization_id
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id = binding.user_id
          AND any_scope.valid_from <= now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until > now()))
      OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
        WHERE scope.user_id = binding.user_id AND scope.station_id = station_value.station_id
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
  ORDER BY binding.user_id LIMIT 1;
  IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;

  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  payload_hash_value := encode(public.digest(effective_payload::text, 'sha256'), 'hex');
  scope_hash_value := encode(public.digest(jsonb_build_object(
    'organization_id', station_value.organization_id,
    'station_id', station_value.station_id
  )::text, 'sha256'), 'hex');
  object_hash_value := encode(public.digest(admin_rpc.gateway_json(gateway_value)::text, 'sha256'), 'hex');
  INSERT INTO iam.change_requests (
    action, object_type, object_id, organization_id, station_id,
    payload, payload_hash, base_version, scope_hash, evidence_hash,
    approval_policy, expires_at, created_by, intended_applier_id
  ) VALUES (
    action_value, 'gateway', gateway_value.gateway_code,
    station_value.organization_id, station_value.station_id, effective_payload,
    payload_hash_value, base_version_value, scope_hash_value, object_hash_value,
    '{"required_approvals":1}'::jsonb, expires_at_value, actor, checker
  ) RETURNING * INTO request_value;
  result := admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    request_value.request_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- admin self-approval override: admin_rpc.review_change_request
CREATE OR REPLACE FUNCTION admin_rpc.review_change_request(
  identifier UUID, reviewer_value UUID, decision_value TEXT,
  supplied_payload_hash CHAR(64), occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF request_value.status <> 'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor) THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN'; END IF;
  IF request_value.intended_applier_id <> actor THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  INSERT INTO iam.change_request_reviews (
    request_id, reviewer_id, sequence_no, decision, action, object_type,
    object_id, organization_id, station_id, base_version, payload_hash,
    scope_hash, evidence_hash, plan_hash, intended_applier_id, reviewed_at
  ) VALUES (
    identifier, actor, 1, decision_value, request_value.action,
    request_value.object_type, request_value.object_id,
    request_value.organization_id, request_value.station_id,
    request_value.base_version, request_value.payload_hash,
    request_value.scope_hash, request_value.evidence_hash,
    request_value.plan_hash, request_value.intended_applier_id, occurred_at
  );
  UPDATE iam.change_requests SET status = CASE decision_value
    WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END
  WHERE request_id = identifier;
  result := admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    identifier::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED';
END
$$;

-- admin self-approval override: admin_rpc.apply_gateway_change_request
CREATE OR REPLACE FUNCTION admin_rpc.apply_gateway_change_request(
  identifier UUID, actor_value UUID, supplied_payload_hash CHAR(64),
  expected_action_value TEXT, expected_object_id_value TEXT,
  occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE gateway_value iot.gateways%ROWTYPE; DECLARE before_gateway JSONB;
DECLARE result_hash CHAR(64); DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF request_value.status = 'APPLIED' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status <> 'APPROVED' THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.intended_applier_id <> actor OR (request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor))
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF expected_action_value IS NOT NULL AND request_value.action <> expected_action_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  IF expected_object_id_value IS NOT NULL AND request_value.object_id <> expected_object_id_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_MISMATCH'; END IF;
  SELECT * INTO gateway_value FROM iot.gateways
  WHERE gateway_code = request_value.object_id FOR UPDATE;
  IF gateway_value.gateway_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF gateway_value.version <> request_value.base_version
     OR encode(public.digest(admin_rpc.gateway_json(gateway_value)::text, 'sha256'), 'hex')
       <> request_value.evidence_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_CHANGED'; END IF;
  before_gateway := admin_rpc.gateway_json(gateway_value);
  result_hash := encode(public.digest(jsonb_build_object(
    'request_id', identifier, 'gateway_id', gateway_value.gateway_id,
    'target_status', request_value.payload ->> 'target_status',
    'applied_by', actor
  )::text, 'sha256'), 'hex');
  UPDATE iam.change_requests SET status = 'APPLIED', applied_by = actor,
    applied_at = occurred_at, application_result_hash = result_hash,
    apply_result_ref = gateway_value.gateway_id::text
  WHERE request_id = identifier;
  UPDATE iot.gateways SET auth_status = request_value.payload ->> 'target_status'
  WHERE gateway_id = gateway_value.gateway_id RETURNING * INTO gateway_value;
  PERFORM iam.consume_applied_change_request(
    identifier, request_value.action, request_value.object_type,
    request_value.object_id, request_value.organization_id,
    request_value.station_id, request_value.base_version,
    request_value.payload_hash, request_value.scope_hash,
    request_value.evidence_hash, actor, result_hash
  );
  result := jsonb_build_object(
    'change_request', admin_rpc.change_request_json(identifier),
    'gateway', admin_rpc.gateway_json(gateway_value)
  );
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'gateway',
    gateway_value.gateway_id::text, before_gateway, admin_rpc.gateway_json(gateway_value));
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- admin self-approval override: admin_rpc.create_phase3_change_request
CREATE OR REPLACE FUNCTION admin_rpc.create_phase3_change_request(
  action_value TEXT, identifier TEXT, base_version_value BIGINT,
  payload_value JSONB, expires_at_value TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE checker UUID; DECLARE object_type_value TEXT;
DECLARE object_id_value TEXT; DECLARE organization_value UUID; DECLARE station_value UUID;
DECLARE object_hash_value CHAR(64); DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
DECLARE permission_value TEXT; DECLARE original_maker UUID;
BEGIN
  actor := iam.require_capability(action_value);
  IF action_value NOT IN ('inspection.finalize', 'batch.cancel')
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_UNSUPPORTED'; END IF;
  IF expires_at_value <= (command_value #>> '{audit_event,occurred_at}')::timestamptz
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRY_INVALID'; END IF;
  IF action_value = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = identifier FOR UPDATE;
    IF inspection_value.inspection_id IS NULL
      THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF inspection_value.version <> base_version_value
      THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF inspection_value.result_status <> 'PENDING'
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_FINALIZATION_STATE_INVALID'; END IF;
    IF payload_value - 'payload_hash' - 'target_status' <> '{}'::jsonb
       OR payload_value ->> 'payload_hash' <> inspection_value.payload_hash
       OR payload_value ->> 'target_status' NOT IN ('PASS', 'FAIL', 'INCONCLUSIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:INSPECTION_FINALIZATION_PAYLOAD_INVALID';
    END IF;
    SELECT station.organization_id, station.station_id
      INTO organization_value, station_value
    FROM iot.production_batches AS batch
    JOIN iot.stations AS station ON station.station_id = batch.station_id
    WHERE batch.batch_id = inspection_value.batch_id;
    object_type_value := 'inspection';
    object_id_value := inspection_value.inspection_id::text;
    original_maker := inspection_value.created_by;
    object_hash_value := encode(public.digest(
      admin_rpc.phase3_inspection_binding(inspection_value)::text, 'sha256'), 'hex');
    permission_value := 'inspection:finalize';
  ELSE
    SELECT * INTO batch_value FROM iot.production_batches
    WHERE batch_id::text = identifier OR batch_code = identifier
    ORDER BY (batch_code = identifier) DESC LIMIT 1 FOR UPDATE;
    IF batch_value.batch_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
    IF batch_value.version <> base_version_value
      THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
    IF batch_value.status <> 'ACTIVE'
      THEN RAISE EXCEPTION 'HUAI_REASON:BATCH_CANCEL_ACTIVE_REQUIRED'; END IF;
    IF payload_value - 'target_status' - 'reason' <> '{}'::jsonb
       OR payload_value ->> 'target_status' <> 'CANCELLED'
       OR btrim(coalesce(payload_value ->> 'reason', '')) = '' THEN
      RAISE EXCEPTION 'HUAI_REASON:BATCH_CANCEL_REASON_REQUIRED';
    END IF;
    SELECT organization_id, station_id INTO organization_value, station_value
    FROM iot.stations WHERE station_id = batch_value.station_id;
    object_type_value := 'batch'; object_id_value := batch_value.batch_code;
    object_hash_value := encode(public.digest(
      admin_rpc.phase3_batch_binding(batch_value)::text, 'sha256'), 'hex');
    permission_value := 'batch:cancel'; original_maker := NULL;
  END IF;
  IF NOT iam.capability_allows(organization_value, station_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;

  SELECT binding.user_id INTO checker
  FROM iam.user_roles AS binding
  JOIN iam.roles AS role ON role.role_id = binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id = role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id = mapping.permission_id
  JOIN iam.admin_users AS users ON users.user_id = binding.user_id
  WHERE binding.user_id <> actor
    AND (original_maker IS NULL OR binding.user_id <> original_maker)
    -- This set exactly matches the HTTP review/apply role gate. Domain makers
    -- such as INSPECTOR/STATION_OPERATOR must never be frozen as the checker.
    AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER')
    AND users.status = 'ACTIVE' AND users.mfa_status = 'ENROLLED'
    AND EXISTS (
      SELECT 1 FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id = binding.user_id
        AND credential.confirmed_at IS NOT NULL AND credential.revoked_at IS NULL
    )
    AND permission.permission_code = permission_value
    AND binding.valid_from <= now()
    AND (binding.valid_until IS NULL OR binding.valid_until > now())
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id = binding.user_id AND scope.organization_id = organization_value
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
    AND (
      role.role_code = 'PLATFORM_SUPER_ADMIN'
      OR NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id = binding.user_id AND any_scope.valid_from <= now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until > now()))
      OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
        WHERE scope.user_id = binding.user_id AND scope.station_id = station_value
          AND scope.valid_from <= now()
          AND (scope.valid_until IS NULL OR scope.valid_until > now()))
    )
  ORDER BY binding.user_id LIMIT 1;
  IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;

  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  payload_hash_value := encode(public.digest(payload_value::text, 'sha256'), 'hex');
  scope_hash_value := admin_rpc.phase3_scope_hash(organization_value, station_value);
  INSERT INTO iam.change_requests(
    action, object_type, object_id, organization_id, station_id, payload,
    payload_hash, base_version, scope_hash, evidence_hash, approval_policy,
    expires_at, created_by, intended_applier_id
  ) VALUES (
    action_value, object_type_value, object_id_value, organization_value, station_value,
    payload_value, payload_hash_value, base_version_value, scope_hash_value,
    object_hash_value, '{"required_approvals":1}'::jsonb, expires_at_value, actor, checker
  ) RETURNING * INTO request_value;
  result := admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    request_value.request_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- admin self-approval override: admin_rpc.review_phase3_change_request
CREATE OR REPLACE FUNCTION admin_rpc.review_phase3_change_request(
  identifier UUID, reviewer_value UUID, decision_value TEXT,
  supplied_payload_hash CHAR(64), occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF decision_value NOT IN ('APPROVE', 'REJECT')
    THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  IF request_value.status <> 'PENDING_REVIEW'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN'; END IF;
  IF request_value.intended_applier_id <> actor
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF request_value.action = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = request_value.object_id;
    IF inspection_value.created_by = actor AND NOT iam.admin_can_self_approve(actor)
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_MAKER_CHECKER_FORBIDDEN'; END IF;
  END IF;
  PERFORM admin_rpc.assert_phase3_change_binding(request_value);
  before_value := admin_rpc.change_request_json(identifier);
  INSERT INTO iam.change_request_reviews(
    request_id, reviewer_id, sequence_no, decision, action, object_type,
    object_id, organization_id, station_id, base_version, payload_hash,
    scope_hash, evidence_hash, plan_hash, intended_applier_id, reviewed_at
  ) VALUES (
    identifier, actor, 1, decision_value, request_value.action,
    request_value.object_type, request_value.object_id,
    request_value.organization_id, request_value.station_id, request_value.base_version,
    request_value.payload_hash, request_value.scope_hash, request_value.evidence_hash,
    request_value.plan_hash, request_value.intended_applier_id, occurred_at
  );
  UPDATE iam.change_requests SET status = CASE decision_value
    WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END WHERE request_id = identifier;
  result := admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'change_request',
    identifier::text, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED';
END
$$;

-- admin self-approval override: admin_rpc.apply_phase3_change_request
CREATE OR REPLACE FUNCTION admin_rpc.apply_phase3_change_request(
  identifier UUID, actor_value UUID, supplied_payload_hash CHAR(64),
  expected_action_value TEXT, expected_object_id_value TEXT,
  occurred_at TIMESTAMPTZ, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE inspection_value iot.inspection_records%ROWTYPE;
DECLARE batch_value iot.production_batches%ROWTYPE; DECLARE before_value JSONB;
DECLARE result_hash CHAR(64); DECLARE result JSONB; DECLARE cached JSONB;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id = identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  actor := iam.require_capability(request_value.action);
  IF actor <> actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF request_value.status = 'APPLIED'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status <> 'APPROVED'
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.expires_at <= occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.intended_applier_id <> actor OR (request_value.created_by = actor AND NOT iam.admin_can_self_approve(actor))
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash <> supplied_payload_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF request_value.action <> expected_action_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ACTION_MISMATCH'; END IF;
  IF request_value.object_id <> expected_object_id_value
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_OBJECT_MISMATCH'; END IF;
  IF NOT EXISTS (SELECT 1 FROM iam.change_request_reviews AS review
    WHERE review.request_id = identifier AND review.reviewer_id = actor
      AND review.decision = 'APPROVE' AND review.action = request_value.action
      AND review.object_type = request_value.object_type
      AND review.object_id = request_value.object_id
      AND review.payload_hash = request_value.payload_hash
      AND review.scope_hash = request_value.scope_hash
      AND review.evidence_hash = request_value.evidence_hash
      AND review.intended_applier_id = actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED';
  END IF;
  PERFORM admin_rpc.assert_phase3_change_binding(request_value);

  IF request_value.action = 'inspection.finalize' THEN
    SELECT * INTO inspection_value FROM iot.inspection_records
    WHERE inspection_id::text = request_value.object_id FOR UPDATE;
    IF inspection_value.created_by = actor AND NOT iam.admin_can_self_approve(actor)
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_MAKER_CHECKER_FORBIDDEN'; END IF;
    IF inspection_value.result_payload IS NULL OR inspection_value.result_payload = '{}'::jsonb
      THEN RAISE EXCEPTION 'HUAI_REASON:INSPECTION_RESULT_REQUIRED'; END IF;
    IF EXISTS (SELECT 1 FROM iot.inspection_assets
      WHERE inspection_id = inspection_value.inspection_id
        AND storage_status <> 'CLEARED') THEN
      RAISE EXCEPTION 'HUAI_REASON:INSPECTION_ATTACHMENT_QUARANTINED';
    END IF;
    before_value := admin_rpc.inspection_json(inspection_value);
    result_hash := encode(public.digest(jsonb_build_object(
      'request_id', identifier, 'inspection_id', inspection_value.inspection_id,
      'target_status', request_value.payload ->> 'target_status', 'applied_by', actor
    )::text, 'sha256'), 'hex');
    UPDATE iam.change_requests SET status = 'APPLIED', applied_by = actor,
      applied_at = occurred_at, application_result_hash = result_hash,
      apply_result_ref = inspection_value.inspection_id::text
    WHERE request_id = identifier;
    UPDATE iot.inspection_records SET
      result_status = request_value.payload ->> 'target_status',
      result = result_payload::text, reported_at = occurred_at,
      finalized_by = actor, finalization_change_request_id = identifier
    WHERE inspection_id = inspection_value.inspection_id RETURNING * INTO inspection_value;
    PERFORM iam.consume_applied_change_request(
      identifier, request_value.action, request_value.object_type, request_value.object_id,
      request_value.organization_id, request_value.station_id, request_value.base_version,
      request_value.payload_hash, request_value.scope_hash, request_value.evidence_hash,
      actor, result_hash
    );
    result := jsonb_build_object(
      'change_request', admin_rpc.change_request_json(identifier),
      'inspection', admin_rpc.inspection_json(inspection_value)
    );
    PERFORM admin_rpc.write_success_audit(actor, command_value, 'inspection_record',
      inspection_value.inspection_id::text, before_value,
      admin_rpc.inspection_json(inspection_value));
  ELSE
    SELECT * INTO batch_value FROM iot.production_batches
    WHERE batch_code = request_value.object_id FOR UPDATE;
    before_value := admin_rpc.batch_json(batch_value);
    result_hash := encode(public.digest(jsonb_build_object(
      'request_id', identifier, 'batch_id', batch_value.batch_id,
      'target_status', 'CANCELLED', 'reason', request_value.payload ->> 'reason',
      'applied_by', actor
    )::text, 'sha256'), 'hex');
    UPDATE iam.change_requests SET status = 'APPLIED', applied_by = actor,
      applied_at = occurred_at, application_result_hash = result_hash,
      apply_result_ref = batch_value.batch_id::text WHERE request_id = identifier;
    UPDATE iot.production_batches SET status = 'CANCELLED'
    WHERE batch_id = batch_value.batch_id RETURNING * INTO batch_value;
    PERFORM iam.consume_applied_change_request(
      identifier, request_value.action, request_value.object_type, request_value.object_id,
      request_value.organization_id, request_value.station_id, request_value.base_version,
      request_value.payload_hash, request_value.scope_hash, request_value.evidence_hash,
      actor, result_hash
    );
    result := jsonb_build_object(
      'change_request', admin_rpc.change_request_json(identifier),
      'batch', admin_rpc.batch_json(batch_value)
    );
    PERFORM admin_rpc.write_success_audit(actor, command_value, 'production_batch',
      batch_value.batch_id::text, before_value, admin_rpc.batch_json(batch_value));
  END IF;
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- admin self-approval override: admin_rpc.phase4_select_checker
CREATE OR REPLACE FUNCTION admin_rpc.phase4_select_checker(
  maker UUID, organization_value UUID, station_value UUID, permission_value TEXT
) RETURNS UUID LANGUAGE plpgsql STABLE SET search_path = pg_catalog, iam AS $$
DECLARE checker UUID;
BEGIN
  IF iam.admin_can_self_approve(maker) THEN RETURN maker; END IF;
  SELECT users.user_id INTO checker
  FROM iam.admin_users AS users
  JOIN iam.user_roles AS binding ON binding.user_id=users.user_id
  JOIN iam.roles AS role ON role.role_id=binding.role_id
  JOIN iam.role_permissions AS mapping ON mapping.role_id=role.role_id
  JOIN iam.permissions AS permission ON permission.permission_id=mapping.permission_id
  WHERE users.user_id<>maker AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
    AND EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
      WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
        AND credential.revoked_at IS NULL)
    AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())
    AND role.status='ACTIVE' AND role.role_code IN ('REVIEWER','PLATFORM_SUPER_ADMIN','CONTROL_OPERATOR')
    AND permission.permission_code=permission_value
    AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
      EXISTS (SELECT 1 FROM iam.user_organization_scopes AS scope
        WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
          AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now()))
      AND (NOT EXISTS (SELECT 1 FROM iam.user_station_scopes AS any_scope
        WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=now()
          AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
        OR EXISTS (SELECT 1 FROM iam.user_station_scopes AS scope
          WHERE scope.user_id=users.user_id AND scope.station_id=station_value
            AND scope.valid_from<=now() AND (scope.valid_until IS NULL OR scope.valid_until>now())))
    ))
  ORDER BY CASE role.role_code WHEN 'REVIEWER' THEN 0 WHEN 'CONTROL_OPERATOR' THEN 1 ELSE 2 END,
    users.user_id LIMIT 1;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  RETURN checker;
END
$$;

-- admin self-approval override: admin_rpc.phase4_approve_review_request
CREATE OR REPLACE FUNCTION admin_rpc.phase4_approve_review_request(
  identifier UUID, checker UUID, occurred_at TIMESTAMPTZ, comment_value TEXT DEFAULT NULL
) RETURNS iam.change_requests LANGUAGE plpgsql SET search_path = pg_catalog, iam AS $$
DECLARE request_value iam.change_requests%ROWTYPE;
BEGIN
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.status='APPLIED' OR EXISTS (SELECT 1 FROM iam.change_request_applications
    WHERE request_id=identifier) THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED';
  END IF;
  IF request_value.status<>'PENDING_REVIEW' THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT';
  END IF;
  IF request_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_EXPIRED'; END IF;
  IF request_value.created_by=checker AND NOT iam.admin_can_self_approve(checker) THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN';
  END IF;
  IF request_value.intended_applier_id<>checker THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED';
  END IF;
  INSERT INTO iam.change_request_reviews(
    request_id,reviewer_id,sequence_no,decision,action,object_type,object_id,
    organization_id,station_id,base_version,payload_hash,scope_hash,evidence_hash,
    plan_hash,intended_applier_id,comment,reviewed_at
  ) VALUES (identifier,checker,1,'APPROVE',request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,request_value.plan_hash,request_value.intended_applier_id,
    comment_value,occurred_at);
  UPDATE iam.change_requests SET status='APPROVED' WHERE request_id=identifier
    RETURNING * INTO request_value;
  RETURN request_value;
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED';
END
$$;

-- admin self-approval override: admin_rpc.review_phase4_advice
CREATE OR REPLACE FUNCTION admin_rpc.review_phase4_advice(
  identifier TEXT, expected_version BIGINT, decision_value TEXT, reviewer_value UUID,
  supplied_evidence_hash CHAR(64), comment_value TEXT, occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE advice_value iot.decision_advice%ROWTYPE;
DECLARE station_value iot.stations%ROWTYPE; DECLARE generated_request_id UUID;
DECLARE actual_hash CHAR(64); DECLARE payload_value JSONB; DECLARE payload_hash_value CHAR(64);
DECLARE scope_hash_value CHAR(64); DECLARE result_hash_value CHAR(64);
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('advice.review');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),
    (command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO advice_value FROM iot.decision_advice WHERE advice_id=identifier FOR UPDATE;
  IF advice_value.advice_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF advice_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF advice_value.review_status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:ADVICE_STATE_CONFLICT'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN RAISE EXCEPTION 'HUAI_REASON:ADVICE_DECISION_INVALID'; END IF;
  IF advice_value.generated_by_user_id IS NULL OR (advice_value.generated_by_user_id=actor AND NOT iam.admin_can_self_approve(actor)) THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_SELF_REVIEW_FORBIDDEN';
  END IF;
  IF occurred_at<advice_value.generated_at THEN RAISE EXCEPTION 'HUAI_REASON:ADVICE_REVIEW_TIME_INVALID'; END IF;
  IF advice_value.valid_until IS NOT NULL AND advice_value.valid_until<=occurred_at THEN
    RAISE EXCEPTION 'HUAI_REASON:ADVICE_EXPIRED';
  END IF;
  actual_hash:=iot.compute_decision_evidence_set_hash(identifier);
  IF supplied_evidence_hash<>actual_hash THEN RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SET_HASH_MISMATCH'; END IF;
  IF decision_value='APPROVED' THEN PERFORM admin_rpc.assert_phase4_advice_evidence(identifier,occurred_at); END IF;
  SELECT * INTO station_value FROM iot.stations WHERE station_id=advice_value.station_id;
  before_value:=admin_rpc.phase4_advice_json(advice_value);
  payload_value:=jsonb_build_object('advice_id',identifier,'decision',decision_value,
    'comment',comment_value,'reviewer_user_id',actor);
  payload_hash_value:=iot.compute_advice_review_payload_hash(identifier,decision_value,comment_value,actor);
  scope_hash_value:=iot.compute_advice_review_scope_hash(station_value.organization_id,advice_value.station_id);
  result_hash_value:=iot.compute_advice_review_result_hash(identifier,decision_value,actual_hash,actor);
  generated_request_id:=gen_random_uuid();
  INSERT INTO iam.change_requests(request_id,action,object_type,object_id,organization_id,station_id,
    payload,payload_hash,base_version,scope_hash,evidence_hash,approval_policy,status,expires_at,
    created_by,intended_applier_id,created_at)
  VALUES(generated_request_id,'advice:review','decision_advice',identifier,station_value.organization_id,
    advice_value.station_id,payload_value,payload_hash_value,expected_version,scope_hash_value,
    actual_hash,jsonb_build_object('required_approvals',1),'DRAFT',
    least(advice_value.valid_until,occurred_at+interval '1 hour'),advice_value.generated_by_user_id,
    actor,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=advice_value.generated_by_user_id,
    submitted_at=occurred_at WHERE iam.change_requests.request_id=generated_request_id;
  PERFORM admin_rpc.phase4_approve_review_request(generated_request_id,actor,occurred_at,comment_value);
  INSERT INTO iot.advice_reviews(advice_id,reviewer,decision,comment,reviewed_at,
    reviewer_user_id,change_request_id)
  VALUES(identifier,actor::text,decision_value,comment_value,occurred_at,actor,generated_request_id);
  PERFORM admin_rpc.phase4_mark_review_applied(generated_request_id,actor,occurred_at,result_hash_value,identifier);
  UPDATE iot.decision_advice SET review_status=decision_value,evidence_set_hash=actual_hash
    WHERE advice_id=identifier RETURNING * INTO advice_value;
  result:=admin_rpc.phase4_advice_json(advice_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'decision_advice',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

-- admin self-approval override: admin_rpc.review_feeding_plan
CREATE OR REPLACE FUNCTION admin_rpc.review_feeding_plan(
  identifier TEXT, expected_version BIGINT, review_identifier TEXT, decision_value TEXT,
  reviewer_value UUID, supplied_evidence_hash CHAR(64), comment_value TEXT,
  occurred_at TIMESTAMPTZ, command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE plan_value iot.feeding_plans%ROWTYPE;
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE calibration_value iot.sensor_calibrations%ROWTYPE;
DECLARE target_request_id UUID; DECLARE legacy_hash CHAR(64); DECLARE result_hash_value CHAR(64);
DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('feeding.plan.review');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO plan_value FROM iot.feeding_plans WHERE plan_id=identifier FOR UPDATE;
  IF plan_value.plan_id IS NULL OR plan_value.phase4_evidence_set_hash IS NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF plan_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF review_identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    OR plan_value.phase4_review_request_id::text<>review_identifier THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_SCOPE_MISMATCH'; END IF;
  target_request_id:=review_identifier::uuid;
  IF EXISTS (SELECT 1 FROM iam.change_request_applications AS application
      WHERE application.request_id=target_request_id)
    OR plan_value.phase4_review_request_consumed_at IS NOT NULL THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_ALREADY_CONSUMED'; END IF;
  IF plan_value.status<>'PENDING_REVIEW' THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_STATE_CONFLICT'; END IF;
  IF decision_value NOT IN ('APPROVED','REJECTED') THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_DECISION_INVALID'; END IF;
  IF (actor=plan_value.created_by_user_id OR actor=plan_value.submitted_by_user_id)
    AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SELF_REVIEW_FORBIDDEN'; END IF;
  IF plan_value.phase4_evidence_set_hash<>supplied_evidence_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:EVIDENCE_SET_HASH_MISMATCH'; END IF;
  SELECT * INTO request_value FROM admin_rpc.phase4_approve_review_request(
    target_request_id,actor,occurred_at,comment_value);
  IF request_value.action<>'feeding:review' OR request_value.object_type<>'feeding_plan'
    OR request_value.object_id<>identifier OR request_value.base_version<>expected_version-1
    OR request_value.evidence_hash<>supplied_evidence_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_REVIEW_REQUEST_SCOPE_MISMATCH'; END IF;
  IF decision_value='APPROVED' THEN
    IF plan_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:FEEDING_PLAN_EXPIRED'; END IF;
    PERFORM admin_rpc.assert_phase4_plan_evidence(identifier,occurred_at);
    IF NOT EXISTS (SELECT 1 FROM iot.production_batches AS batch JOIN iot.stations AS station
      ON station.station_id=batch.station_id WHERE batch.batch_id=plan_value.batch_id
      AND batch.status='ACTIVE' AND station.status='ACTIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:FEEDING_ACTIVE_SCOPE_REQUIRED'; END IF;
  END IF;
  SELECT calibration.* INTO calibration_value FROM iot.feeding_evidence_snapshots AS snapshot
    JOIN iot.sensor_calibrations AS calibration ON calibration.calibration_id=snapshot.calibration_id
    WHERE snapshot.plan_id=identifier AND snapshot.evidence_type='CALIBRATION';
  legacy_hash:=iot.compute_feeding_evidence_set_hash(identifier);
  result_hash_value:=encode(public.digest(jsonb_build_object('request_id',target_request_id,
    'plan_id',identifier,'review_status',decision_value,'evidence_set_hash',supplied_evidence_hash,
    'reviewer_user_id',actor)::text,'sha256'),'hex');
  PERFORM admin_rpc.phase4_mark_review_applied(target_request_id,actor,occurred_at,result_hash_value,identifier);
  before_value:=admin_rpc.phase4_feeding_plan_json(plan_value);
  UPDATE iot.feeding_plans SET status=decision_value,approved_by=actor::text,
    approved_at=occurred_at,
    review_change_request_id=target_request_id,evidence_set_hash=legacy_hash,
    reviewed_by_user_id=actor,reviewed_at=occurred_at,review_comment=comment_value,
    phase4_review_request_consumed_at=occurred_at
  WHERE plan_id=identifier RETURNING * INTO plan_value;
  PERFORM iam.consume_applied_change_request(target_request_id,request_value.action,
    request_value.object_type,request_value.object_id,request_value.organization_id,
    request_value.station_id,request_value.base_version,request_value.payload_hash,
    request_value.scope_hash,request_value.evidence_hash,actor,result_hash_value);
  result:=admin_rpc.phase4_feeding_plan_json(plan_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeding_plan',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

-- admin self-approval override: admin_rpc.release_feeding_safety_lock
CREATE OR REPLACE FUNCTION admin_rpc.release_feeding_safety_lock(
  identifier TEXT, expected_version BIGINT, request_identifier TEXT,
  supplied_request_hash CHAR(64), reviewer_value UUID, occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE safety_value iot.feeder_safety_states%ROWTYPE;
DECLARE request_value iam.change_requests%ROWTYPE; DECLARE target_request_id UUID;
DECLARE result_hash_value CHAR(64); DECLARE cached JSONB; DECLARE result JSONB; DECLARE before_value JSONB;
BEGIN
  actor:=iam.require_capability('feeding.safety_lock.release');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  IF identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    OR request_identifier !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH'; END IF;
  target_request_id:=request_identifier::uuid;
  SELECT * INTO safety_value FROM iot.feeder_safety_states
    WHERE safety_state_id=identifier::uuid FOR UPDATE;
  IF safety_value.safety_state_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF safety_value.version<>expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF safety_value.phase4_release_request_id<>target_request_id THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH'; END IF;
  IF safety_value.release_request_consumed_at IS NOT NULL OR EXISTS (
    SELECT 1 FROM iam.change_request_applications AS application
      WHERE application.request_id=target_request_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_ALREADY_CONSUMED'; END IF;
  IF actor=safety_value.release_requested_by AND NOT iam.admin_can_self_approve(actor) THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SELF_REVIEW_FORBIDDEN'; END IF;
  IF supplied_request_hash<>safety_value.release_request_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_HASH_MISMATCH'; END IF;
  SELECT * INTO request_value FROM admin_rpc.phase4_approve_review_request(
    target_request_id,actor,occurred_at,'release local preparation lock');
  IF request_value.action<>'feeding:safety_release' OR request_value.object_type<>'feeder_safety_state'
    OR request_value.object_id<>identifier THEN
    RAISE EXCEPTION 'HUAI_REASON:FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH'; END IF;
  result_hash_value:=encode(public.digest(jsonb_build_object('safety_state_id',safety_value.safety_state_id,
    'state','RELEASED','released_by',actor,'released_at',occurred_at)::text,'sha256'),'hex');
  PERFORM admin_rpc.phase4_mark_review_applied(target_request_id,actor,occurred_at,result_hash_value,identifier);
  before_value:=admin_rpc.feeding_safety_lock_json(safety_value);
  UPDATE iot.feeder_safety_states SET state='RELEASED',released_by=actor,released_at=occurred_at,
    release_change_request_id=target_request_id,release_request_consumed_at=occurred_at
  WHERE safety_state_id=safety_value.safety_state_id RETURNING * INTO safety_value;
  result:=admin_rpc.feeding_safety_lock_json(safety_value);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'feeder_safety_state',identifier,before_value,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END
$$;

-- admin self-approval override: admin_rpc.create_user_role_change_request
CREATE OR REPLACE FUNCTION admin_rpc.create_user_role_change_request(
  identifier UUID,role_code_value TEXT,organization_ids UUID[],station_ids UUID[],
  valid_until_value TIMESTAMPTZ,reason_value TEXT,base_version_value BIGINT,
  expires_at_value TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE checker UUID; DECLARE target iam.admin_users%ROWTYPE;
DECLARE payload_value JSONB; DECLARE scope_value JSONB; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE normalized_orgs UUID[]; DECLARE normalized_stations UUID[];
BEGIN
  actor:=iam.require_capability('iam.role.assign');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') INTO normalized_orgs FROM unnest(organization_ids) value;
  SELECT coalesce(array_agg(DISTINCT value ORDER BY value),'{}') INTO normalized_stations FROM unnest(station_ids) value;
  IF normalized_orgs<>organization_ids OR normalized_stations<>station_ids OR btrim(reason_value)=''
    OR length(reason_value)>1024 OR expires_at_value<=now() THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
  SELECT * INTO target FROM iam.admin_users WHERE user_id=identifier FOR UPDATE;
  IF target.user_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor=identifier THEN RAISE EXCEPTION 'HUAI_REASON:USER_SELF_ELEVATION_FORBIDDEN'; END IF;
  IF target.version<>base_version_value THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF NOT iam.iam_actor_can_manage(actor,identifier,now())
    OR NOT iam.iam_actor_can_delegate(actor,role_code_value,organization_ids,station_ids,
      valid_until_value,now()) THEN RAISE EXCEPTION 'HUAI_REASON:DELEGATION_FORBIDDEN'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.roles WHERE role_code=role_code_value AND status='ACTIVE' AND is_system)
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  IF EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role ON role.role_id=binding.role_id
    WHERE binding.user_id=identifier AND role.role_code=role_code_value
      AND binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now()))
    THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_BINDING_EXISTS'; END IF;
  SELECT users.user_id INTO checker FROM iam.admin_users users WHERE users.user_id<>actor
    AND iam.iam_actor_can_manage(users.user_id,identifier,now())
    AND iam.iam_actor_can_delegate(users.user_id,role_code_value,organization_ids,station_ids,
      valid_until_value,now()) ORDER BY users.user_id LIMIT 1;
  IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  payload_value:=jsonb_build_object('role_code',role_code_value,'organization_ids',organization_ids,
    'station_ids',station_ids,'valid_until',valid_until_value,'reason',btrim(reason_value));
  scope_value:=jsonb_build_object('organization_ids',organization_ids,'station_ids',station_ids);
  INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,payload,payload_hash,
    base_version,scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
  VALUES('iam.role.assign','admin_user',identifier::text,organization_ids[1],payload_value,
    encode(public.digest(payload_value::text,'sha256'),'hex'),base_version_value,
    encode(public.digest(scope_value::text,'sha256'),'hex'),
    encode(public.digest(admin_rpc.iam_user_snapshot(identifier)::text,'sha256'),'hex'),
    '{"required_approvals":1}'::jsonb,expires_at_value,actor,checker) RETURNING * INTO request_value;
  result:=admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',request_value.request_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

-- admin self-approval override: admin_rpc.review_user_role_change_request
CREATE OR REPLACE FUNCTION admin_rpc.review_user_role_change_request(
  identifier UUID,reviewer_value UUID,decision_value TEXT,supplied_payload_hash CHAR(64),
  occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE result JSONB;
BEGIN actor:=iam.require_capability('iam.role.assign');
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor<>reviewer_value OR (actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) OR actor<>request_value.intended_applier_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVE','REJECT') OR request_value.status<>'PENDING_REVIEW'
    OR request_value.expires_at<=occurred_at THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.payload_hash<>supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(identifier,actor,1,decision_value,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,request_value.plan_hash,request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=CASE decision_value WHEN 'APPROVE' THEN 'APPROVED' ELSE 'REJECTED' END
    WHERE request_id=identifier;
  result:=admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',identifier::text,NULL,result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED'; END $$;

-- admin self-approval override: admin_rpc.apply_user_role_change_request
CREATE OR REPLACE FUNCTION admin_rpc.apply_user_role_change_request(
  identifier UUID,actor_value UUID,supplied_payload_hash CHAR(64),occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE; DECLARE role_id_value UUID;
DECLARE orgs UUID[]; DECLARE stations UUID[]; DECLARE valid_until_value TIMESTAMPTZ;
DECLARE result JSONB; DECLARE result_hash CHAR(64); DECLARE cached JSONB;
BEGIN actor:=iam.require_capability('iam.role.assign');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.status='APPLIED' OR EXISTS(SELECT 1 FROM iam.change_request_applications
    WHERE request_id=identifier) THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF actor<>actor_value OR (actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) OR actor<>request_value.intended_applier_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF request_value.payload_hash<>supplied_payload_hash THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.change_request_reviews review WHERE review.request_id=identifier
    AND review.reviewer_id=actor AND review.decision='APPROVE' AND review.payload_hash=request_value.payload_hash
    AND review.scope_hash=request_value.scope_hash AND review.evidence_hash=request_value.evidence_hash
    AND review.base_version=request_value.base_version AND review.intended_applier_id=actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
  PERFORM admin_rpc.assert_iam_role_request(request_value,occurred_at);
  orgs:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'organization_ids') value ORDER BY value::uuid);
  stations:=ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(request_value.payload->'station_ids') value ORDER BY value::uuid);
  valid_until_value:=nullif(request_value.payload->>'valid_until','')::timestamptz;
  SELECT role_id INTO role_id_value FROM iam.roles WHERE role_code=request_value.payload->>'role_code'
    AND status='ACTIVE' AND is_system;
  IF role_id_value IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_INVALID'; END IF;
  INSERT INTO iam.user_roles(user_id,role_id,valid_from,valid_until,granted_by,change_request_id)
    VALUES(request_value.object_id::uuid,role_id_value,occurred_at,valid_until_value,
      request_value.created_by,identifier);
  INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,valid_until,granted_by,change_request_id)
    SELECT request_value.object_id::uuid,value,occurred_at,valid_until_value,request_value.created_by,identifier
    FROM unnest(orgs) value;
  INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until,granted_by,change_request_id)
    SELECT request_value.object_id::uuid,value,occurred_at,valid_until_value,request_value.created_by,identifier
    FROM unnest(stations) value;
  UPDATE iam.admin_users SET updated_at=updated_at WHERE user_id=request_value.object_id::uuid;
  PERFORM admin_rpc.revoke_user_sessions(request_value.object_id::uuid,occurred_at);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.managed_user_json(request_value.object_id::uuid));
  result_hash:=encode(public.digest(result::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash,apply_result_ref=request_value.object_id WHERE request_id=identifier;
  PERFORM iam.consume_applied_change_request(identifier,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,actor,result_hash);
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'user',admin_rpc.managed_user_json(request_value.object_id::uuid));
  PERFORM admin_rpc.write_success_audit(actor,command_value,'admin_user',request_value.object_id,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

-- admin self-approval override: admin_rpc.create_calibration_change_request
CREATE OR REPLACE FUNCTION admin_rpc.create_calibration_change_request(
  sensor_identifier TEXT,base_version_value BIGINT,payload_value JSONB,
  expires_at_value TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE sensor_value iot.sensors%ROWTYPE; DECLARE station_value iot.stations%ROWTYPE;
DECLARE checker UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE head_version INTEGER; DECLARE head_hash CHAR(64); DECLARE snapshot JSONB;
DECLARE cached JSONB; DECLARE result JSONB; DECLARE calibrated_at_value TIMESTAMPTZ;
DECLARE valid_from_value TIMESTAMPTZ; DECLARE due_at_value TIMESTAMPTZ;
BEGIN
  actor:=iam.require_capability('sensor.calibrate');
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),
    (command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT sensor.* INTO sensor_value FROM iot.sensors sensor
    WHERE sensor.sensor_id::text=sensor_identifier OR sensor.sensor_code=sensor_identifier FOR UPDATE;
  IF sensor_value.sensor_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT station.* INTO station_value FROM iot.gateways gateway JOIN iot.stations station
    ON station.station_id=gateway.station_id WHERE gateway.gateway_id=sensor_value.gateway_id;
  IF station_value.station_id IS NULL OR NOT iam.capability_allows(
      station_value.organization_id,station_value.station_id)
    THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  IF NOT admin_rpc.calibration_actor_is_current(actor,station_value.organization_id,
      station_value.station_id,ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN']) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_ACTOR_AUTHORIZATION_CHANGED'; END IF;
  IF base_version_value<>sensor_value.version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  IF expires_at_value<=transaction_timestamp() OR jsonb_typeof(payload_value)<>'object'
    OR NOT (payload_value ?& ARRAY['version_label','parameters','calibrated_by','calibrated_at',
      'valid_from','due_at','source_type','calibration_purpose','quality_status','evidence_hash'])
    THEN RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_INVALID'; END IF;
  calibrated_at_value:=(payload_value->>'calibrated_at')::timestamptz;
  valid_from_value:=(payload_value->>'valid_from')::timestamptz;
  due_at_value:=(payload_value->>'due_at')::timestamptz;
  IF btrim(coalesce(payload_value->>'version_label',''))='' OR length(payload_value->>'version_label')>64
    OR btrim(coalesce(payload_value->>'calibrated_by',''))=''
    OR jsonb_typeof(payload_value->'parameters')<>'object'
    OR payload_value->>'source_type' NOT IN ('LAB','MANUAL')
    OR payload_value->>'quality_status'<>'VERIFIED'
    OR payload_value->>'calibration_purpose' NOT IN ('SENSOR_MEASUREMENT','FEEDER_DURATION_TO_KG')
    OR payload_value->>'evidence_hash' !~ '^[0-9a-f]{64}$'
    OR calibrated_at_value>valid_from_value OR valid_from_value>=due_at_value
    OR due_at_value<=transaction_timestamp() THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_INVALID'; END IF;
  IF sensor_value.status NOT IN ('INACTIVE','CALIBRATION_DUE','FAULT')
    OR NOT EXISTS(SELECT 1 FROM iot.metric_definitions metric
      WHERE metric.code=sensor_value.metric_code AND metric.registry_status='ACTIVE'
        AND station_value.station_type=ANY(metric.allowed_station_types)) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_SENSOR_STATE_CHANGED'; END IF;
  IF payload_value->>'calibration_purpose'='FEEDER_DURATION_TO_KG' AND (
    jsonb_typeof(payload_value->'parameters'->'kg_per_second')<>'number'
    OR (payload_value#>>'{parameters,kg_per_second}')::numeric<=0) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_PARAMETERS_INVALID'; END IF;
  SELECT coalesce(max(version_no),0) INTO head_version FROM iot.sensor_calibrations
    WHERE sensor_id=sensor_value.sensor_id;
  head_hash:=admin_rpc.calibration_head_hash(sensor_value.sensor_id);
  SELECT users.user_id INTO checker FROM iam.admin_users users
    WHERE users.user_id<>actor AND admin_rpc.calibration_actor_is_current(users.user_id,
      station_value.organization_id,station_value.station_id,
      ARRAY['REVIEWER','ORG_ADMIN','PLATFORM_SUPER_ADMIN'])
    ORDER BY CASE WHEN EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
      ON role.role_id=binding.role_id WHERE binding.user_id=users.user_id
        AND role.role_code='REVIEWER' AND binding.valid_from<=transaction_timestamp()
        AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())) THEN 0 ELSE 1 END,
      users.user_id LIMIT 1;
  IF iam.admin_can_self_approve(actor) THEN checker:=actor; END IF;
  IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
  snapshot:=admin_rpc.calibration_snapshot_json(sensor_value.sensor_id,head_version+1,
    btrim(payload_value->>'version_label'),payload_value->'parameters',
    btrim(payload_value->>'calibrated_by'),calibrated_at_value,valid_from_value,due_at_value,
    payload_value->>'source_type',payload_value->>'calibration_purpose','VERIFIED',
    (payload_value->>'evidence_hash')::char(64));
  INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,station_id,
    payload,payload_hash,base_version,scope_hash,evidence_hash,plan_hash,approval_policy,
    expires_at,created_by,intended_applier_id)
  VALUES('sensor.calibrate','sensor',sensor_value.sensor_code,station_value.organization_id,
    station_value.station_id,snapshot,encode(public.digest(snapshot::text,'sha256'),'hex'),
    sensor_value.version,encode(public.digest(jsonb_build_object('organization_id',
      station_value.organization_id,'station_id',station_value.station_id,
      'sensor_id',sensor_value.sensor_id)::text,'sha256'),'hex'),
    encode(public.digest(jsonb_build_object('sensor_id',sensor_value.sensor_id,
      'gateway_id',sensor_value.gateway_id,'metric_code',sensor_value.metric_code,
      'status',sensor_value.status,'version',sensor_value.version)::text,'sha256'),'hex'),
    head_hash,'{"required_approvals":1}',expires_at_value,actor,checker)
  RETURNING * INTO request_value;
  INSERT INTO iot.sensor_calibration_candidates(request_id,sensor_id,organization_id,station_id,
    base_sensor_version,base_calibration_version,base_calibration_hash,proposed_version_no,
    version_label,parameters,calibrated_by,calibrated_at,valid_from,due_at,source_type,
    calibration_purpose,quality_status,evidence_hash,snapshot_hash,intended_checker_id,
    created_by,created_at)
  VALUES(request_value.request_id,sensor_value.sensor_id,station_value.organization_id,
    station_value.station_id,sensor_value.version,head_version,head_hash,head_version+1,
    btrim(payload_value->>'version_label'),payload_value->'parameters',
    btrim(payload_value->>'calibrated_by'),calibrated_at_value,valid_from_value,due_at_value,
    payload_value->>'source_type',payload_value->>'calibration_purpose','VERIFIED',
    (payload_value->>'evidence_hash')::char(64),request_value.payload_hash,checker,actor,now());
  result:=admin_rpc.change_request_json(request_value.request_id);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',
    request_value.request_id::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN invalid_text_representation OR datetime_field_overflow THEN
  RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_INVALID';
END $$;

-- admin self-approval override: admin_rpc.review_calibration_change_request
CREATE OR REPLACE FUNCTION admin_rpc.review_calibration_change_request(
  identifier UUID,reviewer_value UUID,decision_value TEXT,supplied_payload_hash CHAR(64),
  occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE candidate iot.sensor_calibration_candidates%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN actor:=iam.require_capability('sensor.calibrate');
  IF actor<>reviewer_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  candidate:=admin_rpc.assert_calibration_request(request_value,occurred_at);
  IF (actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor)) OR actor<>candidate.intended_checker_id
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF decision_value NOT IN ('APPROVE','REJECT') OR request_value.status<>'PENDING_REVIEW'
    OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF request_value.payload_hash<>supplied_payload_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,action,
    object_type,object_id,organization_id,station_id,base_version,payload_hash,scope_hash,
    evidence_hash,plan_hash,intended_applier_id,reviewed_at)
  VALUES(identifier,actor,1,decision_value,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,request_value.plan_hash,request_value.intended_applier_id,occurred_at);
  UPDATE iam.change_requests SET status=CASE decision_value WHEN 'APPROVE' THEN 'APPROVED'
    ELSE 'REJECTED' END WHERE request_id=identifier;
  result:=admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',identifier::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
EXCEPTION WHEN unique_violation THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_REVIEW_ALREADY_RECORDED'; END $$;

-- admin self-approval override: admin_rpc.apply_calibration_change_request
CREATE OR REPLACE FUNCTION admin_rpc.apply_calibration_change_request(
  identifier UUID,actor_value UUID,supplied_payload_hash CHAR(64),occurred_at TIMESTAMPTZ,
  command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE candidate iot.sensor_calibration_candidates%ROWTYPE; DECLARE calibration_id_value UUID:=gen_random_uuid();
DECLARE calibration_value iot.sensor_calibrations%ROWTYPE; DECLARE result JSONB;
DECLARE result_hash CHAR(64); DECLARE cached JSONB;
BEGIN actor:=iam.require_capability('sensor.calibrate');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF request_value.status='APPLIED' OR EXISTS(SELECT 1 FROM iam.change_request_applications
    WHERE request_id=identifier) THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_ALREADY_APPLIED'; END IF;
  IF request_value.status<>'APPROVED' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  candidate:=admin_rpc.assert_calibration_request(request_value,occurred_at);
  IF actor<>candidate.intended_checker_id OR (actor=request_value.created_by AND NOT iam.admin_can_self_approve(actor))
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED'; END IF;
  IF supplied_payload_hash<>request_value.payload_hash
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_HASH_MISMATCH'; END IF;
  IF NOT EXISTS(SELECT 1 FROM iam.change_request_reviews review WHERE review.request_id=identifier
    AND review.reviewer_id=actor AND review.decision='APPROVE'
    AND review.payload_hash=request_value.payload_hash AND review.scope_hash=request_value.scope_hash
    AND review.evidence_hash=request_value.evidence_hash AND review.plan_hash=request_value.plan_hash
    AND review.base_version=request_value.base_version AND review.intended_applier_id=actor)
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_BINDING_INVALID'; END IF;
  PERFORM 1 FROM iot.sensors WHERE sensor_id=candidate.sensor_id FOR UPDATE;
  candidate:=admin_rpc.assert_calibration_request(request_value,occurred_at);
  IF EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
    WHERE calibration.sensor_id=candidate.sensor_id AND calibration.revoked_at IS NULL
      AND calibration.quality_status='VERIFIED'
      AND calibration.calibration_purpose=candidate.calibration_purpose
      AND tstzrange(calibration.valid_from,calibration.due_at,'[)')
        && tstzrange(candidate.valid_from,candidate.due_at,'[)')) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_EFFECTIVE_WINDOW_CONFLICT'; END IF;
  IF EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
    WHERE calibration.sensor_id=candidate.sensor_id
      AND calibration.version_label=candidate.version_label) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_VERSION_CONFLICT'; END IF;
  result_hash:=encode(public.digest(jsonb_build_object('request_id',identifier,
    'calibration_id',calibration_id_value,'snapshot_hash',candidate.snapshot_hash)::text,'sha256'),'hex');
  UPDATE iam.change_requests SET status='APPLIED',applied_by=actor,applied_at=occurred_at,
    application_result_hash=result_hash,apply_result_ref=calibration_id_value::text
    WHERE request_id=identifier;
  PERFORM iam.consume_applied_change_request(identifier,request_value.action,request_value.object_type,
    request_value.object_id,request_value.organization_id,request_value.station_id,
    request_value.base_version,request_value.payload_hash,request_value.scope_hash,
    request_value.evidence_hash,actor,result_hash);
  INSERT INTO iot.sensor_calibrations(calibration_id,sensor_id,version_no,version_label,parameters,
    calibrated_by,calibrated_at,valid_from,due_at,source_type,calibration_purpose,
    quality_status,evidence_hash,created_by,change_request_id,created_at)
  VALUES(calibration_id_value,candidate.sensor_id,candidate.proposed_version_no,
    candidate.version_label,candidate.parameters,candidate.calibrated_by,candidate.calibrated_at,
    candidate.valid_from,candidate.due_at,candidate.source_type,candidate.calibration_purpose,
    'VERIFIED',candidate.evidence_hash,request_value.created_by,identifier,occurred_at)
  RETURNING * INTO calibration_value;
  result:=jsonb_build_object('change_request',admin_rpc.change_request_json(identifier),
    'calibration',admin_rpc.calibration_json(calibration_value));
  PERFORM admin_rpc.write_success_audit(actor,command_value,'sensor_calibration',
    calibration_id_value::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false);
END $$;

-- Keep a versioned receipt for reviewed deployment and rollback.
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('023_admin_self_approval',encode(public.digest(
    '023_admin_self_approval:v1:2026-09-27','sha256'),'hex'),'APPLIED',now(),now(),
  jsonb_build_object('named_admin_self_approval',true,'other_accounts_independent_review',true))
ON CONFLICT (migration_key) DO UPDATE SET status=excluded.status,
  last_verified_at=excluded.last_verified_at,details=excluded.details
WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

COMMIT;
