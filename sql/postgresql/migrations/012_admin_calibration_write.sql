\set ON_ERROR_STOP on

-- Phase 2 completion: reviewed, append-only sensor calibration writes.
-- Maker creates/submits; one frozen independent checker reviews and applies.

BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='009_admin_iam_management' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex'))
    OR NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='010_admin_operations_readonly' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '010_admin_operations_readonly:v1:2026-09-03','sha256'),'hex'))
    OR NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='011_admin_mfa_lifecycle' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '011_admin_mfa_lifecycle:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '012 requires exact APPLIED 009v2, 010v1 and 011v1'; END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='012_admin_calibration_write' AND contract_checksum<>encode(public.digest(
      '012_admin_calibration_write:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '012_admin_calibration_write checksum mismatch'; END IF;
END $$;

ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

-- REVIEWER may approve a calibration but cannot create a request through the
-- HTTP role gate. ORG_ADMIN/PLATFORM remain the maker roles.
INSERT INTO iam.role_permissions(role_id,permission_id)
SELECT role.role_id,permission.permission_id FROM iam.roles role CROSS JOIN iam.permissions permission
WHERE role.role_code='REVIEWER' AND permission.permission_code='sensor:calibrate'
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS iot.sensor_calibration_candidates(
  request_id UUID PRIMARY KEY REFERENCES iam.change_requests(request_id),
  sensor_id UUID NOT NULL REFERENCES iot.sensors(sensor_id),
  organization_id UUID NOT NULL REFERENCES iot.organizations(organization_id),
  station_id UUID NOT NULL REFERENCES iot.stations(station_id),
  base_sensor_version BIGINT NOT NULL CHECK(base_sensor_version>0),
  base_calibration_version INTEGER NOT NULL CHECK(base_calibration_version>=0),
  base_calibration_hash CHAR(64) NOT NULL CHECK(base_calibration_hash~'^[0-9a-f]{64}$'),
  proposed_version_no INTEGER NOT NULL CHECK(proposed_version_no>0),
  version_label VARCHAR(64) NOT NULL CHECK(btrim(version_label)<>''),
  parameters JSONB NOT NULL CHECK(jsonb_typeof(parameters)='object'),
  calibrated_by TEXT NOT NULL CHECK(btrim(calibrated_by)<>''),
  calibrated_at TIMESTAMPTZ NOT NULL,
  valid_from TIMESTAMPTZ NOT NULL,
  due_at TIMESTAMPTZ NOT NULL,
  source_type TEXT NOT NULL CHECK(source_type IN ('LAB','MANUAL')),
  calibration_purpose TEXT NOT NULL
    CHECK(calibration_purpose IN ('SENSOR_MEASUREMENT','FEEDER_DURATION_TO_KG')),
  quality_status TEXT NOT NULL CHECK(quality_status='VERIFIED'),
  evidence_hash CHAR(64) NOT NULL CHECK(evidence_hash~'^[0-9a-f]{64}$'),
  snapshot_hash CHAR(64) NOT NULL CHECK(snapshot_hash~'^[0-9a-f]{64}$'),
  intended_checker_id UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_by UUID NOT NULL REFERENCES iam.admin_users(user_id),
  created_at TIMESTAMPTZ NOT NULL,
  CHECK(calibrated_at<=valid_from AND valid_from<due_at),
  CHECK(created_by<>intended_checker_id),
  UNIQUE(request_id,snapshot_hash)
);
ALTER TABLE iot.sensor_calibration_candidates OWNER TO huahai_schema_owner;

CREATE OR REPLACE FUNCTION iot.reject_calibration_candidate_mutation()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'sensor calibration candidate is immutable'; END $$;
DROP TRIGGER IF EXISTS sensor_calibration_candidates_immutable
  ON iot.sensor_calibration_candidates;
CREATE TRIGGER sensor_calibration_candidates_immutable BEFORE UPDATE OR DELETE
  ON iot.sensor_calibration_candidates FOR EACH ROW
  EXECUTE FUNCTION iot.reject_calibration_candidate_mutation();

ALTER TABLE iot.sensor_calibration_candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_calibration_candidates FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS calibration_candidate_backup ON iot.sensor_calibration_candidates;
CREATE POLICY calibration_candidate_backup ON iot.sensor_calibration_candidates
  USING(current_user='huahai_backup');
