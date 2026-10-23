from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from huahai_iot.advice import DataQuality
from huahai_iot_admin import (
    AdminJobStatus,
    AdminSettings,
    AdminUser,
    DataTruth,
    InMemoryAdminRepository,
    ObservationFactRecord,
    OrganizationRecord,
    StationRecord,
    SystemRole,
    create_admin_app,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.security import canonical_json_hash, token_hash

ORIGIN = "https://phase5-governance.test"
NOW = datetime(2026, 9, 2, 17, 0, tzinfo=UTC)
PASSWORD = hash_admin_password("phase-five-governance-password")


def _user(user_id: str, role: SystemRole) -> AdminUser:
    high = role in {
        SystemRole.PLATFORM_SUPER_ADMIN,
        SystemRole.REVIEWER,
    }
    return AdminUser(
        user_id=user_id,
        login_name=user_id,
        display_name=user_id,
        password_hash=PASSWORD,
        roles=frozenset({role}),
        organization_scopes=frozenset({"org-test"}),
        station_scopes=frozenset({"station-test"}),
        mfa_enabled=high,
        totp_secret="JBSWY3DPEHPK3PXP" if high else None,
    )


def _repo() -> InMemoryAdminRepository:
    organization = OrganizationRecord(
        "org-test",
        "测试组织",
        "ACTIVE",
        DataTruth.TEST_ONLY,
        "TEST_GENERATOR",
        "测试数据（非现场传感器事实）",
        False,
    )
    station = StationRecord(
        "station-test",
        "org-test",
        "TEST-STATION",
        "测试基地",
        "ACTIVE",
        "TEST_GENERATOR",
        DataTruth.TEST_ONLY,
        "测试数据（非现场传感器事实）",
        False,
    )
    observation = ObservationFactRecord(
        event_id="test-event",
        ingest_message_id="test-message",
        station_id="station-test",
        gateway_id="gateway-test",
        sensor_id="sensor-test",
        metric_code=41206,
        observed_at=NOW - timedelta(minutes=10),
        value_text="5.8",
        source_type="TEST_GENERATOR",
        quality=DataQuality.GOOD,
        time_source="SERVER_RECEIVE",
        trace_id="trace-test",
        import_batch="import-20260902",
    )
    return InMemoryAdminRepository(
        users=[
            _user("maker", SystemRole.REVIEWER),
            _user("checker", SystemRole.REVIEWER),
            _user("platform", SystemRole.PLATFORM_SUPER_ADMIN),
            _user("auditor", SystemRole.AUDITOR),
            _user("viewer", SystemRole.VIEWER),
        ],
        organizations=[organization],
        stations=[station],
        observations=[observation],
    )


def _field_repo(
    *,
    source_type: str = "DEVICE",
    scope_verified: bool = True,
    fact_verified: bool = True,
) -> InMemoryAdminRepository:
    truth = DataTruth.FIELD_VERIFIED if scope_verified else DataTruth.FIELD_UNVERIFIED
    organization = OrganizationRecord(
        "org-test",
        "现场组织",
        "ACTIVE",
        truth,
        "ADMIN_MANAGED",
        "现场验证" if scope_verified else "现场未验证",
        scope_verified,
    )
    station = StationRecord(
        "station-test",
        "org-test",
        "FIELD-STATION",
        "现场基地",
        "ACTIVE",
        "ADMIN_MANAGED",
        truth,
        "现场验证" if scope_verified else "现场未验证",
        scope_verified,
    )
    observation = ObservationFactRecord(
        event_id="field-event",
        ingest_message_id="field-message",
        station_id="station-test",
        gateway_id="gateway-field",
        sensor_id="sensor-field",
        metric_code=41206,
        observed_at=NOW - timedelta(minutes=5),
        value_text="6.2",
        source_type=source_type,
        quality=DataQuality.GOOD,
        time_source="DEVICE_RTC" if source_type == "DEVICE" else "BACKFILL",
        trace_id="trace-field",
        field_verified=fact_verified,
    )
    return InMemoryAdminRepository(
        users=[_user("auditor", SystemRole.AUDITOR)],
        organizations=[organization],
        stations=[station],
        observations=[observation],
    )


def _client(repo: InMemoryAdminRepository, user_id: str) -> tuple[TestClient, dict[str, str]]:
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
    )
    user = repo.get_user(user_id)
    assert user is not None
    raw_token, csrf = f"token-{uuid4().hex}", f"csrf-{uuid4().hex}"
    repo.create_session(
        AdminSession(
            uuid4().hex,
            uuid4().hex,
            user.user_id,
            user.version,
            token_hash(raw_token),
            token_hash(csrf),
            NOW,
            NOW,
            NOW + timedelta(hours=1),
            NOW + timedelta(hours=8),
            NOW,
            user.requires_mfa,
        )
    )
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, raw_token)
    return client, {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def _headers(base: dict[str, str], key: str) -> dict[str, str]:
    return {**base, "Idempotency-Key": key}


def _metric_payload(**changes: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "action": "CHANGE",
        "code": 41206,
        "direction_domain": "STATION_REPORT",
        "name": "溶解氧",
        "unit": "mg/L",
        "value_type": "NUMBER",
        "recommended_interval_seconds": 300,
        "display_interval_seconds": 300,
        "valid_min": 0,
        "valid_max": 50,
        "allowed_station_types": ["AQUACULTURE"],
        "registry_status": "ACTIVE",
        "protocol_version": "v2.2-candidate",
        "metadata": {"semantic_revision": "candidate-only"},
        "source_document_ref": "protocol-change-41206-v2",
        "compatibility_plan": "Keep unit and measurement identity; revise future interval and sanity only.",
        "schema_change_required": False,
        "base_version": 1,
    }
    payload.update(changes)
    return payload


def test_metric_direction_reserved_domain_and_schema_work_fail_closed() -> None:
    repo = _repo()
    maker, headers = _client(repo, "maker")

    wrong_direction = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(headers, "wrong-direction"),
        json=_metric_payload(code=30212, direction_domain="STATION_REPORT", action="ADD", base_version=0),
    )
    assert wrong_direction.status_code == 422
    assert wrong_direction.json()["error"]["reason_code"] == "METRIC_DIRECTION_DOMAIN_MISMATCH"

    debug_production = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(headers, "debug-production"),
        json=_metric_payload(
            code=40199,
            action="ADD",
            base_version=0,
            registry_status="ACTIVE",
            compatibility_plan=None,
        ),
    )
    assert debug_production.status_code == 422
    assert (
        debug_production.json()["error"]["reason_code"]
        == "METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN"
    )

    schema_work = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(headers, "schema-work"),
        json=_metric_payload(schema_change_required=True),
    )
    assert schema_work.status_code == 422
    assert schema_work.json()["error"]["reason_code"] == "METRIC_DDL_FORBIDDEN"

    viewer, viewer_headers = _client(repo, "viewer")
    role_denied = viewer.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(viewer_headers, "viewer-change"),
        json=_metric_payload(),
    )
    assert role_denied.status_code == 403
    reasons = {event.reason_code for event in repo.list_audit_events()}
    assert {"METRIC_DIRECTION_DOMAIN_MISMATCH", "METRIC_DDL_FORBIDDEN", "ROLE_FORBIDDEN"} <= reasons


