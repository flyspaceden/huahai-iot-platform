from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    AlertRecord,
    DataTruth,
    InMemoryAdminRepository,
    OrganizationRecord,
    StationRecord,
    SystemRole,
    create_admin_app,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.models import AdminSession, AlertStatus
from huahai_iot_admin.security import token_hash

ORIGIN = "https://admin.test"
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
PASSWORD = hash_admin_password("phase-three-password")


def user(
    user_id: str,
    role: SystemRole,
    *,
    orgs: frozenset[str] = frozenset(),
    stations: frozenset[str] = frozenset(),
) -> AdminUser:
    return AdminUser(
        user_id,
        user_id,
        user_id,
        PASSWORD,
        frozenset({role}),
        orgs,
        stations,
        mfa_enabled=role in {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
        totp_secret="JBSWY3DPEHPK3PXP"
        if role in {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER}
        else None,
    )


def repository() -> InMemoryAdminRepository:
    org_a = OrganizationRecord(
        "org-a", "组织A", "ACTIVE", DataTruth.FIELD_UNVERIFIED, "ADMIN_MANAGED", "管理建档", False
    )
    org_b = OrganizationRecord(
        "org-b", "组织B", "ACTIVE", DataTruth.FIELD_UNVERIFIED, "ADMIN_MANAGED", "管理建档", False
    )
    station_a = StationRecord(
        "station-a",
        "org-a",
        "STA",
        "基地A",
        "ACTIVE",
        "ADMIN_MANAGED",
        DataTruth.FIELD_UNVERIFIED,
        "管理建档",
        False,
    )
    station_b = StationRecord(
        "station-b",
        "org-b",
        "STB",
        "基地B",
        "ACTIVE",
        "ADMIN_MANAGED",
        DataTruth.FIELD_UNVERIFIED,
        "管理建档",
        False,
    )
    return InMemoryAdminRepository(
        users=[
            user("platform", SystemRole.PLATFORM_SUPER_ADMIN),
            user(
                "operator-a",
                SystemRole.STATION_OPERATOR,
                orgs=frozenset({"org-a"}),
                stations=frozenset({"station-a"}),
            ),
            user(
                "operator-b",
                SystemRole.STATION_OPERATOR,
                orgs=frozenset({"org-b"}),
                stations=frozenset({"station-b"}),
            ),
            user(
                "inspector-a",
                SystemRole.INSPECTOR,
                orgs=frozenset({"org-a"}),
                stations=frozenset({"station-a"}),
            ),
            AdminUser(
                "dual-maker",
                "dual-maker",
                "dual-maker",
                PASSWORD,
                frozenset({SystemRole.INSPECTOR, SystemRole.REVIEWER}),
                frozenset({"org-a"}),
                frozenset({"station-a"}),
                mfa_enabled=True,
                totp_secret="JBSWY3DPEHPK3PXP",
            ),
            user(
                "reviewer-a",
                SystemRole.REVIEWER,
                orgs=frozenset({"org-a"}),
                stations=frozenset({"station-a"}),
            ),
            user("viewer-a", SystemRole.VIEWER, orgs=frozenset({"org-a"}), stations=frozenset({"station-a"})),
        ],
        organizations=[org_a, org_b],
        stations=[station_a, station_b],
        alerts=[
            AlertRecord("alert-a", "station-a", "DO_LOW", "HIGH", "DO low", "DEVICE"),
            AlertRecord("alert-b", "station-b", "DO_LOW", "HIGH", "DO low", "DEVICE"),
        ],
    )


def client(repo: InMemoryAdminRepository, user_id: str) -> tuple[TestClient, dict[str, str]]:
    app = create_admin_app(
        repository=repo, settings=AdminSettings(allowed_origins=frozenset({ORIGIN})), now=lambda: NOW
    )
    actor = repo.get_user(user_id)
    assert actor
    token, csrf = f"token-{uuid4().hex}", f"csrf-{uuid4().hex}"
    repo.create_session(
        AdminSession(
            uuid4().hex,
            uuid4().hex,
            actor.user_id,
            actor.version,
            token_hash(token),
            token_hash(csrf),
            NOW,
            NOW,
            NOW + timedelta(hours=1),
            NOW + timedelta(hours=8),
            NOW,
            actor.requires_mfa,
        )
    )
    result = TestClient(app, base_url=ORIGIN)
    result.cookies.set(SESSION_COOKIE, token)
    return result, {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def post_headers(headers: dict[str, str], suffix: str) -> dict[str, str]:
    return {**headers, "Idempotency-Key": suffix}


def create_batch(repo: InMemoryAdminRepository) -> tuple[TestClient, dict[str, str], dict[str, object]]:
    web, headers = client(repo, "operator-a")
    response = web.post(
        f"{API_PREFIX}/batches",
        headers=post_headers(headers, "batch-a"),
        json={"station_id": "station-a", "batch_code": "BATCH-A", "commodity": "鲈鱼"},
    )
    assert response.status_code == 201
    assert response.json()["data"]["status"] == "PLANNED"
    return web, headers, response.json()["data"]


def approve_change(
    maker: TestClient,
    maker_headers: dict[str, str],
    checker: TestClient,
    checker_headers: dict[str, str],
    *,
    key_prefix: str,
    action: str,
    object_type: str,
    object_id: str,
    base_version: int,
    payload: dict[str, object],
) -> dict[str, object]:
    created = maker.post(
        f"{API_PREFIX}/change-requests",
        headers=post_headers(maker_headers, f"{key_prefix}-create"),
        json={
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "base_version": base_version,
            "payload": payload,
        },
    )
    assert created.status_code == 201, created.json()
    request = created.json()["data"]
    submitted = maker.post(
        f"{API_PREFIX}/change-requests/{request['request_id']}/submit",
        headers=post_headers(maker_headers, f"{key_prefix}-submit"),
    )
    assert submitted.status_code == 200, submitted.json()
    reviewed = checker.post(
        f"{API_PREFIX}/change-requests/{request['request_id']}/reviews",
        headers=post_headers(checker_headers, f"{key_prefix}-review"),
        json={"decision": "APPROVE", "payload_hash": request["payload_hash"]},
    )
    assert reviewed.status_code == 200, reviewed.json()
    return request


def test_batch_scope_state_machine_and_single_active_with_concurrent_version_guard() -> None:
    repo = repository()
    web, headers, batch = create_batch(repo)
    cross, cross_headers = client(repo, "operator-b")
    denied = cross.patch(
        f"{API_PREFIX}/batches/BATCH-A",
        headers={**cross_headers, "If-Match": '"1"'},
        json={"commodity": "越权"},
    )
    assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"
    active = web.post(
        f"{API_PREFIX}/batches/BATCH-A/transition",
        headers=post_headers(headers, "batch-active"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert active.status_code == 200
    second = web.post(
        f"{API_PREFIX}/batches",
        headers=post_headers(headers, "batch-b"),
        json={"station_id": "station-a", "batch_code": "BATCH-B", "commodity": "鲫鱼"},
    )
    assert second.status_code == 201
    conflict = web.post(
        f"{API_PREFIX}/batches/BATCH-B/transition",
        headers=post_headers(headers, "batch-b-active"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert (
        conflict.status_code == 409
        and conflict.json()["error"]["reason_code"] == "BATCH_ACTIVE_STATION_CONFLICT"
    )
    assert (
        web.patch(
            f"{API_PREFIX}/batches/BATCH-A",
            headers={**post_headers(headers, "active-patch"), "If-Match": '"2"'},
            json={"commodity": "不可改"},
        ).json()["error"]["reason_code"]
        == "BATCH_PATCH_PLANNED_ONLY"
    )

    repo2 = repository()
    first, first_headers, _ = create_batch(repo2)
    second_client, second_headers = client(repo2, "operator-a")
    gate = Barrier(2)

    def patch(web: TestClient, hdr: dict[str, str], name: str, key: str):
        gate.wait()
        return web.patch(
            f"{API_PREFIX}/batches/BATCH-A",
            headers={**post_headers(hdr, key), "If-Match": '"1"'},
            json={"commodity": name},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda args: patch(*args),
                [
                    (first, first_headers, "甲", "patch-one"),
                    (second_client, second_headers, "乙", "patch-two"),
                ],
            )
        )
    assert sorted(results) == [200, 409]


def test_pending_inspection_maker_checker_hash_binding_immutable_revision_and_no_delete() -> None:
    repo = repository()
    _web, _headers, batch = create_batch(repo)
    maker, maker_headers = client(repo, "inspector-a")
    created = maker.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(maker_headers, "inspection-a"),
        json={"batch_id": batch["batch_id"], "result_payload": {"ph": 7.1}, "source_type": "LAB"},
    )
    assert created.status_code == 201 and created.json()["data"]["status"] == "PENDING"
    data = created.json()["data"]
    checker, checker_headers = client(repo, "reviewer-a")
    approval = approve_change(
        maker,
        maker_headers,
        checker,
        checker_headers,
        key_prefix="inspection",
        action="inspection.finalize",
        object_type="inspection",
        object_id=data["inspection_id"],
        base_version=1,
        payload={"payload_hash": data["payload_hash"], "target_status": "PASS"},
    )
    # A user with both quality permissions still cannot approve their own exact pending record.
    platform, platform_headers = client(repo, "platform")
    self_item = platform.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(platform_headers, "self-inspection"),
        json={"batch_id": batch["batch_id"], "result_payload": {"ph": 7.2}},
    ).json()["data"]
    self_request = platform.post(
        f"{API_PREFIX}/change-requests",
        headers=post_headers(platform_headers, "self-request"),
        json={
            "action": "inspection.finalize",
            "object_type": "inspection",
            "object_id": self_item["inspection_id"],
            "base_version": 1,
            "payload": {"payload_hash": self_item["payload_hash"], "target_status": "PASS"},
        },
    ).json()["data"]
    assert (
        platform.post(
            f"{API_PREFIX}/change-requests/{self_request['request_id']}/submit",
            headers=post_headers(platform_headers, "self-submit"),
        ).status_code
        == 200
    )
    self_review = platform.post(
        f"{API_PREFIX}/change-requests/{self_request['request_id']}/reviews",
        headers=post_headers(platform_headers, "self-review"),
        json={"decision": "APPROVE", "payload_hash": self_request["payload_hash"]},
    )
    assert (
        self_review.status_code == 403
        and self_review.json()["error"]["reason_code"] == "CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN"
    )
    wrong_hash = checker.post(
        f"{API_PREFIX}/inspections/{data['inspection_id']}/finalize",
        headers=post_headers(checker_headers, "wrong-hash"),
        json={"change_request_id": approval["request_id"], "payload_hash": "0" * 64},
    )
    assert (
        wrong_hash.status_code == 409
        and wrong_hash.json()["error"]["reason_code"] == "CHANGE_REQUEST_HASH_MISMATCH"
    )
    finalized = checker.post(
        f"{API_PREFIX}/inspections/{data['inspection_id']}/finalize",
        headers=post_headers(checker_headers, "finalize"),
        json={"change_request_id": approval["request_id"], "payload_hash": approval["payload_hash"]},
    )
    assert finalized.status_code == 200 and finalized.json()["data"]["inspection"]["status"] == "PASS"
    reused = checker.post(
        f"{API_PREFIX}/inspections/{data['inspection_id']}/finalize",
        headers=post_headers(checker_headers, "finalize-reuse"),
        json={"change_request_id": approval["request_id"], "payload_hash": approval["payload_hash"]},
    )
    assert (
        reused.status_code == 409
        and reused.json()["error"]["reason_code"] == "CHANGE_REQUEST_ALREADY_APPLIED"
    )
    revision = maker.post(
        f"{API_PREFIX}/inspections/{data['inspection_id']}/revisions",
        headers=post_headers(maker_headers, "revision-a"),
        json={
            "supersedes_revision_id": data["inspection_id"],
            "version": 2,
            "result_payload": {"ph": 7.0},
        },
    )
    assert revision.status_code == 201 and revision.json()["data"]["revision_no"] == 2
    fork = maker.post(
        f"{API_PREFIX}/inspections/{data['inspection_id']}/revisions",
        headers=post_headers(maker_headers, "revision-fork"),
        json={
            "supersedes_revision_id": data["inspection_id"],
            "version": 2,
            "result_payload": {"ph": 6.9},
        },
    )
    assert fork.status_code == 409
    assert fork.json()["error"]["reason_code"] == "INSPECTION_REVISION_LEAF_REQUIRED"
    cancelled_revision = maker.post(
        f"{API_PREFIX}/inspections/{revision.json()['data']['inspection_id']}/cancel",
        headers={**post_headers(maker_headers, "revision-cancel"), "If-Match": '"1"'},
        json={"version": 1, "reason": "样本污染，重新采集"},
    )
    assert cancelled_revision.status_code == 200
    assert cancelled_revision.json()["data"]["status"] == "CANCELLED"
    replacement = maker.post(
        f"{API_PREFIX}/inspections/{data['inspection_id']}/revisions",
        headers=post_headers(maker_headers, "revision-replacement"),
        json={
            "supersedes_revision_id": data["inspection_id"],
            "version": 2,
            "result_payload": {"ph": 7.05},
        },
    )
    assert replacement.status_code == 201
    assert replacement.json()["data"]["revision_no"] == 3
    assert (
        checker.delete(
            f"{API_PREFIX}/inspections/{data['inspection_id']}", headers=checker_headers
        ).status_code
        == 405
    )


def test_attachment_stays_quarantined_without_upload_or_scan_and_blocks_finalization() -> None:
    repo = repository()
    _web, _headers, batch = create_batch(repo)
    maker, headers = client(repo, "inspector-a")
    item = maker.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(headers, "inspection-attachment"),
        json={"batch_id": batch["batch_id"], "result_payload": {"ammonia": 0.1}},
    ).json()["data"]
    attachment = maker.post(
        f"{API_PREFIX}/inspections/{item['inspection_id']}/attachments",
        headers=post_headers(headers, "attachment"),
        json={
            "filename": "result.pdf",
            "content_type": "application/pdf",
            "byte_size": 42,
            "sha256": "a" * 64,
        },
    )
    assert attachment.status_code == 201 and attachment.json()["data"]["storage_status"] == "QUARANTINED"
    assert "upload" not in attachment.json()["data"] and "url" not in attachment.json()["data"]
    checker, checker_headers = client(repo, "reviewer-a")
    approval = approve_change(
        maker,
        headers,
        checker,
        checker_headers,
        key_prefix="attachment-finalize",
        action="inspection.finalize",
        object_type="inspection",
        object_id=item["inspection_id"],
        base_version=1,
        payload={"payload_hash": item["payload_hash"], "target_status": "FAIL"},
    )
    blocked = checker.post(
        f"{API_PREFIX}/inspections/{item['inspection_id']}/finalize",
        headers=post_headers(checker_headers, "quarantine-finalize"),
        json={"change_request_id": approval["request_id"], "payload_hash": approval["payload_hash"]},
    )
    assert (
        blocked.status_code == 409
        and blocked.json()["error"]["reason_code"] == "INSPECTION_ATTACHMENT_QUARANTINED"
    )


def test_delegated_change_request_cannot_make_original_inspection_maker_checker_or_applier() -> None:
    repo = repository()
    _operator, _operator_headers, batch = create_batch(repo)
    maker, maker_headers = client(repo, "dual-maker")
    inspection = maker.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(maker_headers, "dual-inspection"),
        json={"batch_id": batch["batch_id"], "result_payload": {"culture": "normal"}},
    ).json()["data"]
    delegated_maker, delegated_headers = client(repo, "platform")
    request = delegated_maker.post(
        f"{API_PREFIX}/change-requests",
        headers=post_headers(delegated_headers, "delegated-request"),
        json={
            "action": "inspection.finalize",
            "object_type": "inspection",
            "object_id": inspection["inspection_id"],
            "base_version": 1,
            "payload": {"payload_hash": inspection["payload_hash"], "target_status": "PASS"},
        },
    ).json()["data"]
    assert (
        delegated_maker.post(
            f"{API_PREFIX}/change-requests/{request['request_id']}/submit",
            headers=post_headers(delegated_headers, "delegated-submit"),
        ).status_code
        == 200
    )
    forbidden_review = maker.post(
        f"{API_PREFIX}/change-requests/{request['request_id']}/reviews",
        headers=post_headers(maker_headers, "maker-review"),
        json={"decision": "APPROVE", "payload_hash": request["payload_hash"]},
    )
    assert forbidden_review.status_code == 403
    assert forbidden_review.json()["error"]["reason_code"] == "INSPECTION_MAKER_CHECKER_FORBIDDEN"
    reviewer, reviewer_headers = client(repo, "reviewer-a")
    assert (
        reviewer.post(
            f"{API_PREFIX}/change-requests/{request['request_id']}/reviews",
            headers=post_headers(reviewer_headers, "reviewer-review"),
            json={"decision": "APPROVE", "payload_hash": request["payload_hash"]},
        ).status_code
        == 200
    )
    forbidden_apply = maker.post(
        f"{API_PREFIX}/inspections/{inspection['inspection_id']}/finalize",
        headers=post_headers(maker_headers, "maker-apply"),
        json={"change_request_id": request["request_id"], "payload_hash": request["payload_hash"]},
    )
    assert forbidden_apply.status_code == 403
    assert forbidden_apply.json()["error"]["reason_code"] == "INSPECTION_MAKER_CHECKER_FORBIDDEN"


def test_empty_result_cannot_be_finalized_and_active_cancellation_consumes_approved_request() -> None:
    repo = repository()
    operator, operator_headers, batch = create_batch(repo)
    reviewer, reviewer_headers = client(repo, "reviewer-a")
    pending = operator.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(operator_headers, "empty-inspection"),
        json={"batch_id": batch["batch_id"], "result_payload": {}},
    )
    assert pending.status_code == 403  # only INSPECTOR/ORG_ADMIN may create the record
    inspector, inspector_headers = client(repo, "inspector-a")
    pending = inspector.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(inspector_headers, "empty-inspection-inspector"),
        json={"batch_id": batch["batch_id"], "result_payload": {}},
    ).json()["data"]
    approval = approve_change(
        inspector,
        inspector_headers,
        reviewer,
        reviewer_headers,
        key_prefix="empty-final",
        action="inspection.finalize",
        object_type="inspection",
        object_id=pending["inspection_id"],
        base_version=1,
        payload={"payload_hash": pending["payload_hash"], "target_status": "INCONCLUSIVE"},
    )
    rejected = reviewer.post(
        f"{API_PREFIX}/inspections/{pending['inspection_id']}/finalize",
        headers=post_headers(reviewer_headers, "empty-final-apply"),
        json={"change_request_id": approval["request_id"], "payload_hash": approval["payload_hash"]},
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["reason_code"] == "INSPECTION_RESULT_REQUIRED"

    active = operator.post(
        f"{API_PREFIX}/batches/BATCH-A/transition",
        headers=post_headers(operator_headers, "activate-for-cancel"),
        json={"version": 1, "target_status": "ACTIVE"},
    )
    assert active.status_code == 200
    direct = operator.post(
        f"{API_PREFIX}/batches/BATCH-A/transition",
        headers=post_headers(operator_headers, "direct-cancel"),
        json={"version": 2, "target_status": "CANCELLED"},
    )
    assert direct.status_code == 409
    assert direct.json()["error"]["reason_code"] == "BATCH_CANCEL_CHANGE_REQUEST_REQUIRED"
    invalid = operator.post(
        f"{API_PREFIX}/change-requests",
        headers=post_headers(operator_headers, "cancel-no-reason"),
        json={
            "action": "batch.cancel",
            "object_type": "batch",
            "object_id": "BATCH-A",
            "base_version": 2,
            "payload": {"target_status": "CANCELLED", "reason": ""},
        },
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["reason_code"] == "BATCH_CANCEL_REASON_REQUIRED"
    cancellation = approve_change(
        operator,
        operator_headers,
        reviewer,
        reviewer_headers,
        key_prefix="cancel",
        action="batch.cancel",
        object_type="batch",
        object_id="BATCH-A",
        base_version=2,
        payload={"target_status": "CANCELLED", "reason": "死亡率异常"},
    )
    cancelled = reviewer.post(
        f"{API_PREFIX}/batches/BATCH-A/cancel",
        headers=post_headers(reviewer_headers, "cancel-apply"),
        json={"change_request_id": cancellation["request_id"], "payload_hash": cancellation["payload_hash"]},
    )
    assert cancelled.status_code == 200 and cancelled.json()["data"]["batch"]["status"] == "CANCELLED"
    reused = reviewer.post(
        f"{API_PREFIX}/batches/BATCH-A/cancel",
        headers=post_headers(reviewer_headers, "cancel-reuse"),
        json={"change_request_id": cancellation["request_id"], "payload_hash": cancellation["payload_hash"]},
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["reason_code"] == "CHANGE_REQUEST_ALREADY_APPLIED"


def test_inspection_cursor_uses_the_same_composite_order_as_the_repository() -> None:
    repo = repository()
    operator, operator_headers, first_batch = create_batch(repo)
    second_batch = operator.post(
        f"{API_PREFIX}/batches",
        headers=post_headers(operator_headers, "batch-z"),
        json={"station_id": "station-a", "batch_code": "ZZZ", "commodity": "鲫鱼"},
    ).json()["data"]
    inspector, inspector_headers = client(repo, "inspector-a")
    created_ids = []
    for index, batch in enumerate((first_batch, second_batch, first_batch)):
        response = inspector.post(
            f"{API_PREFIX}/inspections",
            headers=post_headers(inspector_headers, f"cursor-inspection-{index}"),
            json={"batch_id": batch["batch_id"], "result_payload": {"sample": index}},
        )
        assert response.status_code == 201
        created_ids.append(response.json()["data"]["inspection_id"])
    cursor = None
    observed = []
    while True:
        params = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        response = inspector.get(f"{API_PREFIX}/inspections", headers=inspector_headers, params=params)
        assert response.status_code == 200
        observed.extend(item["inspection_id"] for item in response.json()["data"])
        cursor = response.headers.get("X-Next-Cursor")
        if cursor is None:
            break
    assert observed == [item.inspection_id for item in repo.list_inspections()]
    assert set(observed) == set(created_ids)


def test_test_generator_cannot_be_masqueraded_as_lab_and_alert_state_machine_is_scoped() -> None:
    repo = repository()
    # The explicit test station is allowed to carry test labels, but cannot create laboratory evidence.
    test_org = OrganizationRecord(
        "test-org", "测试", "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "测试", False
    )
    test_station = StationRecord(
        "test-station",
        "test-org",
        "TEST",
        "测试基地",
        "ACTIVE",
        "TEST_GENERATOR",
        DataTruth.TEST_ONLY,
        "测试",
        False,
    )
    # A fresh repository preserves the users while adding the known test station.
    repo = InMemoryAdminRepository(
        users=[
            repo.get_user(key)
            for key in ["platform", "operator-a", "operator-b", "inspector-a", "reviewer-a", "viewer-a"]
            if repo.get_user(key)
        ],
        organizations=[repo.get_organization("org-a"), repo.get_organization("org-b"), test_org],
        stations=[repo.get_station("station-a"), repo.get_station("station-b"), test_station],
    )
    platform, headers = client(repo, "platform")
    batch = platform.post(
        f"{API_PREFIX}/batches",
        headers=post_headers(headers, "test-batch"),
        json={"station_id": "test-station", "batch_code": "TEST-BATCH", "commodity": "测试"},
    ).json()["data"]
    rejected = platform.post(
        f"{API_PREFIX}/inspections",
        headers=post_headers(headers, "masquerade"),
        json={"batch_id": batch["batch_id"], "result_payload": {}, "source_type": "LAB"},
    )
    assert (
        rejected.status_code == 409
        and rejected.json()["error"]["reason_code"] == "TEST_GENERATOR_SOURCE_FORBIDDEN"
    )

    repo = repository()
    operator, operator_headers = client(repo, "operator-a")
    ack = operator.post(
        f"{API_PREFIX}/alerts/alert-a/ack", headers=post_headers(operator_headers, "ack"), json={"version": 1}
    )
    assert ack.status_code == 200 and ack.json()["data"]["status"] == "ACKNOWLEDGED"
    replay = operator.post(
        f"{API_PREFIX}/alerts/alert-a/ack",
        headers=post_headers(operator_headers, "ack-again"),
        json={"version": 2},
    )
    assert (
        replay.status_code == 409
        and replay.json()["error"]["reason_code"] == "ALERT_STATE_TRANSITION_INVALID"
    )
    reviewer, reviewer_headers = client(repo, "reviewer-a")
    missing_disposition = reviewer.post(
        f"{API_PREFIX}/alerts/alert-a/resolve",
        headers=post_headers(reviewer_headers, "resolve-empty"),
        json={"version": 2},
    )
    assert missing_disposition.status_code == 422
    assert missing_disposition.json()["error"]["reason_code"] == "ALERT_DISPOSITION_EVIDENCE_REQUIRED"
    resolved = reviewer.post(
        f"{API_PREFIX}/alerts/alert-a/resolve",
        headers=post_headers(reviewer_headers, "resolve-evidence"),
        json={"version": 2, "conclusion": "复测正常", "evidence_ref": "inspection:report-1"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["data"]["disposition_evidence_ref"] == "inspection:report-1"
    denied, denied_headers = client(repo, "operator-b")
    assert denied.get(f"{API_PREFIX}/alerts/alert-a", headers=denied_headers).status_code == 403
    assert operator.delete(f"{API_PREFIX}/alerts/alert-a", headers=operator_headers).status_code == 405


def test_legacy_batch_workflow_does_not_mutate_or_count_farm_managed_batches():
    from huahai_iot_admin.models import ProductionBatchRecord, BatchStatus

    repo = repository()
    repo._batches['farm-source'] = ProductionBatchRecord('farm-source', 'station-a', 'FARM-SOURCE', '鲈鱼', None,
                                                       status=BatchStatus.ACTIVE, farm_managed=True)
    web, headers, _ = create_batch(repo)
    response = web.post(f'{API_PREFIX}/batches/BATCH-A/transition',
                        headers=post_headers(headers, 'legacy-activate'),
                        json={'version': 1, 'target_status': 'ACTIVE'})
    assert response.status_code == 200
    response = web.post(f'{API_PREFIX}/batches/FARM-SOURCE/transition',
                        headers=post_headers(headers, 'farm-close'),
                        json={'version': 1, 'target_status': 'COMPLETED'})
    assert response.status_code == 404
    assert response.json()['error']['reason_code'] == 'RESOURCE_NOT_FOUND'


def test_preexisting_generic_approval_cannot_cancel_a_farm_managed_batch():
    from dataclasses import replace
    import pytest
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
    from huahai_iot_admin.models import SecurityAuditEvent

    repo = repository()
    maker, headers, batch = create_batch(repo)
    assert maker.post(f"{API_PREFIX}/batches/BATCH-A/transition",
                      headers=post_headers(headers, "activate"),
                      json={"version": 1, "target_status": "ACTIVE"}).status_code == 200
    checker, checker_headers = client(repo, "reviewer-a")
    approval = approve_change(maker, headers, checker, checker_headers, key_prefix="cancel-farm",
                              action="batch.cancel", object_type="batch", object_id="BATCH-A",
                              base_version=2, payload={"target_status": "CANCELLED", "reason": "错误"})
    repo._batches[batch["batch_id"]] = replace(repo._batches[batch["batch_id"]], farm_managed=True)
    command = WriteCommand("reviewer-a", "batch.cancel", "test",
                           SecurityAuditEvent(uuid4().hex, uuid4().hex, "reviewer-a", "batch.cancel",
                                              "BATCH-A", "SUCCESS", "TEST", NOW))
    with pytest.raises(MetadataRepositoryError) as rejected:
        repo.apply_phase3_change_request(approval["request_id"], actor_id="reviewer-a",
                                        supplied_payload_hash=approval["payload_hash"],
                                        expected_action="batch.cancel", expected_object_id="BATCH-A",
                                        at=NOW, command=command)
    assert rejected.value.reason_code == "BATCH_FARM_WORKFLOW_REQUIRED"
    assert repo.get_batch("BATCH-A").status.value == "ACTIVE"


def test_security_alerts_by_page_number_put_open_and_severe_first_and_stay_in_scope():
    repo = repository()
    rows = [
        ("c", "WARNING", "OPEN", None),
        ("d", "CRITICAL", "ACKNOWLEDGED", None),
        ("e", "CRITICAL", "OPEN", None),
        ("f", "LOW", "RESOLVED", NOW - timedelta(days=2)),
        ("g", "LOW", "SUPPRESSED", NOW - timedelta(days=1)),
    ]
    for name, severity, status, at in rows:
        repo._alerts[f"alert-{name}"] = AlertRecord(
            f"alert-{name}", "station-a", "LOGIN", severity, f"事件{name}", "DEVICE", AlertStatus(status),
            resolved_at=at if status == "RESOLVED" else None,
            suppressed_at=at if status == "SUPPRESSED" else None)
    viewer, headers = client(repo, "viewer-a")

    def read(query):
        response = viewer.get(f"{API_PREFIX}/alerts?{query}", headers=headers)
        return [row["alert_id"][-1] for row in response.json()["data"]], response.headers.get("X-Total-Count")

    # 别的基地的 alert-b 不出现、也不算进总数
    assert read("offset=0&limit=3") == (["e", "a", "c"], "6")
    assert read("offset=3&limit=3") == (["d", "g", "f"], "6")
    assert read("offset=0&severity=CRITICAL,HIGH&status=OPEN") == (["e", "a"], "2")
    assert read("offset=0&q=事件G") == (["g"], "1")
    assert read("offset=0&station_id=station-b") == ([], "0")
    assert viewer.get(f"{API_PREFIX}/alerts?offset=0&cursor=YQ", headers=headers).status_code == 422
    # 旧的游标读法：库里给的顺序是乱的，也不漏不重
    repo.list_alerts = lambda: [repo._alerts[f"alert-{name}"] for name in "fgabcde"]
    seen, cursor = [], ""
    while cursor is not None:
        page = viewer.get(f"{API_PREFIX}/alerts?limit=2{cursor}", headers=headers)
        seen += [row["alert_id"][-1] for row in page.json()["data"]]
        cursor = f"&cursor={page.headers['X-Next-Cursor']}" if "X-Next-Cursor" in page.headers else None
    assert seen == list("acdefg")