DROP POLICY IF EXISTS calibration_candidate_admin ON iot.sensor_calibration_candidates;
CREATE POLICY calibration_candidate_admin ON iot.sensor_calibration_candidates
  USING(iam.capability_allows_sensor(sensor_id))
  WITH CHECK(iam.capability_allows_sensor(sensor_id));

-- Extend the 011 candidate-user RLS helper only for the reviewed calibration
-- action. No other action or policy is widened.
CREATE OR REPLACE FUNCTION iam.business_capability_allows_admin_user(candidate UUID)
RETURNS BOOLEAN LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS(
    SELECT 1 FROM iam.request_capabilities capability
    JOIN iam.admin_users users ON users.user_id=candidate AND users.status='ACTIVE'
    WHERE capability.backend_pid=pg_backend_pid()
      AND capability.transaction_id=txid_current()
      AND capability.action IN ('gateway.activate','gateway.revoke','batch.cancel',
        'inspection.finalize','advice.review','feeding.plan.submit','feeding.plan.review',
        'feeding.safety_lock.release_request','feeding.safety_lock.release',
        'telemetry.correct','metric.change','sensor.calibrate')
      AND (
        EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
          ON role.role_id=binding.role_id WHERE binding.user_id=candidate
            AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=now()
            AND (binding.valid_until IS NULL OR binding.valid_until>now()))
        OR (capability.organization_id IS NOT NULL
          AND EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
            WHERE scope.user_id=candidate
              AND scope.organization_id=capability.organization_id
              AND scope.valid_from<=now()
              AND (scope.valid_until IS NULL OR scope.valid_until>now()))
          AND (capability.station_id IS NULL
            OR NOT EXISTS(SELECT 1 FROM iam.user_station_scopes any_scope
              WHERE any_scope.user_id=candidate AND any_scope.valid_from<=now()
                AND (any_scope.valid_until IS NULL OR any_scope.valid_until>now()))
            OR EXISTS(SELECT 1 FROM iam.user_station_scopes scope
              WHERE scope.user_id=candidate AND scope.station_id=capability.station_id
                AND scope.valid_from<=now()
                AND (scope.valid_until IS NULL OR scope.valid_until>now()))))
        OR (capability.organization_id IS NULL AND capability.action='metric.change'
          AND EXISTS(SELECT 1 FROM iam.user_roles binding JOIN iam.roles role
            ON role.role_id=binding.role_id WHERE binding.user_id=candidate
              AND role.role_code='REVIEWER' AND binding.valid_from<=now()
              AND (binding.valid_until IS NULL OR binding.valid_until>now())))
      )
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_snapshot_json(
  sensor_value UUID,version_value INTEGER,label_value TEXT,parameters_value JSONB,
  calibrated_by_value TEXT,calibrated_at_value TIMESTAMPTZ,valid_from_value TIMESTAMPTZ,
  due_at_value TIMESTAMPTZ,source_value TEXT,purpose_value TEXT,quality_value TEXT,
  evidence_value CHAR(64)
) RETURNS JSONB LANGUAGE SQL IMMUTABLE SET search_path=pg_catalog AS $$
  SELECT jsonb_build_object('sensor_id',sensor_value,'version_no',version_value,
    'version_label',label_value,'parameters',parameters_value,'calibrated_by',calibrated_by_value,
    'calibrated_at',calibrated_at_value,'valid_from',valid_from_value,'due_at',due_at_value,
    'source_type',source_value,'calibration_purpose',purpose_value,
    'quality_status',quality_value,'evidence_hash',evidence_value)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_head_hash(sensor_value UUID)
