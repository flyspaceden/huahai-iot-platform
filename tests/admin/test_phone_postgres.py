"""Run against an isolated database with phone_auth/001 applied (never production)."""

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_admin.phone_auth import PhoneAuthError, PhoneAuthService, PostgresPhoneStore

DSN = os.environ.get("HUAHAI_PHONE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="isolated phone PostgreSQL DSN not provided")


def test_postgres_otp_persists_failure_and_consumes_once():
    import psycopg
    from psycopg.types.json import Jsonb

    class Sender:
        def send(self, **kwargs):
            self.code = kwargs["code"]

    def connect():
        conn = psycopg.connect(DSN)
        conn.execute("SET ROLE huahai_admin_login")
        return conn

    sender = Sender()
    service = PhoneAuthService(PostgresPhoneStore(connect), sender, uuid4().bytes + uuid4().bytes)
    args = dict(browser_binding="b" * 32, client_key=str(uuid4()), now=datetime.now(UTC))
    challenge = service.request(phone="13800138000", purpose="LOGIN", **args)
    with pytest.raises(PhoneAuthError, match="INVALID_CODE"):
        service.verify(challenge_id=challenge["challenge_id"], code="wrong", **args)
    assert (
        service.verify(challenge_id=challenge["challenge_id"], code=sender.code, **args)["purpose"] == "LOGIN"
    )
    with pytest.raises(PhoneAuthError, match="INVALID_CODE"):
        service.verify(challenge_id=challenge["challenge_id"], code=sender.code, **args)
    with connect() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM iam.phone_challenges")
    with connect() as c:
        result = c.execute(
            "SELECT admin_rpc.phone_identity(%s,%s)",
            ("begin", Jsonb({"phone_hash": "uninvited", "token_hash": str(uuid4()), "browser_hash": "b"})),
        ).fetchone()[0]
        assert result["error"] == "PHONE_PROOF_REQUIRED"


def test_postgres_onboarding_invitation_and_mfa_pending_flow():
    import psycopg
    from psycopg.types.json import Jsonb

    user, maker, change, invitation = [str(uuid4()) for _ in range(4)]
    phone_hash, token = uuid4().hex * 2, uuid4().hex * 2
    with psycopg.connect(DSN) as c:
        # Seed an already approved IAM fixture; production transitions are tested separately.
        c.execute("SET LOCAL session_replication_role=replica")
        for identifier in (user, maker):
            c.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash) "
                "VALUES(%s,%s,'phone test','$argon2id$unusable')",
                (identifier, "sms_" + identifier),
            )
        c.execute("INSERT INTO iam.phone_identities(phone_hash,user_id) VALUES(%s,%s)", (phone_hash, user))
        c.execute(
            "INSERT INTO iam.change_requests(request_id,action,object_type,object_id,payload,"
            "payload_hash,scope_hash,evidence_hash,approval_policy,expires_at,created_by,"
            "intended_applier_id,status) "
            "VALUES(%s,'iam.role.assign','admin_user',%s,'{}',%s,%s,%s,"
            "'{\"required_approvals\":1}',now()+interval '1 day',%s,%s,'APPROVED')",
            (change, user, "a" * 64, "a" * 64, "a" * 64, maker, user),
        )
        c.execute(
            "INSERT INTO iam.phone_invitations(invitation_id,phone_hash,user_id,"
            "change_request_id,expires_at) "
            "VALUES(%s,%s,%s,%s,now()+interval '1 day')",
            (invitation, phone_hash, user, change),
        )
    proof_id = str(uuid4())
    with psycopg.connect(DSN) as c:
        c.execute(
            "INSERT INTO iam.phone_proofs(proof_id,phone_hash,purpose,browser_hash) VALUES(%s,%s,'LOGIN','browser')",  # noqa: E501
            (proof_id, phone_hash),
        )
    credential = {"token_hash": token, "browser_hash": "browser"}

    def rpc(op, **kwargs):
        with psycopg.connect(DSN) as c:
            c.execute("SET ROLE huahai_admin_login")
            return c.execute("SELECT admin_rpc.phone_identity(%s,%s)", (op, Jsonb(kwargs))).fetchone()[0]

    assert rpc("begin", **credential, phone_hash=phone_hash, proof_id=proof_id)["user_id"] == user
    assert not rpc("status", **credential)["authorized"]
    with psycopg.connect(DSN) as c, pytest.raises(psycopg.Error, match="PHONE_INVITATION_REQUIRED"):
        c.execute(
            "UPDATE iam.change_requests SET status='APPLIED',applied_by=intended_applier_id,"
            "applied_at=now(),application_result_hash=repeat('a',64) WHERE request_id=%s",
            (change,),
        )
    assert rpc("accept", **credential, invitation_id=invitation)["invitations"][0]["accepted"]
    with psycopg.connect(DSN) as c:
        c.execute(
            "UPDATE iam.change_requests SET status='APPLIED',applied_by=intended_applier_id,"
            "applied_at=now(),application_result_hash=repeat('a',64) WHERE request_id=%s",
            (change,),
        )
    assert rpc("status", **credential)["authorized"]
    assert rpc("mfa_start", **credential, ciphertext="ab" * 40, key_version="test") == {}
    pending = rpc("mfa_pending", **credential)
    assert pending["ciphertext"] == "ab" * 40
    credential["enrollment_id"] = pending["enrollment_id"]
    assert rpc("mfa_confirm", **credential, counter=None)["error"] == "AUTH_MFA_CODE_INVALID"
    assert rpc("mfa_confirm", **credential, counter=123)["authorized"]
    with psycopg.connect(DSN) as c:
        assert c.execute(
            "SELECT status,mfa_status FROM iam.admin_users WHERE user_id=%s", (user,)
        ).fetchone() == ("PENDING", "ENROLLED")


