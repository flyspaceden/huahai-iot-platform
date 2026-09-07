from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient

from huahai_iot.advice import DataQuality
from huahai_iot_admin import (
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
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.security import token_hash

ORIGIN = "https://phase5-corrections.test"
NOW = datetime(2026, 9, 2, 16, 0, tzinfo=UTC)
PASSWORD = hash_admin_password("phase-five-correction-password")
HASH = "a" * 64


def _user(user_id: str, role: SystemRole, *, station_scope: str = "station-a") -> AdminUser:
    return AdminUser(
        user_id=user_id,
        login_name=user_id,
        display_name=user_id,
        password_hash=PASSWORD,
        roles=frozenset({role}),
        organization_scopes=frozenset({"org-a"}),
        station_scopes=frozenset({station_scope}),
        mfa_enabled=True,
        totp_secret="JBSWY3DPEHPK3PXP",
    )


def _repo() -> InMemoryAdminRepository:
    organization = OrganizationRecord(
        "org-a", "组织A", "ACTIVE", DataTruth.FIELD_UNVERIFIED, "ADMIN_MANAGED", "管理建档", False
    )
    station = StationRecord(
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
    observation = ObservationFactRecord(
        event_id="event-a",
        ingest_message_id="message-a",
        station_id="station-a",
        gateway_id="gateway-a",
        sensor_id="sensor-a",
        metric_code=41206,
        observed_at=NOW - timedelta(minutes=5),
        value_text="6.10",
        source_type="DEVICE",
        quality=DataQuality.GOOD,
        time_source="DEVICE_RTC",
        trace_id="trace-a",
        metadata={"raw_value": "6.10"},
    )
    second_observation = ObservationFactRecord(
        event_id="event-b",
        ingest_message_id="message-b",
        station_id="station-a",
        gateway_id="gateway-a",
        sensor_id="sensor-b",
        metric_code=41202,
        observed_at=NOW - timedelta(minutes=2),
        value_text="7.20",
        source_type="DEVICE",
        quality=DataQuality.GOOD,
        time_source="DEVICE_RTC",
        trace_id="trace-b",
    )
    utc_observation = ObservationFactRecord(
        event_id="event-utc",
        ingest_message_id="message-utc",
        station_id="station-a",
        gateway_id="gateway-a",
        sensor_id="sensor-utc",
        metric_code=41101,
        observed_at=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
        value_text="1",
        source_type="DEVICE",
        quality=DataQuality.GOOD,
        time_source="DEVICE_RTC",
        trace_id="trace-utc",
    )
    offset_observation = ObservationFactRecord(
        event_id="event-offset",
        ingest_message_id="message-offset",
        station_id="station-a",
        gateway_id="gateway-a",
        sensor_id="sensor-offset",
        metric_code=41206,
        observed_at=datetime.fromisoformat("2026-09-02T08:30:00-04:00"),
        value_text="2",
        source_type="DEVICE",
        quality=DataQuality.GOOD,
        time_source="DEVICE_RTC",
        trace_id="trace-offset",
    )
    return InMemoryAdminRepository(
        users=[
            _user("maker", SystemRole.REVIEWER),
            _user("checker", SystemRole.REVIEWER),
            _user("platform", SystemRole.PLATFORM_SUPER_ADMIN),
            _user("outsider", SystemRole.REVIEWER, station_scope="station-other"),
        ],
        organizations=[organization],
        stations=[station],
        observations=[observation, second_observation, utc_observation, offset_observation],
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
            True,
        )
    )
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, raw_token)
    return client, {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def _headers(base: dict[str, str], key: str) -> dict[str, str]:
    return {**base, "Idempotency-Key": key}


def test_telemetry_adapter_permission_and_limit_failures_keep_http_semantics(monkeypatch):
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    repo = _repo()
    client, _ = _client(repo, "maker")

    def denied(**kwargs):
        raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "Permission denied.")

    monkeypatch.setattr(repo, "query_latest_telemetry", denied)
    response = client.get(f"{API_PREFIX}/telemetry/latest?station_id=station-a")
    assert response.status_code == 403
    assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"

    def oversized(**kwargs):
        raise MetadataRepositoryError(422, "TELEMETRY_RESULT_TOO_LARGE", "Narrow query.")

    monkeypatch.setattr(repo, "query_latest_telemetry", oversized)
    assert client.get(f"{API_PREFIX}/telemetry/latest?station_id=station-a").status_code == 422