RETURNS CHAR(64) LANGUAGE SQL STABLE SET search_path=pg_catalog,iot AS $$
  SELECT encode(public.digest(coalesce((SELECT jsonb_build_object('calibration_id',calibration_id,
    'version_no',version_no,'version_label',version_label,'evidence_hash',evidence_hash,
    'revoked_at',revoked_at)::text FROM iot.sensor_calibrations WHERE sensor_id=sensor_value
    ORDER BY version_no DESC,calibration_id DESC LIMIT 1),jsonb_build_object('head',NULL)::text),
    'sha256'),'hex')::char(64)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_actor_is_current(
  actor_value UUID,organization_value UUID,station_value UUID,role_values TEXT[]
) RETURNS BOOLEAN LANGUAGE SQL STABLE SET search_path=pg_catalog,iam AS $$
  SELECT EXISTS(SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor_value AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code=ANY(role_values) AND role.status='ACTIVE'
      AND permission.permission_code='sensor:calibrate'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
        EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
          WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
            AND scope.valid_from<=transaction_timestamp()
            AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))
        AND (NOT EXISTS(SELECT 1 FROM iam.user_station_scopes any_scope
          WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=transaction_timestamp()
            AND (any_scope.valid_until IS NULL OR any_scope.valid_until>transaction_timestamp()))
          OR EXISTS(SELECT 1 FROM iam.user_station_scopes scope
            WHERE scope.user_id=users.user_id AND scope.station_id=station_value
              AND scope.valid_from<=transaction_timestamp()
              AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))))))
$$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_candidate_json(
  row_value iot.sensor_calibration_candidates
) RETURNS JSONB LANGUAGE SQL STABLE SET search_path=pg_catalog AS $$
  SELECT jsonb_build_object('request_id',row_value.request_id,'sensor_id',row_value.sensor_id,
    'organization_id',row_value.organization_id,'station_id',row_value.station_id,
    'base_sensor_version',row_value.base_sensor_version,
    'base_calibration_version',row_value.base_calibration_version,
    'base_calibration_hash',row_value.base_calibration_hash,
    'proposed_version_no',row_value.proposed_version_no,'version_label',row_value.version_label,
    'parameters',row_value.parameters,'calibrated_by',row_value.calibrated_by,
    'calibrated_at',row_value.calibrated_at,'valid_from',row_value.valid_from,
    'due_at',row_value.due_at,'source_type',row_value.source_type,
    'calibration_purpose',row_value.calibration_purpose,'quality_status',row_value.quality_status,
    'evidence_hash',row_value.evidence_hash,'snapshot_hash',row_value.snapshot_hash,
    'intended_checker_id',row_value.intended_checker_id,'created_by',row_value.created_by,
    'created_at',row_value.created_at)
$$;