@pytest.mark.parametrize(
    ("field", "raw_number"),
    (("metadata", "NaN"), ("valid_max", "Infinity")),
)
def test_metric_non_finite_json_is_422_without_request_success_or_idempotency_side_effect(
    field: str, raw_number: str
) -> None:
    repo = _repo()
    maker, headers = _client(repo, "maker")
    payload = _metric_payload()
    if field == "metadata":
        payload["metadata"] = {"nested": {"unsafe": "PLACEHOLDER"}}
    else:
        payload[field] = "PLACEHOLDER"
    raw = json.dumps(payload, ensure_ascii=False).replace('"PLACEHOLDER"', raw_number)
    invalid = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers={
            **_headers(headers, f"nonfinite-{field}"),
            "Content-Type": "application/json",
        },
        content=raw,
    )
    assert invalid.status_code == 422
    assert repo.list_metric_change_requests() == []
    reasons = [event.reason_code for event in repo.list_audit_events()]
    assert "METRIC_CHANGE_SUBMITTED" not in reasons
    assert "REQUEST_INVALID" in reasons

    valid_reuse = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(headers, f"nonfinite-{field}"),
        json=_metric_payload(),
    )
    assert valid_reuse.status_code == 201, valid_reuse.text
    assert len(repo.list_metric_change_requests()) == 1


