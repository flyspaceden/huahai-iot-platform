-- 独立精确动作授权保持MFA、maker/checker、范围及原证据绑定。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
CREATE FUNCTION iam.function_action_eligible(target uuid,org uuid,station uuid,permission text,legacy_roles text[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
 SELECT EXISTS(SELECT 1 FROM iam.admin_users u WHERE u.user_id=target AND u.status='ACTIVE' AND u.mfa_status='ENROLLED'
 AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=target AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)
 AND iam.function_override(target,org,permission) IS DISTINCT FROM false
 AND iam.function_override(target,org,'surface.backend.access') IS DISTINCT FROM false
 AND NOT EXISTS(SELECT 1 FROM iam.function_permission_sets s WHERE s.user_id=target AND s.organization_id=org AND s.surface_mode='SCREEN_ONLY')
 AND (iam.function_override(target,org,permission) IS TRUE OR EXISTS(
 SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id)
 WHERE ur.user_id=target AND r.status='ACTIVE' AND r.role_code=ANY(legacy_roles) AND p.permission_code=permission
 AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 AND (EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=target AND r.status='ACTIVE' AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
 OR (org IS NOT NULL AND EXISTS(SELECT 1 FROM iam.user_organization_scopes os WHERE os.user_id=target AND os.organization_id=org AND os.valid_from<=now() AND (os.valid_until IS NULL OR os.valid_until>now()))
 AND (station IS NULL OR NOT iam.station_scope_is_restricted(target) OR EXISTS(SELECT 1 FROM iam.user_station_scopes ss WHERE ss.user_id=target AND ss.station_id=station AND ss.valid_from<=now() AND (ss.valid_until IS NULL OR ss.valid_until>now()))))))
$$;
ALTER FUNCTION iam.function_action_eligible(uuid,uuid,uuid,text,text[]) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.function_action_eligible(uuid,uuid,uuid,text,text[]) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.function_action_eligible(uuid,uuid,uuid,text,text[]) TO huahai_admin_data_rpc_owner;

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
  IF actual_generated_by_user_id=NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'AI advice generator cannot review own advice'; END IF;
  IF NOT iam.function_action_eligible(NEW.reviewer_user_id,actual_organization_id,actual_station_id,'advice:review',ARRAY['REVIEWER','PLATFORM_SUPER_ADMIN']) THEN RAISE EXCEPTION 'AI reviewer lacks active MFA, review permission, or exact scope'; END IF;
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
CREATE OR REPLACE FUNCTION admin_rpc.phase4_select_checker(
 maker uuid,organization_value uuid,station_value uuid,permission_value text
) RETURNS uuid LANGUAGE plpgsql STABLE SET search_path=pg_catalog,iam AS $$
DECLARE checker uuid;
BEGIN
 SELECT users.user_id INTO checker FROM iam.admin_users users
 WHERE users.user_id<>maker AND iam.function_action_eligible(users.user_id,organization_value,station_value,permission_value,ARRAY['REVIEWER','PLATFORM_SUPER_ADMIN','CONTROL_OPERATOR'])
 ORDER BY CASE WHEN EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=users.user_id AND r.status='ACTIVE' AND r.role_code='REVIEWER' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) THEN 0 ELSE 1 END,users.user_id LIMIT 1;
 IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
 RETURN checker;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.phase5_select_checker(
 maker uuid,organization_value uuid,station_value uuid,permission_value text,platform_only boolean DEFAULT false
) RETURNS uuid LANGUAGE plpgsql STABLE SET search_path=pg_catalog,iam AS $$
DECLARE checker uuid;
BEGIN
 SELECT users.user_id INTO checker FROM iam.admin_users users
 WHERE users.user_id<>maker AND iam.function_action_eligible(users.user_id,organization_value,station_value,permission_value,ARRAY['REVIEWER','PLATFORM_SUPER_ADMIN'])
 AND (NOT platform_only OR EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=users.user_id AND r.status='ACTIVE' AND r.role_code='PLATFORM_SUPER_ADMIN' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 ORDER BY users.user_id LIMIT 1;
 IF checker IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_CHECKER_REQUIRED'; END IF;
 RETURN checker;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.calibration_actor_is_current(
 actor_value uuid,organization_value uuid,station_value uuid,role_values text[]
) RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,iam AS $$
 SELECT iam.function_action_eligible(actor_value,organization_value,station_value,'sensor:calibrate',role_values)
$$;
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

  SELECT users.user_id INTO checker FROM iam.admin_users users
  WHERE users.user_id<>actor AND (original_maker IS NULL OR users.user_id<>original_maker)
  AND iam.function_action_eligible(users.user_id,organization_value,station_value,permission_value,ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER'])
  ORDER BY users.user_id LIMIT 1;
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
  IF actor=row_value.submitted_by THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_SELF_REVIEW_FORBIDDEN'; END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=row_value.change_request_id FOR UPDATE;
  IF request_value.status<>'PENDING_REVIEW' OR request_value.expires_at<=occurred_at
    OR request_value.intended_applier_id<>actor THEN
    RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  IF NOT iam.function_action_eligible(request_value.created_by,request_value.organization_id,request_value.station_id,'telemetry:correct',ARRAY['REVIEWER','PLATFORM_SUPER_ADMIN']) THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_MAKER_AUTHORIZATION_CHANGED'; END IF;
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
  IF NOT iam.function_action_eligible(actor,request_value.organization_id,request_value.station_id,'telemetry:correct',ARRAY['REVIEWER','PLATFORM_SUPER_ADMIN']) THEN RAISE EXCEPTION 'HUAI_REASON:CORRECTION_REVIEWER_AUTHORIZATION_CHANGED'; END IF;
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
CREATE OR REPLACE FUNCTION iam.require_capability(expected_action text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid;
BEGIN
 SELECT actor_id INTO actor FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current()
 AND (action=expected_action OR (action='screen.read' AND expected_action=ANY(ARRAY['organization.read','station.read','gateway.read','sensor.read','batch.read','inspection.read','alert.read','advice.read','telemetry.read','feeding.plan.read','metric.read'])))
 ORDER BY CASE WHEN action=expected_action THEN 0 ELSE 1 END LIMIT 1;
 IF actor IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED'; END IF;
 RETURN actor;
END $$;
ALTER FUNCTION iam.require_capability(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.require_capability(text) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.require_capability(text) TO huahai_admin_data_rpc_owner;
-- 保存原完整动作映射，screen.read仅映射只读screen:read。
ALTER FUNCTION iam.permission_for_admin_action(text) RENAME TO permission_for_admin_action_before_function_grants;
CREATE FUNCTION iam.permission_for_admin_action(target_action text) RETURNS text LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,iam AS $$
 SELECT CASE WHEN target_action='screen.read' THEN 'screen:read' WHEN target_action='screen.publish' THEN 'screen:publish' ELSE iam.permission_for_admin_action_before_function_grants(target_action) END
$$;
ALTER FUNCTION iam.permission_for_admin_action(text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.permission_for_admin_action(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iam.permission_for_admin_action(text) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION admin_rpc.screen_assert(kind_value TEXT,target UUID,writing BOOLEAN)
RETURNS UUID LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID; org UUID; required_permission TEXT; publisher boolean;
BEGIN
 IF kind_value NOT IN ('station','organization') THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 publisher:=writing AND EXISTS(SELECT 1 FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current() AND action='screen.publish');
 actor:=iam.require_capability(CASE WHEN publisher THEN 'screen.publish' WHEN kind_value='station' THEN CASE WHEN writing THEN 'screen.configure' ELSE 'station.read' END ELSE CASE WHEN writing THEN 'screen.template.manage' ELSE 'organization.read' END END);
 required_permission:=CASE WHEN publisher THEN 'screen:publish' WHEN writing THEN CASE WHEN kind_value='organization' THEN 'screen:template-manage' ELSE 'screen:configure' END ELSE 'screen:read' END;
 IF iam.function_override(actor,CASE WHEN kind_value='organization' THEN target ELSE (SELECT organization_id FROM iot.stations WHERE station_id=target) END,required_permission) IS FALSE OR NOT (
 iam.function_override(actor,CASE WHEN kind_value='organization' THEN target ELSE (SELECT organization_id FROM iot.stations WHERE station_id=target) END,required_permission) IS TRUE OR EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id) WHERE ur.user_id=actor AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()) AND r.status='ACTIVE' AND p.permission_code=required_permission)) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
 IF kind_value='station' THEN
  SELECT organization_id INTO org FROM iot.stations WHERE station_id=target AND status='ACTIVE';
  IF org IS NULL OR NOT iam.capability_allows_station(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  -- Historical scope rows mean restricted, even when all grants expired.
  IF EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor)
    AND NOT EXISTS(SELECT 1 FROM iam.user_station_scopes WHERE user_id=actor AND station_id=target AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
 ELSE org:=target;
 END IF;
 IF publisher AND kind_value='organization' AND NOT iam.function_row_allows(actor,org,'screen.template.manage') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
 -- AUDITOR contributes global read only, even combined with a configuration role.
 IF writing AND NOT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=actor AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
  AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now()))
  AND NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=actor
   AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.organizations WHERE organization_id=org AND status='ACTIVE') OR NOT iam.capability_allows(org,CASE WHEN kind_value='station' THEN target ELSE NULL END) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 RETURN actor;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.screen_save(kind_value TEXT,target UUID,expected BIGINT,payload JSONB,action_value TEXT,reason TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor UUID; current_row iot.screen_configuration_state; previous JSONB; rev JSONB; n INTEGER; org UUID; result JSONB; chosen TEXT;
BEGIN
 actor:=admin_rpc.screen_assert(kind_value,target,true);
 IF reason IS NULL OR payload IS NULL OR expected IS NULL OR action_value IS NULL OR length(btrim(reason)) NOT BETWEEN 1 AND 500 OR octet_length(payload::text)>1048576 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 IF action_value NOT IN ('screen.configure','screen.publish','screen.rollback','screen.status','screen.template.configure','screen.template.publish')
 OR (kind_value='organization')<>(action_value LIKE 'screen.template.%') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 org:=CASE WHEN kind_value='organization' THEN target ELSE (SELECT organization_id FROM iot.stations WHERE station_id=target) END;
 IF action_value IN ('screen.publish','screen.rollback','screen.template.publish') THEN
  PERFORM iam.require_capability('screen.publish');
  IF NOT iam.function_row_allows(actor,org,'screen.publish') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
 ELSE PERFORM iam.require_capability(CASE WHEN kind_value='organization' THEN 'screen.template.manage' ELSE 'screen.configure' END); END IF;
 SELECT * INTO current_row FROM iot.screen_configuration_state WHERE kind=kind_value AND target_id=target FOR UPDATE;
 IF coalesce(current_row.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 previous:=current_row.state;
 IF kind_value='station' THEN
  SELECT organization_id INTO org FROM iot.stations WHERE station_id=target;
  IF payload#>>'{screen,station_id}' IS DISTINCT FROM target::text OR payload#>>'{screen,slug}' IS DISTINCT FROM target::text
    OR payload#>>'{screen,organization_id}' IS DISTINCT FROM org::text OR payload#>>'{screen,status}' IS NULL OR payload#>>'{screen,status}' NOT IN ('ACTIVE','DISABLED') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
  PERFORM admin_rpc.screen_validate_config(payload#>'{draft,config}',target);
  chosen:=payload#>>'{screen,published_revision_id}';
 ELSE
  org:=target;
  PERFORM admin_rpc.screen_validate_config(payload->'config',NULL);
  chosen:=payload->>'published_revision_id';
 END IF;
 IF jsonb_typeof(payload->'revisions') IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 -- Existing snapshots are append-only, including their author/time/hash.
 n:=coalesce(jsonb_array_length(previous->'revisions'),0);
 IF jsonb_array_length(payload->'revisions')<n OR jsonb_array_length(payload->'revisions')>n+1 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE'; END IF;
 IF n>0 THEN FOR i IN 0..n-1 LOOP
  IF payload->'revisions'->i IS DISTINCT FROM previous->'revisions'->i THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE'; END IF;
 END LOOP; END IF;
 IF chosen IS NOT NULL AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(payload->'revisions') r WHERE r->>'revision_id'=chosen) THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
 IF jsonb_array_length(payload->'revisions')=n+1 THEN
  IF action_value NOT IN ('screen.publish','screen.rollback','screen.template.publish') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_PERMISSION_REQUIRED'; END IF;
  rev:=payload->'revisions'->n;
  IF rev->>'published_by' IS DISTINCT FROM actor::text OR (rev->>'revision_no')::int IS DISTINCT FROM n+1 OR rev->>'revision_id' IS NULL OR rev->>'revision_id' IS DISTINCT FROM chosen THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_CONFIG_INVALID'; END IF;
  IF EXISTS(SELECT 1 FROM jsonb_array_elements(coalesce(previous->'revisions','[]'::jsonb)) r WHERE r->>'revision_id'=rev->>'revision_id') THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE'; END IF;
  PERFORM admin_rpc.screen_validate_config(rev->'config',CASE WHEN kind_value='station' THEN target ELSE NULL END);
 ELSIF chosen IS DISTINCT FROM (CASE WHEN kind_value='station' THEN previous#>>'{screen,published_revision_id}' ELSE previous->>'published_revision_id' END) THEN
  RAISE EXCEPTION 'HUAI_REASON:SCREEN_REVISION_IMMUTABLE';
 END IF;
 result:=jsonb_set(payload,'{storage_version}',to_jsonb(expected+1));
 INSERT INTO iot.screen_configuration_state(kind,target_id,station_id,organization_id,version,state)
 VALUES(kind_value,target,CASE WHEN kind_value='station' THEN target ELSE NULL END,CASE WHEN kind_value='organization' THEN target ELSE NULL END,expected+1,result)
 ON CONFLICT(kind,target_id) DO UPDATE SET version=excluded.version,state=excluded.state;
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key',action_value,'audit_event',jsonb_build_object('trace_id',gen_random_uuid(),'organization_id',org,'station_id',CASE WHEN kind_value='station' THEN target ELSE NULL END,'reason_code',reason,'occurred_at',now())),'screen',target::text,previous,result);
 RETURN result;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.create_station(
  organization_id_value UUID, station_code_value TEXT, name_value TEXT,
  station_type_value TEXT, subtype_value TEXT, province_value TEXT,
  city_value TEXT, district_value TEXT, latitude_value DOUBLE PRECISION,
  longitude_value DOUBLE PRECISION, command_value JSONB
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE actor UUID; DECLARE item iot.stations%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('station.create');
  IF iam.function_override(actor,organization_id_value,'station:update') IS FALSE OR NOT (iam.function_override(actor,organization_id_value,'station:update') IS TRUE OR EXISTS (
    SELECT 1 FROM iam.user_roles AS binding
    JOIN iam.roles AS role ON role.role_id = binding.role_id
    WHERE binding.user_id = actor
      AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN')
      AND binding.valid_from <= now()
      AND (binding.valid_until IS NULL OR binding.valid_until > now())
  )) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
  cached := admin_rpc.begin_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64),
    (command_value ->> 'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value', cached, 'replayed', true); END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.organizations WHERE organization_id = organization_id_value)
    THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  INSERT INTO iot.stations (
    organization_id, station_code, name, station_type, subtype, province,
    city, district, latitude, longitude, status, source_type, data_truth,
    truth_label, field_telemetry_verified
  ) VALUES (
    organization_id_value, station_code_value, name_value, station_type_value,
    subtype_value, province_value, city_value, district_value, latitude_value,
    longitude_value, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false
  ) RETURNING * INTO item;
  result := admin_rpc.station_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'station',
    item.station_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, command_value ->> 'route_key',
    nullif(command_value ->> 'idempotency_key_hash', '')::char(64), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
EXCEPTION WHEN unique_violation THEN RAISE EXCEPTION 'HUAI_REASON:STATION_CODE_CONFLICT';
END
$$;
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

  SELECT users.user_id INTO checker FROM iam.admin_users users
  WHERE users.user_id<>actor AND iam.function_action_eligible(users.user_id,station_value.organization_id,station_value.station_id,iam.permission_for_admin_action(action_value),ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR','INSPECTOR','AI_ANALYST','REVIEWER','CONTROL_OPERATOR','AUDITOR','VIEWER'])
  ORDER BY users.user_id LIMIT 1;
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
COMMIT;