CREATE OR REPLACE FUNCTION admin_rpc.assert_calibration_request(
  request_value iam.change_requests,checked_at TIMESTAMPTZ
) RETURNS iot.sensor_calibration_candidates LANGUAGE plpgsql STABLE
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE candidate iot.sensor_calibration_candidates%ROWTYPE;
DECLARE sensor_value iot.sensors%ROWTYPE; DECLARE gateway_value iot.gateways%ROWTYPE;
DECLARE station_value iot.stations%ROWTYPE; DECLARE head_version INTEGER;
BEGIN
  SELECT * INTO candidate FROM iot.sensor_calibration_candidates
    WHERE request_id=request_value.request_id;
  IF candidate.request_id IS NULL OR request_value.action<>'sensor.calibrate'
    OR request_value.object_type<>'sensor' OR request_value.object_id IS DISTINCT FROM
      (SELECT sensor_code FROM iot.sensors WHERE sensor_id=candidate.sensor_id)
    OR request_value.organization_id<>candidate.organization_id
    OR request_value.station_id<>candidate.station_id
    OR request_value.base_version<>candidate.base_sensor_version
    OR request_value.payload_hash<>candidate.snapshot_hash
    OR request_value.plan_hash<>candidate.base_calibration_hash
    OR request_value.intended_applier_id<>candidate.intended_checker_id THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_BINDING_INVALID'; END IF;
  SELECT * INTO sensor_value FROM iot.sensors WHERE sensor_id=candidate.sensor_id;
  SELECT * INTO gateway_value FROM iot.gateways WHERE gateway_id=sensor_value.gateway_id;
  SELECT * INTO station_value FROM iot.stations WHERE station_id=gateway_value.station_id;
  IF sensor_value.sensor_id IS NULL OR station_value.organization_id<>candidate.organization_id
    OR station_value.station_id<>candidate.station_id THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_SCOPE_CHANGED'; END IF;
  IF candidate.snapshot_hash<>encode(public.digest(admin_rpc.calibration_snapshot_json(
      candidate.sensor_id,candidate.proposed_version_no,candidate.version_label,
      candidate.parameters,candidate.calibrated_by,candidate.calibrated_at,
      candidate.valid_from,candidate.due_at,candidate.source_type,
      candidate.calibration_purpose,candidate.quality_status,candidate.evidence_hash)::text,
      'sha256'),'hex')
    OR request_value.scope_hash<>encode(public.digest(jsonb_build_object(
      'organization_id',candidate.organization_id,'station_id',candidate.station_id,
      'sensor_id',candidate.sensor_id)::text,'sha256'),'hex')
    OR request_value.evidence_hash<>encode(public.digest(jsonb_build_object(
      'sensor_id',sensor_value.sensor_id,'gateway_id',sensor_value.gateway_id,
      'metric_code',sensor_value.metric_code,'status',sensor_value.status,
      'version',sensor_value.version)::text,'sha256'),'hex') THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_BINDING_INVALID'; END IF;
  IF sensor_value.version<>candidate.base_sensor_version
    OR sensor_value.status NOT IN ('INACTIVE','CALIBRATION_DUE','FAULT')
    OR NOT EXISTS(SELECT 1 FROM iot.metric_definitions metric
      WHERE metric.code=sensor_value.metric_code AND metric.registry_status='ACTIVE'
        AND station_value.station_type=ANY(metric.allowed_station_types)) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_SENSOR_STATE_CHANGED'; END IF;
  SELECT coalesce(max(version_no),0) INTO head_version FROM iot.sensor_calibrations
    WHERE sensor_id=candidate.sensor_id;
  IF head_version<>candidate.base_calibration_version
    OR candidate.proposed_version_no<>head_version+1
    OR admin_rpc.calibration_head_hash(candidate.sensor_id)<>candidate.base_calibration_hash THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_HEAD_CHANGED'; END IF;
  IF candidate.due_at<=checked_at OR candidate.valid_from<candidate.calibrated_at
    OR candidate.due_at<=candidate.valid_from OR candidate.quality_status<>'VERIFIED'
    OR candidate.source_type NOT IN ('LAB','MANUAL') THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_VALIDITY_INVALID'; END IF;
  IF candidate.calibration_purpose='FEEDER_DURATION_TO_KG' AND (
    jsonb_typeof(candidate.parameters->'kg_per_second')<>'number'
    OR (candidate.parameters->>'kg_per_second')::numeric<=0) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_PARAMETERS_INVALID'; END IF;
  IF NOT admin_rpc.calibration_actor_is_current(request_value.created_by,
      candidate.organization_id,candidate.station_id,ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN'])
    OR NOT admin_rpc.calibration_actor_is_current(candidate.intended_checker_id,
      candidate.organization_id,candidate.station_id,
      ARRAY['PLATFORM_SUPER_ADMIN','ORG_ADMIN','REVIEWER']) THEN
    RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_ACTOR_AUTHORIZATION_CHANGED'; END IF;
  RETURN candidate;
END $$;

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

CREATE OR REPLACE FUNCTION admin_rpc.submit_calibration_change_request(
  identifier UUID,actor_value UUID,occurred_at TIMESTAMPTZ,command_value JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID; DECLARE request_value iam.change_requests%ROWTYPE;
DECLARE candidate iot.sensor_calibration_candidates%ROWTYPE; DECLARE cached JSONB; DECLARE result JSONB;
BEGIN actor:=iam.require_capability('sensor.calibrate');
  IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
  cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),(command_value->>'request_hash')::char(64));
  IF cached IS NOT NULL THEN RETURN jsonb_build_object('value',cached,'replayed',true); END IF;
  SELECT * INTO request_value FROM iam.change_requests WHERE request_id=identifier FOR UPDATE;
  IF request_value.request_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF actor<>request_value.created_by THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_MAKER_REQUIRED'; END IF;
  IF request_value.status<>'DRAFT' OR request_value.expires_at<=occurred_at
    THEN RAISE EXCEPTION 'HUAI_REASON:CHANGE_REQUEST_STATE_CONFLICT'; END IF;
  candidate:=admin_rpc.assert_calibration_request(request_value,occurred_at);
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=actor,submitted_at=occurred_at
    WHERE request_id=identifier;
  result:=admin_rpc.change_request_json(identifier);
  PERFORM admin_rpc.write_success_audit(actor,command_value,'change_request',identifier::text,NULL,result);
  PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',
    nullif(command_value->>'idempotency_key_hash','')::char(64),result);
  RETURN jsonb_build_object('value',result,'replayed',false); END $$;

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
  IF actor=request_value.created_by OR actor<>candidate.intended_checker_id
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
  IF actor<>candidate.intended_checker_id OR actor=request_value.created_by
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