def test_metric_change_is_versioned_exactly_bound_registry_only_and_not_reusable() -> None:
    repo = _repo()
    before = repo.get_current_metric_version(41206)
    assert before is not None and before.version_no == 1 and before.unit == "mg/L"
    assert before.source_document_ref == "pre-004 runtime snapshot; requires source reconciliation"
    assert before.recommended_interval_seconds is None
    assert before.display_interval_seconds is None
    assert before.valid_min is None and before.valid_max is None
    maker, maker_headers = _client(repo, "maker")
    created_response = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(maker_headers, "metric-create"),
        json=_metric_payload(),
    )
    assert created_response.status_code == 201, created_response.text
    created = created_response.json()["data"]
    assert created["proposed_version"]["version_no"] == 2

    self_review = maker.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/review",
        headers=_headers(maker_headers, "metric-self-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "payload_hash": created["payload_hash"],
            "object_hash": created["object_hash"],
            "scope_hash": created["scope_hash"],
            "base_version": 1,
        },
    )
    assert self_review.status_code == 403

    checker, checker_headers = _client(repo, "checker")
    reviewed_response = checker.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/review",
        headers=_headers(checker_headers, "metric-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "payload_hash": created["payload_hash"],
            "object_hash": created["object_hash"],
            "scope_hash": created["scope_hash"],
            "base_version": 1,
        },
    )
    assert reviewed_response.status_code == 200, reviewed_response.text
    reviewed = reviewed_response.json()["data"]

    reviewer_cannot_apply = checker.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/apply",
        headers=_headers(checker_headers, "metric-apply"),
        json={
            "version": 2,
            "payload_hash": reviewed["payload_hash"],
            "object_hash": reviewed["object_hash"],
            "scope_hash": reviewed["scope_hash"],
        },
    )
    assert reviewer_cannot_apply.status_code == 403
    assert reviewer_cannot_apply.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"

    platform, platform_headers = _client(repo, "platform")
    applied_response = platform.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/apply",
        headers=_headers(platform_headers, "metric-apply-platform"),
        json={
            "version": 2,
            "payload_hash": reviewed["payload_hash"],
            "object_hash": reviewed["object_hash"],
            "scope_hash": reviewed["scope_hash"],
        },
    )
    assert applied_response.status_code == 200, applied_response.text
    applied = applied_response.json()["data"]
    assert applied["registry_only"] is True
    assert applied["schema_statements_executed"] == 0
    assert applied["metric_version"]["version_no"] == 2

    after = repo.get_current_metric_version(41206)
    assert after is not None and after.version_no == 2 and after.unit == "mg/L"
    history = repo.list_metric_versions(41206)
    assert len(history) == 2
    assert history[0].unit == "mg/L"
    assert history[0].effective is False and history[0].status == "SUPERSEDED"
    assert history[1].effective is True and history[1].status == "EFFECTIVE"
    assert sum(item.effective for item in history) == 1

    reused = platform.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/apply",
        headers=_headers(platform_headers, "metric-apply-new-key"),
        json={
            "version": 3,
            "payload_hash": reviewed["payload_hash"],
            "object_hash": reviewed["object_hash"],
            "scope_hash": reviewed["scope_hash"],
        },
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["reason_code"] == "METRIC_REQUEST_NOT_APPROVED"

    paths = create_admin_app(repository=repo).openapi()["paths"]
    assert f"{API_PREFIX}/metrics/{{code}}" not in paths


