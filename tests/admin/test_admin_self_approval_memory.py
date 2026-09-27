from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import (
    AdminUser,
    MetricChangeAction,
    MetricDirectionDomain,
    SecurityAuditEvent,
    SystemRole,
)
from huahai_iot_admin.repository import InMemoryAdminRepository


def command(actor_id: str, action: str, nonce: str) -> WriteCommand:
    return WriteCommand(
        actor_id=actor_id,
        route_key=f"{action}|named-admin-self-approval",
        request_hash=hashlib.sha256(f"request:{nonce}".encode()).hexdigest(),
        idempotency_key_hash=hashlib.sha256(f"key:{nonce}".encode()).hexdigest(),
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor_id,
            action=action,
            target_hint="synthetic-admin-self-approval",
            result="SUCCESS",
            reason_code="ADMIN_SELF_APPROVAL_TEST",
            occurred_at=datetime.now(UTC),
            remote_address="127.0.0.1",
        ),
    )


def create(repo: InMemoryAdminRepository, actor_id: str, code: int):
    return repo.create_metric_change_request(
        action=MetricChangeAction.ADD,
        code=code,
        direction_domain=MetricDirectionDomain.STATION_REPORT,
        name=f"Synthetic reference register {code}",
        unit="raw",
        value_type="NUMBER",
        recommended_interval_seconds=30,
        display_interval_seconds=30,
        valid_min=0,
        valid_max=65535,
        allowed_station_types=(),
        registry_status="ACTIVE",
        protocol_version="synthetic-v1",
        metadata={},
        source_document_ref="synthetic unit test, no physical sensor",
        compatibility_plan=None,
        schema_change_required=False,
        base_version=0,
        actor_id=actor_id,
        at=datetime.now(UTC),
        command=command(actor_id, "metric.change.create", f"create-{code}"),
    ).value


def review(repo: InMemoryAdminRepository, actor_id: str, candidate):
    return repo.review_metric_change_request(
        candidate.request_id,
        expected_version=candidate.version,
        decision="APPROVED",
        reviewer_id=actor_id,
        supplied_payload_hash=candidate.payload_hash,
        supplied_object_hash=candidate.object_hash,
        supplied_scope_hash=candidate.scope_hash,
        base_version=0,
        at=datetime.now(UTC),
        command=command(actor_id, "metric.change.review", f"review-{candidate.code}"),
    ).value


def test_named_admin_can_self_review_and_ordinary_reviewer_cannot() -> None:
    repo = InMemoryAdminRepository(
        users=[
            AdminUser("root-id", "admin", "Admin", "$argon2id$test",
                frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
                totp_secret="synthetic-totp-secret", mfa_enabled=True),
            AdminUser("ordinary-id", "reviewer", "Reviewer", "$argon2id$test",
                frozenset({SystemRole.REVIEWER})),
        ]
    )
    own = review(repo, "root-id", create(repo, "root-id", 41312))
    repo.apply_metric_change_request(
        own.request_id,
        expected_version=own.version,
        actor_id="root-id",
        supplied_payload_hash=own.payload_hash,
        supplied_object_hash=own.object_hash,
        supplied_scope_hash=own.scope_hash,
        at=datetime.now(UTC),
        command=command("root-id", "metric.change.apply", "apply-41312"),
    )
    assert repo.get_metric_change_request(own.request_id).status.value == "APPLIED"

    ordinary = create(repo, "ordinary-id", 41313)
    with pytest.raises(MetadataRepositoryError) as caught:
        review(repo, "ordinary-id", ordinary)
    assert caught.value.reason_code == "METRIC_SELF_REVIEW_FORBIDDEN"