CREATE OR REPLACE FUNCTION admin_rpc.page_sensor_calibrations_keyset(
  sensor_value UUID,after_value TEXT,limit_value INTEGER
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE after_version INTEGER:=0; DECLARE after_id UUID:='00000000-0000-0000-0000-000000000000';
BEGIN
  PERFORM iam.require_capability('sensor.read');
  IF limit_value<1 OR limit_value>200 THEN RAISE EXCEPTION 'HUAI_REASON:PAGE_LIMIT_INVALID'; END IF;
  IF coalesce(after_value,'')<>'' THEN
    IF after_value !~ '^[0-9]{10}:[0-9a-fA-F-]{36}$'
      THEN RAISE EXCEPTION 'HUAI_REASON:CURSOR_INVALID'; END IF;
    after_version:=split_part(after_value,':',1)::integer;
    after_id:=split_part(after_value,':',2)::uuid;
  END IF;
  RETURN coalesce((SELECT jsonb_agg(admin_rpc.calibration_json(row_value)
      ORDER BY row_value.version_no,row_value.calibration_id)
    FROM (SELECT calibration.* FROM iot.sensor_calibrations calibration
      WHERE calibration.sensor_id=sensor_value
        AND (calibration.version_no,calibration.calibration_id)>(after_version,after_id)
      ORDER BY calibration.version_no,calibration.calibration_id LIMIT limit_value+1) row_value),'[]');
END $$;

GRANT SELECT ON TABLE iot.sensor_calibration_candidates,iot.sensor_calibrations,
  iot.sensors,iot.gateways,iot.stations,iot.organizations,iot.metric_definitions,
  iam.admin_users,iam.admin_mfa_credentials,iam.roles,iam.permissions,
  iam.role_permissions,iam.user_roles,iam.user_organization_scopes,
  iam.user_station_scopes,iam.change_requests,iam.change_request_reviews,
  iam.change_request_applications TO huahai_admin_data_rpc_owner;
GRANT INSERT ON TABLE iot.sensor_calibration_candidates,iot.sensor_calibrations,
  iam.change_requests,iam.change_request_reviews,iam.change_request_applications
  TO huahai_admin_data_rpc_owner;
GRANT UPDATE ON TABLE iam.change_requests TO huahai_admin_data_rpc_owner;
GRANT SELECT ON TABLE iot.sensor_calibration_candidates TO huahai_backup;

ALTER FUNCTION iot.reject_calibration_candidate_mutation() OWNER TO huahai_admin_rpc_owner;
ALTER FUNCTION iam.business_capability_allows_admin_user(UUID) OWNER TO huahai_admin_rpc_owner;
GRANT EXECUTE ON FUNCTION iam.business_capability_allows_admin_user(UUID)
  TO huahai_admin_data_rpc_owner;
DO $$ DECLARE function_row RECORD; BEGIN
  FOR function_row IN SELECT namespace.nspname,procedure.proname,
    pg_get_function_identity_arguments(procedure.oid) args FROM pg_proc procedure
    JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
    WHERE namespace.nspname='admin_rpc' AND procedure.proname=ANY(ARRAY[
      'calibration_snapshot_json','calibration_head_hash','calibration_actor_is_current',
      'calibration_candidate_json','assert_calibration_request',
      'create_calibration_change_request','submit_calibration_change_request',
      'review_calibration_change_request','apply_calibration_change_request',
      'page_sensor_calibrations_keyset'])
  LOOP EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO huahai_admin_data_rpc_owner',
    function_row.nspname,function_row.proname,function_row.args); END LOOP; END $$;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC;
REVOKE ALL ON FUNCTION iam.business_capability_allows_admin_user(UUID)
  FROM PUBLIC,huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iam FROM huahai_admin_login;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA iot FROM huahai_admin_login;