def _submit_bad(client: TestClient, headers: dict[str, str], key: str) -> dict[str, object]:
    response = client.post(
        f"{API_PREFIX}/telemetry-corrections",
        headers=_headers(headers, key),
        json={
            "observation_event_id": "event-a",
            "correction_type": "RECLASSIFY_QUALITY",
            "replacement_quality": "BAD",
            "reason": "laboratory cross-check",
            "evidence_hash": HASH,
            "base_version": 1,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _review_body(item: dict[str, object], *, version: int = 1) -> dict[str, object]:
    return {
        "version": version,
        "decision": "APPROVED",
        "payload_hash": item["payload_hash"],
        "object_hash": item["target_object_hash"],
        "scope_hash": item["scope_hash"],
        "leaf_hash": item["submitted_leaf_hash"],
    }


def test_append_only_correction_preserves_original_blocks_forks_and_is_idempotent() -> None:
    repo = _repo()
    original = repo.get_observation("event-a")
    assert original is not None
    maker, maker_headers = _client(repo, "maker")
    first = _submit_bad(maker, maker_headers, "submit-first")
    competing = _submit_bad(maker, maker_headers, "submit-competing")

    checker, checker_headers = _client(repo, "checker")
    approved = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{first['correction_id']}/review",
        headers=_headers(checker_headers, "review-first"),
        json=_review_body(first),
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["data"]["status"] == "APPROVED"
    assert repo.observation_has_blocking_correction("event-a") is True

    replay = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{first['correction_id']}/review",
        headers=_headers(checker_headers, "review-first"),
        json=_review_body(first),
    )
    assert replay.status_code == 200
    assert replay.json()["data"]["correction_id"] == first["correction_id"]

    fork = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{competing['correction_id']}/review",
        headers=_headers(checker_headers, "review-competing"),
        json=_review_body(competing),
    )
    assert fork.status_code == 409
    assert fork.json()["error"]["reason_code"] == "CORRECTION_LEAF_CHANGED"

    reused_with_new_key = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{first['correction_id']}/review",
        headers=_headers(checker_headers, "review-reuse-new-key"),
        json=_review_body(first, version=2),
    )
    assert reused_with_new_key.status_code == 409
    assert reused_with_new_key.json()["error"]["reason_code"] == "CORRECTION_REVIEW_ALREADY_CONSUMED"

    unchanged = repo.get_observation("event-a")
    assert unchanged == original
    assert unchanged.value_text == "6.10"
    assert unchanged.source_type == "DEVICE"
    stored = repo.get_telemetry_correction(str(first["correction_id"]))
    assert stored is not None
    assert stored.original_value == "6.10" and stored.original_source_type == "DEVICE"


def test_revocation_is_an_approved_child_and_scope_rbac_failures_are_audited() -> None:
    repo = _repo()
    maker, maker_headers = _client(repo, "maker")
    first = _submit_bad(maker, maker_headers, "submit")
    checker, checker_headers = _client(repo, "checker")
    approved = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{first['correction_id']}/review",
        headers=_headers(checker_headers, "approve"),
        json=_review_body(first),
    ).json()["data"]

    revoke = maker.post(
        f"{API_PREFIX}/telemetry-corrections/{first['correction_id']}/revoke",
        headers=_headers(maker_headers, "revoke-request"),
        json={"version": 2, "reason": "review overturned", "evidence_hash": "b" * 64},
    )
    assert revoke.status_code == 201, revoke.text
    revoke_item = revoke.json()["data"]
    assert revoke_item["operation"] == "REVOKE"
    assert revoke_item["revokes_correction_id"] == approved["correction_id"]
    assert repo.observation_has_blocking_correction("event-a") is True

    revoke_approved = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{revoke_item['correction_id']}/review",
        headers=_headers(checker_headers, "revoke-approve"),
        json=_review_body(revoke_item),
    )
    assert revoke_approved.status_code == 200, revoke_approved.text
    assert repo.observation_has_blocking_correction("event-a") is False

    revoke_twice = maker.post(
        f"{API_PREFIX}/telemetry-corrections/{revoke_item['correction_id']}/revoke",
        headers=_headers(maker_headers, "revoke-twice"),
        json={"version": 2, "reason": "invalid second revoke", "evidence_hash": "c" * 64},
    )
    assert revoke_twice.status_code == 409
    assert revoke_twice.json()["error"]["reason_code"] == "CORRECTION_REVOKE_APPLY_LEAF_REQUIRED"

    restore = maker.post(
        f"{API_PREFIX}/telemetry-corrections",
        headers=_headers(maker_headers, "restore-apply"),
        json={
            "observation_event_id": "event-a",
            "correction_type": "RECLASSIFY_QUALITY",
            "replacement_quality": "GOOD",
            "reason": "new evidence restores quality",
            "evidence_hash": "f" * 64,
            "supersedes_correction_id": revoke_item["correction_id"],
            "base_version": 1,
        },
    )
    assert restore.status_code == 201, restore.text
    restore_item = restore.json()["data"]
    restored = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{restore_item['correction_id']}/review",
        headers=_headers(checker_headers, "restore-review"),
        json=_review_body(restore_item),
    )
    assert restored.status_code == 200, restored.text
    assert repo.observation_has_blocking_correction("event-a") is False

    outsider, outsider_headers = _client(repo, "outsider")
    denied = outsider.post(
        f"{API_PREFIX}/telemetry-corrections",
        headers=_headers(outsider_headers, "scope-denied"),
        json={
            "observation_event_id": "event-a",
            "correction_type": "INVALIDATE",
            "reason": "outside scope",
            "evidence_hash": HASH,
            "base_version": 1,
        },
    )
    assert denied.status_code == 403
    reason_codes = {event.reason_code for event in repo.list_audit_events()}
    assert "SCOPE_FORBIDDEN" in reason_codes
    assert "TELEMETRY_CORRECTION_SUBMITTED" in reason_codes
    assert "TELEMETRY_CORRECTION_REVIEWED" in reason_codes

    paths = create_admin_app(repository=repo).openapi()["paths"]
    path = paths[f"{API_PREFIX}/telemetry-corrections/{{correction_id}}"]
    assert "patch" not in path and "delete" not in path