def test_postgres_real_invitation_approval_activation_chain():
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from huahai_iot_admin.metadata_repository import WriteCommand
    from huahai_iot_admin.models import SecurityAuditEvent, SystemRole, UserStatus
    from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository
    from huahai_iot_admin.security import hash_admin_password

    org, maker, checker, station = [str(uuid4()) for _ in range(4)]
    maker_token, checker_token = uuid4().hex * 2, uuid4().hex * 2
    now = datetime.now(UTC)
    # Only two existing administrators and their sessions are fixtures. Target account,
    # request, invitation, acceptance, reviews and role application all use production RPCs.
    with psycopg.connect(DSN) as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name,status) VALUES(%s,'phone-org','INACTIVE')",
            (org,),
        )
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'phone station','CROP')",
            (station, org, "phone-" + station),
        )
        for uid, token in ((maker, maker_token), (checker, checker_token)):
            c.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "  # noqa: E501
                "VALUES(%s,%s,'admin',%s,'ACTIVE','ENROLLED')",
                (uid, "admin_" + uid, hash_admin_password("test-secret-" + uid)),
            )
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='ORG_ADMIN'",  # noqa: E501
                (uid,),
            )
            c.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org)
            )
            sid = str(uuid4())
            c.execute(
                "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,"
                "issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance,user_version) "  # noqa: E501
                "VALUES(%s,%s,%s,%s,%s,now(),now(),now()+interval '1 hour',now()+interval '2 hour',now(),'TOTP',1)",  # noqa: E501
                (sid, sid, uid, token, "a" * 64),
            )
            c.execute(
                "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) VALUES(%s,%s,%s,now())",  # noqa: E501
                (token, sid, "a" * 64),
            )
    now = datetime.now(UTC)
    parsed = conninfo_to_dict(DSN)
    parsed["user"] = "huahai_admin_login"
    runtime_dsn = make_conninfo(**parsed)

    def connect():
        return psycopg.connect(runtime_dsn)

    repo = PostgresAdminRepository(connect_factory=connect)
    assert repo.resolve_session(maker_token, now).state.value == "ACTIVE"

    def command(actor, route, safe=None, target=None):
        return WriteCommand(
            actor_id=actor,
            route_key=route,
            request_hash=uuid4().hex * 2,
            idempotency_key_hash=uuid4().hex * 2,
            audit_event=SecurityAuditEvent(
                str(uuid4()),
                str(uuid4()),
                actor,
                route,
                target,
                "SUCCESS",
                "PHONE_TEST",
                now,
                organization_id=org,
            ),
        )

    class Sender:
        def send(self, **kwargs):
            self.code = kwargs["code"]

    sender = Sender()
    otp = PhoneAuthService(PostgresPhoneStore(connect), sender, uuid4().bytes + uuid4().bytes)
    store = PostgresPhoneIdentityStore(connect, None, repo)
    service = PhoneIamService(repo, store, otp, lambda: now)
    invitation = service.invite(
        actor_id=maker,
        phone="13800138000",
        display_name="new viewer",
        organization_id=org,
        station_ids=[station],
        role="VIEWER",
        reason="Phone full-chain test",
        command_factory=lambda route, safe, target: command(maker, route, safe, target),
    )
    uid, request_id = invitation["user_id"], invitation["change_request_id"]
    assert repo.get_user(uid).status is UserStatus.PENDING
    args = dict(browser_binding="b" * 32, client_key=str(uuid4()), now=now)
    challenge = otp.request(phone="13800138000", purpose="LOGIN", **args)
    proof = otp.verify(challenge_id=challenge["challenge_id"], code=sender.code, **args)
    begin = service.begin(proof["phone_hash"], "b" * 32, proof_id=proof["proof_id"])
    limited_token = begin["token"]
    assert (
        service.accept(limited_token, "b" * 32, invitation["invitation_id"])["status"]
        == "ONBOARDING_REQUIRED"
    )
    now = datetime.now(UTC)
    submitted = repo.submit_user_role_change_request(
        request_id, actor_id=maker, at=now, command=command(maker, "iam.role.submit")
    ).value
    assert submitted.status.value == "PENDING_REVIEW"
    assert repo.resolve_session(checker_token, now).state.value == "ACTIVE"
    reviewed = repo.review_user_role_change_request(
        request_id,
        reviewer_id=checker,
        decision="APPROVE",
        supplied_payload_hash=submitted.payload_hash,
        at=now,
        command=command(checker, "iam.role.review"),
    ).value
    assert reviewed.status.value == "APPROVED"
    applied, user = repo.apply_user_role_change_request(
        request_id,
        actor_id=checker,
        supplied_payload_hash=submitted.payload_hash,
        at=now,
        command=command(checker, "iam.role.apply"),
    ).value
    assert applied.status.value == "APPLIED" and user.roles == frozenset({SystemRole.VIEWER})
    with pytest.raises(PhoneAuthError, match="ONBOARDING_REQUIRED"):
        service.complete(limited_token, "b" * 32)
    repo.update_managed_user(
        uid,
        actor_id=checker,
        expected_version=user.version,
        display_name=None,
        target_status=UserStatus.ACTIVE,
        command=command(checker, "iam.user.update"),
    )
    now = datetime.now(UTC)
    assert service.complete(limited_token, "b" * 32).user_id == uid
    with pytest.raises(PhoneAuthError, match="ONBOARDING_EXPIRED"):
        service.complete(limited_token, "b" * 32)