GRANT EXECUTE ON FUNCTION
  admin_rpc.create_calibration_change_request(TEXT,BIGINT,JSONB,TIMESTAMPTZ,JSONB),
  admin_rpc.submit_calibration_change_request(UUID,UUID,TIMESTAMPTZ,JSONB),
  admin_rpc.review_calibration_change_request(UUID,UUID,TEXT,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.apply_calibration_change_request(UUID,UUID,CHAR,TIMESTAMPTZ,JSONB),
  admin_rpc.page_sensor_calibrations_keyset(UUID,TEXT,INTEGER)
TO huahai_admin_login;
ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_data_rpc_owner
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('012_admin_calibration_write',encode(public.digest(
  '012_admin_calibration_write:v1:2026-09-03','sha256'),'hex'),'APPLIED',now(),now(),
  jsonb_build_object('calibration_write',true,'maker_checker',true,
    'append_only',true,'maximum_page_size',200,'keyset_pagination',true,
    'evidence_preserving_rollback',true))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
  details=excluded.details WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_write_contract_status()
RETURNS JSONB LANGUAGE SQL STABLE SECURITY DEFINER
SET search_path=pg_catalog,iam,admin_rpc AS $$
  SELECT jsonb_build_object('calibration_status',(SELECT status FROM iam.schema_migrations
      WHERE migration_key='012_admin_calibration_write'),'calibration_checksum',
    (SELECT contract_checksum FROM iam.schema_migrations
      WHERE migration_key='012_admin_calibration_write'),
    'calibration_write',true,'maker_checker',true,'append_only',true,
    'maximum_page_size',200,'keyset_pagination',true,
    'force_rls_candidate',(SELECT relation.relrowsecurity AND relation.relforcerowsecurity
      FROM pg_class relation WHERE relation.oid='iot.sensor_calibration_candidates'::regclass),
    'login_direct_table_access',EXISTS(SELECT 1 FROM pg_class relation JOIN pg_namespace namespace
      ON namespace.oid=relation.relnamespace WHERE namespace.nspname IN ('iam','iot')
        AND relation.relkind IN ('r','p','v','m','f') AND has_table_privilege(
          'huahai_admin_login',relation.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')),
    'public_calibration_execute',EXISTS(SELECT 1 FROM pg_proc procedure JOIN pg_namespace namespace
      ON namespace.oid=procedure.pronamespace WHERE namespace.nspname='admin_rpc'
        AND procedure.proname IN ('create_calibration_change_request',
          'submit_calibration_change_request','review_calibration_change_request',
          'apply_calibration_change_request','page_sensor_calibrations_keyset')
        AND has_function_privilege('public',procedure.oid,'EXECUTE')),
    'action_mapping',iam.permission_for_admin_action('sensor.calibrate')='sensor:calibrate',
    'reviewer_permission',EXISTS(SELECT 1 FROM iam.roles role JOIN iam.role_permissions mapping
      ON mapping.role_id=role.role_id JOIN iam.permissions permission
      ON permission.permission_id=mapping.permission_id WHERE role.role_code='REVIEWER'
        AND permission.permission_code='sensor:calibrate'),
    'candidate_immutable',EXISTS(SELECT 1 FROM pg_trigger trigger_value
      WHERE trigger_value.tgrelid='iot.sensor_calibration_candidates'::regclass
        AND trigger_value.tgname='sensor_calibration_candidates_immutable'
        AND NOT trigger_value.tgisinternal),
    'direct_single_step_rpc_present',EXISTS(SELECT 1 FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid=procedure.pronamespace
      WHERE namespace.nspname='admin_rpc' AND procedure.proname='create_sensor_calibration'))
$$;
ALTER FUNCTION admin_rpc.calibration_write_contract_status() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.calibration_write_contract_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.calibration_write_contract_status() TO huahai_admin_login;

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='012_admin_calibration_write' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '012_admin_calibration_write:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '012 marker was not applied'; END IF;
  IF has_table_privilege('huahai_admin_login','iot.sensor_calibrations','INSERT,UPDATE,DELETE')
    OR has_table_privilege('huahai_admin_login','iot.sensor_calibration_candidates','SELECT,INSERT,UPDATE,DELETE')
    THEN RAISE EXCEPTION 'admin LOGIN received forbidden calibration table access'; END IF;
  IF has_function_privilege('public',
    'admin_rpc.apply_calibration_change_request(uuid,uuid,character,timestamp with time zone,jsonb)',
    'EXECUTE') THEN RAISE EXCEPTION 'PUBLIC received calibration apply RPC'; END IF;
END $$;

COMMIT;