def test_debug_metric_stays_test_only_until_safe_deprecation() -> None:
    repo = _repo()
    maker, maker_headers = _client(repo, "maker")
    checker, checker_headers = _client(repo, "checker")
    platform, platform_headers = _client(repo, "platform")

    add_payload = _metric_payload(
        action="ADD",
        code=40199,
        base_version=0,
        name="自定义诊断包",
        unit="json",
        value_type="JSON",
        recommended_interval_seconds=None,
        display_interval_seconds=None,
        valid_min=None,
        valid_max=None,
        allowed_station_types=[],
        registry_status="TEST_ONLY",
        metadata={"debug_reserved": True},
        source_document_ref="v2.1 xx90-xx99 debug reservation",
        compatibility_plan=None,
    )
    created = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(maker_headers, "debug-add"),
        json=add_payload,
    ).json()["data"]
    reviewed = checker.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/review",
        headers=_headers(checker_headers, "debug-add-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "payload_hash": created["payload_hash"],
            "object_hash": created["object_hash"],
            "scope_hash": created["scope_hash"],
            "base_version": 0,
        },
    ).json()["data"]
    applied = platform.post(
        f"{API_PREFIX}/metric-change-requests/{created['request_id']}/apply",
        headers=_headers(platform_headers, "debug-add-apply"),
        json={
            "version": 2,
            "payload_hash": reviewed["payload_hash"],
            "object_hash": reviewed["object_hash"],
            "scope_hash": reviewed["scope_hash"],
        },
    )
    assert applied.status_code == 200, applied.text
    assert repo.get_current_metric_version(40199).registry_status == "TEST_ONLY"

    deprecate_payload = {
        **add_payload,
        "action": "DEPRECATE",
        "base_version": 1,
        "compatibility_plan": "Stop accepting this debug packet; retain history.",
    }
    deprecated_request = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(maker_headers, "debug-deprecate"),
        json=deprecate_payload,
    )
    assert deprecated_request.status_code == 201, deprecated_request.text
    deprecated = deprecated_request.json()["data"]
    assert deprecated["proposed_version"]["registry_status"] == "DEPRECATED"
    reviewed_deprecation = checker.post(
        f"{API_PREFIX}/metric-change-requests/{deprecated['request_id']}/review",
        headers=_headers(checker_headers, "debug-deprecate-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "payload_hash": deprecated["payload_hash"],
            "object_hash": deprecated["object_hash"],
            "scope_hash": deprecated["scope_hash"],
            "base_version": 1,
        },
    ).json()["data"]
    final = platform.post(
        f"{API_PREFIX}/metric-change-requests/{deprecated['request_id']}/apply",
        headers=_headers(platform_headers, "debug-deprecate-apply"),
        json={
            "version": 2,
            "payload_hash": reviewed_deprecation["payload_hash"],
            "object_hash": reviewed_deprecation["object_hash"],
            "scope_hash": reviewed_deprecation["scope_hash"],
        },
    )
    assert final.status_code == 200, final.text
    current = repo.get_current_metric_version(40199)
    assert current.registry_status == "DEPRECATED"
    assert current.production_eligible is False
    assert sum(item.effective for item in repo.list_metric_versions(40199)) == 1

    forbidden_active = maker.post(
        f"{API_PREFIX}/metric-change-requests",
        headers=_headers(maker_headers, "debug-reactivate"),
        json={
            **add_payload,
            "action": "CHANGE",
            "base_version": 2,
            "registry_status": "ACTIVE",
            "compatibility_plan": "unsafe attempt",
        },
    )
    assert forbidden_active.status_code == 422
    assert (
        forbidden_active.json()["error"]["reason_code"]
        == "METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN"
    )