def test_postgres_null_missing_empty_otp_fields_fail_closed():
    import psycopg
    from psycopg.types.json import Jsonb

    identifier = uuid4().hex * 2
    payload = dict(
        challenge_id=identifier,
        phone_hash=uuid4().hex * 2,
        purpose="LOGIN",
        browser_hash="b" * 64,
        client_hash=uuid4().hex * 2,
        code_hash="c" * 64,
    )

    def rpc(op, value):
        with psycopg.connect(DSN) as c:
            c.execute("SET ROLE huahai_admin_login")
            return c.execute("SELECT admin_rpc.phone_challenge(%s,%s)", (op, Jsonb(value))).fetchone()[0]

    assert rpc("request", payload) == {}
    assert rpc("delivery", dict(challenge_id=identifier, success=True)) == {}
    for field in ("purpose", "browser_hash", "client_hash", "code_hash", "challenge_id"):
        for missing in (None, "", "missing"):
            invalid = dict(payload)
            if missing == "missing":
                invalid.pop(field)
            else:
                invalid[field] = missing
            assert rpc("verify", invalid).get("error"), (field, missing)
    verified = rpc("verify", payload)
    assert verified["proof_id"]
    with psycopg.connect(DSN) as c:
        c.execute("SET ROLE huahai_admin_login")
        result = c.execute(
            "SELECT admin_rpc.phone_identity(%s,%s)",
            (
                "begin",
                Jsonb(dict(phone_hash=payload["phone_hash"], token_hash="a" * 64, browser_hash="b" * 64)),
            ),
        ).fetchone()[0]
        assert result["error"] == "PHONE_PROOF_REQUIRED"


