"""Approval RPC tests use real scoped admin login and a disposable full-chain DB."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import actor_repo as base_actor_repo  # noqa: F401
from test_mqtt_admin_postgres import mqtt_admin_db as db, mqtt_legacy_db  # noqa: F401

from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def actor_repo(db, role="STATION_OPERATOR"):
    repo, station, gateway = base_actor_repo(db)
    if role == "STATION_OPERATOR":
        return repo, station, gateway
    token = repo.repository._current_token_hash.get()
    session = repo.repository.resolve_session(token, datetime.now(UTC)).session
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=%s", (session.user_id,))
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
            (session.user_id, role),
        )
        version = c.execute(
            "SELECT version FROM iam.admin_users WHERE user_id=%s", (session.user_id,)
        ).fetchone()[0]
    session = replace(
        session,
        session_id=str(uuid4()),
        family_id=str(uuid4()),
        user_version=version,
        token_hash=uuid4().hex * 2,
        csrf_hash=uuid4().hex * 2,
        mfa_assurance=True,
    )
    repo.repository.create_session(session)
    repo.repository.resolve_session(session.token_hash, datetime.now(UTC))
    return repo, station, gateway


def submit(repo, station, gateway, key="a"):
    return repo.request(
        dict(station_id=station, gateway_id=gateway, action="ENROLL", expected_version=0, reason="联调申请"),
        key * 64,
        str(uuid4()),
    )


def review(repo, station, request, decision="APPROVE", version=1, key="b", note="复核通过"):
    return repo.review(request, decision, version, note, key * 64, str(uuid4()))


def cancel(repo, station, request, version=1, key="c"):
    return repo.cancel(request, version, key * 64, str(uuid4()))


def test_approval_audited_idempotent_and_not_provisioned(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    result = review(reviewer, station, requested["id"])
    assert result["status"] == "APPROVED" and result["version"] == 2
    assert result["approved_expires_at"] is not None
    assert review(reviewer, station, requested["id"])["replayed"] is True
    with pytest.raises(MetadataRepositoryError, match=".") as exc:
        review(reviewer, station, requested["id"], note="不同意见")
    assert exc.value.reason_code == "IDEMPOTENCY_CONFLICT"
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.mqtt_identities").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM iot.audit_logs WHERE action='mqtt.approve'").fetchone()[0] == 1
    with pytest.raises(MetadataRepositoryError) as exc:
        submit(applicant, station, gateway, "d")
    assert exc.value.reason_code == "MQTT_REQUEST_PENDING"


def test_self_review_foreign_cancel_and_stale_versions_rejected(db):
    applicant, station, gateway = actor_repo(db, "ORG_ADMIN")
    requested = submit(applicant, station, gateway)
    with pytest.raises(MetadataRepositoryError) as exc:
        review(applicant, station, requested["id"])
    assert exc.value.reason_code == "MQTT_REVIEW_FORBIDDEN"
    other, _, _ = actor_repo(db, "ORG_ADMIN")
    with pytest.raises(MetadataRepositoryError) as exc:
        cancel(other, station, requested["id"])
    assert exc.value.reason_code == "MQTT_REVIEW_FORBIDDEN"
    with pytest.raises(MetadataRepositoryError) as exc:
        review(other, station, requested["id"], version=9)
    assert exc.value.reason_code == "VERSION_CONFLICT"
    result = cancel(applicant, station, requested["id"])
    assert result["status"] == "CANCELLED"
    assert cancel(applicant, station, requested["id"])["replayed"]
    submit(applicant, station, gateway, "f")


def test_rejection_and_worker_column_privilege(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    assert review(reviewer, station, requested["id"], "REJECT")["status"] == "REJECTED"
    with psycopg.connect(db[0]) as c:
        c.execute("SET ROLE huahai_mqtt_provisioner")
        assert c.execute("SELECT count(*) FROM iot.mqtt_admin_requests").fetchone()[0] == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE iot.mqtt_admin_requests SET reviewer_id=actor_id")
    with psycopg.connect(db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE iot.mqtt_admin_requests SET status='APPLIED'")


def test_source_checked_again_on_approval(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.stations SET source_type='ADMIN_MANAGED',data_truth='FIELD_UNVERIFIED' "
            "WHERE station_id=%s",
            (station,),
        )
    with pytest.raises(MetadataRepositoryError) as exc:
        review(reviewer, station, requested["id"])
    assert exc.value.reason_code == "MQTT_SOURCE_POLICY_FORBIDDEN"


def test_worker_cannot_forge_approval_and_scope_rpc_is_filtered(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    with psycopg.connect(db[0]) as c:
        c.execute("SET ROLE huahai_mqtt_provisioner")
        with pytest.raises(psycopg.errors.RaiseException, match="MQTT_ACTION_UNAVAILABLE"):
            c.execute("UPDATE iot.mqtt_admin_requests SET status='APPROVED'")
    scope = applicant.repository._protected_rpc(
        "gateway.read", "SELECT admin_rpc.mqtt_request_scope(%s::uuid)", (requested["id"],)
    )
    assert str(scope) == station
    with pytest.raises(MetadataRepositoryError) as exc:
        applicant.repository._protected_rpc(
            "gateway.read", "SELECT admin_rpc.mqtt_request_scope(%s::uuid)", (str(uuid4()),)
        )
    assert exc.value.reason_code == "RESOURCE_NOT_FOUND"


def test_applying_cannot_cancel(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    review(reviewer, station, requested["id"])
    with psycopg.connect(db[0]) as c:
        c.execute("SET ROLE huahai_mqtt_provisioner")
        c.execute("UPDATE iot.mqtt_admin_requests SET status='APPLYING',version=3")
    with pytest.raises(MetadataRepositoryError) as exc:
        cancel(applicant, station, requested["id"], version=3)
    assert exc.value.reason_code == "MQTT_ACTION_UNAVAILABLE"


def test_stale_credential_cannot_approve(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    with psycopg.connect(db[0]) as c:
        c.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,"
            "status,sync_status,expires_at) SELECT gateway_id,node_id,'test','test',1,"
            "'ACTIVE','SYNCED',now()+interval '1 day' FROM iot.gateways WHERE gateway_id=%s",
            (gateway,),
        )
    with pytest.raises(MetadataRepositoryError) as exc:
        review(reviewer, station, requested["id"])
    assert exc.value.reason_code == "VERSION_CONFLICT"


@pytest.mark.parametrize("terminal", ["CANCELLED", "REJECTED", "APPLIED", "FAILED"])
def test_worker_cannot_resurrect_terminal_request(db, terminal):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    if terminal == "REJECTED":
        review(reviewer, station, requested["id"], "REJECT")
    else:
        review(reviewer, station, requested["id"])
        if terminal == "CANCELLED":
            cancel(applicant, station, requested["id"], version=2)
        else:
            with psycopg.connect(db[0]) as c:
                c.execute("SET ROLE huahai_mqtt_provisioner")
                c.execute("UPDATE iot.mqtt_admin_requests SET status='APPLYING',version=3")
                c.execute("UPDATE iot.mqtt_admin_requests SET status=%s,version=4", (terminal,))
    with psycopg.connect(db[0]) as c:
        c.execute("SET ROLE huahai_mqtt_provisioner")
        with pytest.raises(psycopg.errors.RaiseException, match="MQTT_ACTION_UNAVAILABLE"):
            c.execute("UPDATE iot.mqtt_admin_requests SET status='APPLYING',version=version+1")


def test_approved_gateway_binding_frozen_until_cancelled(db):
    applicant, station, gateway = actor_repo(db)
    requested = submit(applicant, station, gateway)
    reviewer, _, _ = actor_repo(db, "ORG_ADMIN")
    review(reviewer, station, requested["id"])
    with (
        psycopg.connect(db[0]) as c,
        pytest.raises(psycopg.errors.RaiseException, match="MQTT_GATEWAY_BINDING_FROZEN"),
    ):
        c.execute("UPDATE iot.gateways SET node_id='changed-node' WHERE gateway_id=%s", (gateway,))
    with (
        psycopg.connect(db[0]) as c,
        pytest.raises(psycopg.errors.RaiseException, match="MQTT_GATEWAY_BINDING_FROZEN"),
    ):
        c.execute(
            "UPDATE iot.gateways SET station_id=(SELECT station_id FROM iot.stations "
            "WHERE station_id<>%s LIMIT 1) WHERE gateway_id=%s",
            (station, gateway),
        )
    cancel(applicant, station, requested["id"], version=2)
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.gateways SET node_id='changed-node' WHERE gateway_id=%s", (gateway,))