def test_telemetry_queries_return_original_fact_with_effective_display_overlay() -> None:
    repo = _repo()
    maker, maker_headers = _client(repo, "maker")
    replace_response = maker.post(
        f"{API_PREFIX}/telemetry-corrections",
        headers=_headers(maker_headers, "replace-display"),
        json={
            "observation_event_id": "event-a",
            "correction_type": "REPLACE_DISPLAY_VALUE",
            "corrected_value": "6.50",
            "reason": "display calibration reconciliation",
            "evidence_hash": "d" * 64,
            "base_version": 1,
        },
    )
    assert replace_response.status_code == 201, replace_response.text
    replacement = replace_response.json()["data"]
    checker, checker_headers = _client(repo, "checker")
    approved = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{replacement['correction_id']}/review",
        headers=_headers(checker_headers, "replace-display-review"),
        json=_review_body(replacement),
    )
    assert approved.status_code == 200, approved.text

    series = maker.get(
        f"{API_PREFIX}/telemetry/series",
        params={
            "station_id": "station-a",
            "metric_code": 41206,
            "time_from": (NOW - timedelta(hours=1)).isoformat(),
            "time_to": (NOW + timedelta(hours=1)).isoformat(),
        },
    )
    assert series.status_code == 200, series.text
    item = series.json()["data"][0]
    assert item["original"]["value_text"] == "6.10"
    assert item["original"]["source_type"] == "DEVICE"
    assert item["effective_overlay"]["display_value"] == "6.50"
    assert item["effective_overlay"]["display_value_replaced"] is True
    assert item["effective_overlay"]["invalidated"] is False
    assert item["tdengine_queried"] is False
    assert repo.get_observation("event-a").value_text == "6.10"

    latest = maker.get(f"{API_PREFIX}/telemetry/latest?station_id=station-a&limit=1")
    assert latest.status_code == 200 and len(latest.json()["data"]) == 1
    assert latest.headers.get("X-Next-Cursor")

    invalidate_response = maker.post(
        f"{API_PREFIX}/telemetry-corrections",
        headers=_headers(maker_headers, "invalidate"),
        json={
            "observation_event_id": "event-a",
            "correction_type": "INVALIDATE",
            "reason": "sensor fault confirmed",
            "evidence_hash": "e" * 64,
            "base_version": 1,
        },
    )
    invalidation = invalidate_response.json()["data"]
    invalidated = checker.post(
        f"{API_PREFIX}/telemetry-corrections/{invalidation['correction_id']}/review",
        headers=_headers(checker_headers, "invalidate-review"),
        json=_review_body(invalidation),
    )
    assert invalidated.status_code == 200
    view = repo.telemetry_view("event-a")
    assert view["effective_overlay"]["invalidated"] is True
    assert repo.observation_has_blocking_correction("event-a") is True

    outsider, _outsider_headers = _client(repo, "outsider")
    scope_denied = outsider.get(f"{API_PREFIX}/telemetry/latest?station_id=station-a")
    assert scope_denied.status_code == 403
    too_wide = maker.get(
        f"{API_PREFIX}/telemetry/series",
        params={
            "station_id": "station-a",
            "time_from": (NOW - timedelta(days=32)).isoformat(),
            "time_to": NOW.isoformat(),
        },
    )
    assert too_wide.status_code == 422
    assert too_wide.json()["error"]["reason_code"] == "TELEMETRY_TIME_RANGE_TOO_LARGE"


def test_series_cursor_uses_absolute_utc_order_across_mixed_offsets() -> None:
    repo = _repo()
    client, _headers_value = _client(repo, "maker")
    params = {
        "station_id": "station-a",
        "time_from": "2026-09-02T11:59:00Z",
        "time_to": "2026-09-02T12:31:00Z",
        "limit": 1,
    }
    first = client.get(f"{API_PREFIX}/telemetry/series", params=params)
    assert first.status_code == 200, first.text
    assert [item["observation_event_id"] for item in first.json()["data"]] == ["event-utc"]
    cursor = first.headers.get("X-Next-Cursor")
    assert cursor

    second = client.get(
        f"{API_PREFIX}/telemetry/series",
        params={**params, "cursor": cursor},
    )
    assert second.status_code == 200, second.text
    assert [item["observation_event_id"] for item in second.json()["data"]] == ["event-offset"]