def test_test_generator_export_is_deterministic_async_and_never_claims_external_success() -> None:
    repo = _repo()
    auditor, headers = _client(repo, "auditor")
    payload = {
        "export_kind": "CREDIT_EVIDENCE",
        "organization_id": "org-test",
        "station_id": "station-test",
        "time_from": (NOW - timedelta(hours=1)).isoformat(),
        "time_to": (NOW + timedelta(hours=1)).isoformat(),
        "production_claim": False,
    }
    created_response = auditor.post(
        f"{API_PREFIX}/audit-exports",
        headers=_headers(headers, "export-create"),
        json=payload,
    )
    assert created_response.status_code == 202, created_response.text
    created = created_response.json()["data"]
    assert created["status"] == "PENDING"
    assert created["artifact"]["classification"] == "TEST_ONLY"
    assert created["artifact"]["production_attestation_eligible"] is False
    assert created["artifact"]["oss_upload_status"] == "NOT_ATTEMPTED"
    assert created["artifact"]["signature_status"] == "NOT_CONFIGURED"
    assert created["artifact"]["oss_object_ref"] is None
    assert created["artifact"]["signature"] is None

    replay = auditor.post(
        f"{API_PREFIX}/audit-exports",
        headers=_headers(headers, "export-create"),
        json=payload,
    )
    assert replay.status_code == 202
    assert replay.json()["data"]["job_id"] == created["job_id"]
    assert (
        replay.json()["data"]["artifact"]["manifest_sha256"]
        == created["artifact"]["manifest_sha256"]
    )

    completed = repo.run_pending_export_job(created["job_id"], at=NOW)
    assert completed.status is AdminJobStatus.SUCCEEDED
    detail = auditor.get(f"{API_PREFIX}/system/jobs/{created['job_id']}")
    assert detail.status_code == 200, detail.text
    artifact = detail.json()["data"]["artifact"]
    assert canonical_json_hash(artifact["manifest"]) == artifact["manifest_sha256"]
    assert artifact["manifest"]["source_disclosure"].startswith("TEST_GENERATOR")
    assert artifact["manifest"]["external_operations"] == {
        "oss_upload_attempted": False,
        "signature_created": False,
        "attestation_submitted": False,
    }

    forbidden = auditor.post(
        f"{API_PREFIX}/audit-exports",
        headers=_headers(headers, "export-production-claim"),
        json={**payload, "production_claim": True},
    )
    assert forbidden.status_code == 409
    assert (
        forbidden.json()["error"]["reason_code"]
        == "TEST_DATA_PRODUCTION_ATTESTATION_FORBIDDEN"
    )


@pytest.mark.parametrize("source_type", ["DEVICE", "MANUAL", "LAB"])
def test_credit_export_production_eligibility_requires_verified_scope_and_allowed_facts(
    source_type: str,
) -> None:
    repo = _field_repo(source_type=source_type)
    auditor, headers = _client(repo, "auditor")
    response = auditor.post(
        f"{API_PREFIX}/audit-exports",
        headers=_headers(headers, f"verified-{source_type}"),
        json={
            "export_kind": "CREDIT_EVIDENCE",
            "organization_id": "org-test",
            "station_id": "station-test",
            "time_from": (NOW - timedelta(hours=1)).isoformat(),
            "time_to": (NOW + timedelta(hours=1)).isoformat(),
            "production_claim": True,
        },
    )
    assert response.status_code == 202, response.text
    artifact = response.json()["data"]["artifact"]
    assert artifact["classification"] == "PRODUCTION_EVIDENCE_CANDIDATE"
    assert artifact["production_attestation_eligible"] is True


