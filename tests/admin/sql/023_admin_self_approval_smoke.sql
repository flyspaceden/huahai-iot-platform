\set ON_ERROR_STOP on

-- Run only against an explicitly disposable PostgreSQL 16 database after 001,
-- 004-012, and 023. These are synthetic identities and requests.
BEGIN;
DO $$
DECLARE root_id UUID; DECLARE ordinary_id UUID; DECLARE request_id_value UUID;
DECLARE digest_value CHAR(64):=repeat('a',64)::char(64);
BEGIN
  INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status)
  VALUES('admin','root test',concat(chr(36),'argon2id',chr(36),'test'),'ACTIVE','ENROLLED')
  RETURNING user_id INTO root_id;
  INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status)
  VALUES('ordinary-reviewer','ordinary test',concat(chr(36),'argon2id',chr(36),'test'),
    'ACTIVE','ENROLLED') RETURNING user_id INTO ordinary_id;
  INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at)
    VALUES(root_id,decode(repeat('78',32),'hex'),'smoke',now()),
      (ordinary_id,decode(repeat('79',32),'hex'),'smoke',now());
  INSERT INTO iam.user_roles(user_id,role_id)
    SELECT root_id,role_id FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN';
  INSERT INTO iam.user_roles(user_id,role_id)
    SELECT ordinary_id,role_id FROM iam.roles WHERE role_code='REVIEWER';
  IF NOT iam.admin_can_self_approve(root_id)
    OR iam.admin_can_self_approve(ordinary_id) THEN
    RAISE EXCEPTION 'named admin exception is not account scoped';
  END IF;

  INSERT INTO iam.change_requests(action,object_type,object_id,payload,payload_hash,
    scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
  VALUES('metric:change','synthetic','self-root','{}',digest_value,digest_value,
    digest_value,'{"required_approvals":1}',now()+interval '1 hour',root_id,root_id)
  RETURNING request_id INTO request_id_value;
  UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=root_id,
    submitted_at=now() WHERE request_id=request_id_value;
  INSERT INTO iam.change_request_reviews(request_id,reviewer_id,sequence_no,decision,
    action,object_type,object_id,payload_hash,scope_hash,evidence_hash,intended_applier_id)
  VALUES(request_id_value,root_id,1,'APPROVE','metric:change','synthetic','self-root',
    digest_value,digest_value,digest_value,root_id);
  UPDATE iam.change_requests SET status='APPROVED' WHERE request_id=request_id_value;
  UPDATE iam.change_requests SET status='APPLIED',applied_by=root_id,applied_at=now(),
    application_result_hash=digest_value WHERE request_id=request_id_value;
  IF NOT EXISTS(SELECT 1 FROM iam.change_requests WHERE request_id=request_id_value
    AND status='APPLIED' AND created_by=applied_by) THEN
    RAISE EXCEPTION 'admin self approval did not reach applied state';
  END IF;

  BEGIN
    INSERT INTO iam.change_requests(action,object_type,object_id,payload,payload_hash,
      scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id)
    VALUES('metric:change','synthetic','ordinary-self','{}',digest_value,digest_value,
      digest_value,'{"required_approvals":1}',now()+interval '1 hour',ordinary_id,ordinary_id);
    RAISE EXCEPTION 'ordinary account unexpectedly created a self review request';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM NOT LIKE '%change request requires an independent applier%' THEN
      RAISE;
    END IF;
  END;
  UPDATE iam.admin_mfa_credentials SET revoked_at=now() WHERE user_id=root_id;
  IF iam.admin_can_self_approve(root_id) THEN
    RAISE EXCEPTION 'self approval remained available after MFA revocation';
  END IF;
END
$$;
ROLLBACK;