def test_phone_migration_reapply_is_atomic_and_contract_detects_guard():
    from pathlib import Path

    import psycopg

    migration = (
        (Path(__file__).resolve().parents[2] / "sql/postgresql/phone_auth/001_phone_auth.sql")
        .resolve()
        .read_text()
    )
    assert migration.count("BEGIN;") == 1 and migration.count("COMMIT;") == 1
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute(migration)
        c.execute(migration)
        assert c.execute("SELECT admin_rpc.phone_contract()").fetchone()[0]["complete"]
        # This insert must roll back when an injected late migration failure occurs.
        marker = str(uuid4())
        bad = migration.replace(
            "COMMIT;", f"INSERT INTO iam.phone_budgets VALUES('{marker}','{{}}'); SELECT 1/0; COMMIT;"
        )
        with pytest.raises(psycopg.errors.DivisionByZero):
            c.execute(bad)
        c.execute("ROLLBACK")
        assert (
            c.execute("SELECT count(*) FROM iam.phone_budgets WHERE budget_key=%s", (marker,)).fetchone()[0]
            == 0
        )
        c.execute("BEGIN")
        c.execute("ALTER TABLE iam.change_requests DISABLE TRIGGER phone_invitation_apply_guard")
        assert not c.execute("SELECT admin_rpc.phone_contract()").fetchone()[0]["complete"]
        c.execute("ROLLBACK")


def test_phone_change_requires_fresh_independent_mfa_even_with_assurance():
    import psycopg
    from psycopg.types.json import Jsonb

    uid, sid = str(uuid4()), str(uuid4())
    session_hash, stepup, phone_hash = [uuid4().hex * 2 for _ in range(3)]
    with psycopg.connect(DSN) as c:
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,%s,'change-phone','$argon2id$unusable','ACTIVE','ENROLLED')",
            (uid, uid),
        )
        c.execute(
            "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,"
            "issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance,user_version) "  # noqa: E501
            "VALUES(%s,%s,%s,%s,%s,now(),now(),now()+interval '1 hour',now()+interval '2 hour',now(),'TOTP',1)",  # noqa: E501
            (sid, sid, uid, session_hash, "a" * 64),
        )
        c.execute(
            "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) VALUES(%s,%s,%s,now())",  # noqa: E501
            (session_hash, sid, "a" * 64),
        )
        c.execute(
            "INSERT INTO iam.mfa_challenges(challenge_hash,user_id,created_at,expires_at,consumed_at) "
            "VALUES(%s,%s,now(),now()+interval '5 minutes',now())",
            (stepup, uid),
        )

    def attempt(extra):
        proof = str(uuid4())
        with psycopg.connect(DSN) as c:
            c.execute(
                "INSERT INTO iam.phone_proofs(proof_id,phone_hash,purpose,browser_hash) "
                "VALUES(%s,%s,'CHANGE_PHONE','browser')",
                (proof, phone_hash),
            )
        with psycopg.connect(DSN) as c:
            c.execute("SET ROLE huahai_admin_login")
            return c.execute(
                "SELECT admin_rpc.phone_identity(%s,%s)",
                (
                    "change_phone",
                    Jsonb(
                        dict(
                            user_id=uid,
                            session_hash=session_hash,
                            phone_hash=phone_hash,
                            proof_id=proof,
                            **extra,
                        )
                    ),
                ),
            ).fetchone()[0]

    assert attempt({})["error"] == "AUTH_MFA_REQUIRED"
    assert attempt({"mfa_challenge_hash": stepup}) == {}
    with psycopg.connect(DSN) as c:
        assert c.execute(
            "SELECT revoked_at IS NOT NULL FROM iam.admin_sessions WHERE session_id=%s", (sid,)
        ).fetchone()[0]
        assert (
            c.execute(
                "SELECT count(*) FROM iam.phone_used_stepups WHERE challenge_hash=%s", (stepup,)
            ).fetchone()[0]
            == 1
        )