@pytest.mark.parametrize(
    ("repo", "classification"),
    (
        (_field_repo(scope_verified=False), "FIELD_UNVERIFIED"),
        (_field_repo(fact_verified=False), "FIELD_UNVERIFIED"),
        (_field_repo(source_type="AI_DERIVED"), "AI_DERIVED_UNVERIFIED"),
    ),
)
def test_credit_export_unverified_or_ai_facts_are_explicitly_nonproduction(
    repo: InMemoryAdminRepository, classification: str
) -> None:
    auditor, headers = _client(repo, "auditor")
    payload = {
        "export_kind": "CREDIT_EVIDENCE",
        "organization_id": "org-test",
        "station_id": "station-test",
        "time_from": (NOW - timedelta(hours=1)).isoformat(),
        "time_to": (NOW + timedelta(hours=1)).isoformat(),
        "production_claim": False,
    }
    created = auditor.post(
        f"{API_PREFIX}/audit-exports",
        headers=_headers(headers, f"classify-{classification}"),
        json=payload,
    )
    assert created.status_code == 202, created.text
    artifact = created.json()["data"]["artifact"]
    assert artifact["classification"] == classification
    assert artifact["production_attestation_eligible"] is False

    denied = auditor.post(
        f"{API_PREFIX}/audit-exports",
        headers=_headers(headers, f"claim-{classification}"),
        json={**payload, "production_claim": True},
    )
    assert denied.status_code == 409
    assert (
        denied.json()["error"]["reason_code"]
        == "EVIDENCE_PRODUCTION_ATTESTATION_FORBIDDEN"
    )


def test_td_cleanup_requires_exact_bounded_plan_and_remains_dry_run_only() -> None:
    repo = _repo()
    platform, headers = _client(repo, "platform")
    base = {
        "organization_id": "org-test",
        "station_id": "station-test",
        "gateway_id": "gateway-test",
        "sensor_id": "sensor-test",
        "metric_code": 41206,
        "source_type": "TEST_GENERATOR",
        "trace_id": "trace-test",
        "import_batch": "import-20260902",
    }
    missing_window = platform.post(
        f"{API_PREFIX}/system/td-cleanup-dry-runs",
        headers=_headers(headers, "cleanup-no-time"),
        json=base,
    )
    assert missing_window.status_code == 422
    assert missing_window.json()["error"]["reason_code"] == "CLEANUP_TIME_RANGE_REQUIRED"

    before = repo.list_observations()
    planned = platform.post(
        f"{API_PREFIX}/system/td-cleanup-dry-runs",
        headers=_headers(headers, "cleanup-plan"),
        json={
            **base,
            "time_from": (NOW - timedelta(hours=1)).isoformat(),
            "time_to": (NOW + timedelta(hours=1)).isoformat(),
        },
    )
    assert planned.status_code == 202, planned.text
    job = planned.json()["data"]
    assert job["status"] == "PENDING" and len(job["plan_hash"]) == 64
    plan = job["cleanup_plan"]
    assert plan["organization_id"] == "org-test"
    assert plan["station_id"] == "station-test"
    assert plan["gateway_id"] == "gateway-test"
    assert plan["sensor_id"] == "sensor-test"
    assert plan["metric_code"] == 41206
    assert plan["source_type"] == "TEST_GENERATOR"
    assert plan["trace_id"] == "trace-test"
    assert plan["import_batch"] == "import-20260902"
    assert plan["dry_run_counts"]["tdengine_rows_estimated"] == 1
    assert plan["execution_registered"] is False
    assert plan["destructive_statement_generated"] is False
    assert repo.list_observations() == before

    with pytest.raises(MetadataRepositoryError) as exc_info:
        repo.run_pending_export_job(job["job_id"], at=NOW)
    assert exc_info.value.reason_code == "JOB_EXECUTION_NOT_REGISTERED"
    assert repo.list_observations() == before

    wildcard = platform.post(
        f"{API_PREFIX}/system/td-cleanup-dry-runs",
        headers=_headers(headers, "cleanup-wildcard"),
        json={
            **base,
            "gateway_id": "*",
            "time_from": (NOW - timedelta(hours=1)).isoformat(),
            "time_to": (NOW + timedelta(hours=1)).isoformat(),
        },
    )
    assert wildcard.status_code == 422
    assert wildcard.json()["error"]["reason_code"] == "CLEANUP_SCOPE_NOT_EXACT"

    paths = create_admin_app(repository=repo).openapi()["paths"]
    assert not any("execute" in path or "cleanup-delete" in path for path in paths)
