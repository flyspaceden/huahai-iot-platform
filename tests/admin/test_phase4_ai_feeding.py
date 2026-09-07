from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from huahai_iot.advice import AdviceSeverity, DataQuality
from huahai_iot.feeding import FeedingPolicy
from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    DataTruth,
    DecisionAdviceRecord,
    EvidenceClass,
    EvidenceSourceType,
    GatewayRecord,
    GatewayStatus,
    InMemoryAdminRepository,
    OrganizationRecord,
    Phase4EvidenceRecord,
    ProductionBatchRecord,
    StationRecord,
    SystemRole,
    create_admin_app,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.metadata_repository import WriteCommand
from huahai_iot_admin.models import (
    AdminSession,
    BatchStatus,
    ObservationFactRecord,
    SecurityAuditEvent,
    TelemetryCorrectionOperation,
    TelemetryCorrectionType,
)
from huahai_iot_admin.phase4_repository import evidence_set_hash
from huahai_iot_admin.security import token_hash

ORIGIN = "https://phase4.test"
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
PASSWORD = hash_admin_password("phase-four-password")


def _user(user_id: str, role: SystemRole) -> AdminUser:
    high = role in {
        SystemRole.PLATFORM_SUPER_ADMIN,
        SystemRole.ORG_ADMIN,
        SystemRole.REVIEWER,
        SystemRole.CONTROL_OPERATOR,
    }
    return AdminUser(
        user_id,
        user_id,
        user_id,
        PASSWORD,
        frozenset({role}),
        frozenset({"org-a"}),
        frozenset({"station-a"}),
        mfa_enabled=high,
        totp_secret="JBSWY3DPEHPK3PXP" if high else None,
    )


def _evidence(
    evidence_id: str,
    evidence_class: EvidenceClass,
    *,
    code: int | None = None,
    value: float | int | str | None = None,
    source_type: EvidenceSourceType = EvidenceSourceType.DEVICE,
    observed_at: datetime | None = None,
    quality: DataQuality = DataQuality.GOOD,
    calibration: bool = True,
) -> Phase4EvidenceRecord:
    observation = evidence_class not in {
        EvidenceClass.CALIBRATION,
        EvidenceClass.FEEDER_CALIBRATION,
        EvidenceClass.BATCH,
    }
    feeder = evidence_class is EvidenceClass.FEEDER_CALIBRATION
    device_observation = observation and source_type is EvidenceSourceType.DEVICE
    return Phase4EvidenceRecord(
        evidence_id=evidence_id,
        evidence_class=evidence_class,
        source_id=f"source-{evidence_id}",
        station_id="station-a",
        batch_id="batch-a",
        source_type=source_type,
        quality=quality,
        observed_at=(observed_at or NOW - timedelta(minutes=1)) if observation else None,
        metric_code=code,
        value=value,
        fresh_until=(observed_at + timedelta(minutes=5) if observed_at else NOW + timedelta(hours=1))
        if observation
        else None,
        calibration_id=(f"cal-{evidence_id}" if calibration else None)
        if device_observation or feeder
        else None,
        calibration_valid_from=NOW - timedelta(days=1)
        if (device_observation and calibration) or feeder
        else None,
        calibration_valid_until=NOW + timedelta(days=10)
        if (device_observation and calibration) or feeder
        else None,
        calibration_quality="VERIFIED" if (device_observation and calibration) or feeder else None,
        calibration_purpose="FEEDER_DURATION_TO_KG" if feeder else None,
        rate_kg_per_sec=0.1 if feeder else None,
    )


def _feeding_evidence() -> tuple[Phase4EvidenceRecord, ...]:
    return (
        _evidence("count", EvidenceClass.FISH_COUNT, code=42403, value=100),
        _evidence("weight", EvidenceClass.FISH_WEIGHT, code=42404, value=1),
        _evidence(
            "age",
            EvidenceClass.FISH_AGE,
            code=42402,
            value=90,
            source_type=EvidenceSourceType.MANUAL,
        ),
        _evidence("do", EvidenceClass.WATER_QUALITY, code=41206, value=6),
        _evidence("ph", EvidenceClass.WATER_QUALITY, code=41202, value=7),
        _evidence("nh3", EvidenceClass.WATER_QUALITY, code=41207, value=0.1),
        _evidence("no2", EvidenceClass.WATER_QUALITY, code=41208, value=0.05),
        _evidence(
            "climate",
            EvidenceClass.CLIMATE,
            code=41101,
            value=25,
            source_type=EvidenceSourceType.MANUAL,
        ),
        _evidence(
            "feeder",
            EvidenceClass.FEEDER_CALIBRATION,
            source_type=EvidenceSourceType.MANUAL,
        ),
    )


def _advice(
    advice_id: str,
    *,
    generated_by: str = "analyst",
    source_type: EvidenceSourceType = EvidenceSourceType.DEVICE,
    quality: DataQuality = DataQuality.GOOD,
    calibration: bool = True,
    observed_at: datetime | None = None,
    correction_quality: DataQuality | None = None,
) -> DecisionAdviceRecord:
    item = _evidence(
        f"{advice_id}-do",
        EvidenceClass.OBSERVATION,
        code=41206,
        value=6,
        source_type=source_type,
        quality=quality,
        calibration=calibration,
        observed_at=observed_at,
    )
    if correction_quality is not None:
        item = replace(item, effective_correction_quality=correction_quality)
    evidence = (item,)
    return DecisionAdviceRecord(
        advice_id=advice_id,
        station_id="station-a",
        batch_id="batch-a",
        advice_type="WATER_QUALITY",
        severity=AdviceSeverity.INFO,
        title="water safe",
        content="evidence backed",
        confidence=1,
        rule_version="rule-v1",
        generated_by=generated_by,
        generated_at=NOW - timedelta(minutes=2),
        valid_from=NOW - timedelta(minutes=2),
        valid_until=NOW + timedelta(hours=1),
        evidence=evidence,
        evidence_set_hash=evidence_set_hash(evidence),
    )


def _repository(
    *,
    advices: tuple[DecisionAdviceRecord, ...] = (),
    evidence_registry: tuple[Phase4EvidenceRecord, ...] | None = None,
    observations: tuple[ObservationFactRecord, ...] = (),
) -> InMemoryAdminRepository:
    org = OrganizationRecord(
        "org-a", "组织A", "ACTIVE", DataTruth.FIELD_UNVERIFIED, "ADMIN_MANAGED", "管理建档", False
    )
    org_b = OrganizationRecord(
        "org-b", "组织B", "ACTIVE", DataTruth.FIELD_UNVERIFIED, "ADMIN_MANAGED", "管理建档", False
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
    batch = ProductionBatchRecord("batch-a", "station-a", "BATCH-A", "鲈鱼", NOW, BatchStatus.ACTIVE)
    trusted_evidence = (
        (*_feeding_evidence(), *(item for advice in advices for item in advice.evidence))
        if evidence_registry is None
        else evidence_registry
    )
    return InMemoryAdminRepository(
        users=[
            _user("platform", SystemRole.PLATFORM_SUPER_ADMIN),
            _user("analyst", SystemRole.AI_ANALYST),
            _user("reviewer", SystemRole.REVIEWER),
            _user("control", SystemRole.CONTROL_OPERATOR),
        ],
        organizations=[org, org_b],
        stations=[station, station_b],
        gateways=[
            GatewayRecord("gateway-a", "station-a", "GW-A", "ED1-A", auth_status=GatewayStatus.ACTIVE),
            GatewayRecord("gateway-b", "station-b", "GW-B", "ED1-B", auth_status=GatewayStatus.ACTIVE),
        ],
        batches=[batch],
        evidence_registry=trusted_evidence,
        feeding_policies=[
            FeedingPolicy("鲈鱼", "GROW", "policy-v1", 0.04, approved_by="policy-reviewer")
        ],
        advices=advices,
        observations=observations,
    )


def _client(repo: InMemoryAdminRepository, user_id: str) -> tuple[TestClient, dict[str, str]]:
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
    )
    actor = repo.get_user(user_id)
    assert actor
    session_token, csrf = f"token-{uuid4().hex}", f"csrf-{uuid4().hex}"
    repo.create_session(
        AdminSession(
            uuid4().hex,
            uuid4().hex,
            actor.user_id,
            actor.version,
            token_hash(session_token),
            token_hash(csrf),
            NOW,
            NOW,
            NOW + timedelta(hours=1),
            NOW + timedelta(hours=8),
            NOW,
            actor.requires_mfa,
        )
    )
    web = TestClient(app, base_url=ORIGIN)
    web.cookies.set(SESSION_COOKIE, session_token)
    return web, {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def _headers(headers: dict[str, str], key: str) -> dict[str, str]:
    return {**headers, "Idempotency-Key": key}


def _write_command(actor_id: str, route_key: str) -> WriteCommand:
    return WriteCommand(
        actor_id=actor_id,
        route_key=route_key,
        request_hash=f"request-{route_key}",
        audit_event=SecurityAuditEvent(
            event_id=uuid4().hex,
            trace_id=f"trace-{route_key}",
            actor_hint=actor_id,
            action=route_key,
            target_hint="source-count",
            result="SUCCESS",
            reason_code="TEST_OPERATION_SUCCEEDED",
            occurred_at=NOW,
            organization_id="org-a",
            station_id="station-a",
        ),
    )


def _evidence_json() -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for item in _feeding_evidence():
        value = {}
        for key, field in asdict(item).items():
            if hasattr(field, "value"):
                field = field.value
            elif isinstance(field, datetime):
                field = field.isoformat()
            value[key] = field
        result.append(value)
    return result


def _plan_payload(*, evidence_ids: list[str] | None = None) -> dict[str, object]:
    return {
        "station_id": "station-a",
        "batch_id": "batch-a",
        "gateway_code": "GW-A",
        "species": "鲈鱼",
        "growth_stage": "GROW",
        "policy_version": "policy-v1",
        "remaining_windows": 1,
        "machine_and_batch_limit_kg": 100,
        "evidence_ids": evidence_ids
        if evidence_ids is not None
        else [item.evidence_id for item in _feeding_evidence()],
        "valid_until": (NOW + timedelta(hours=1)).isoformat(),
    }


def _create_plan(
    repo: InMemoryAdminRepository, maker: str = "analyst", key: str = "plan-create"
) -> tuple[TestClient, dict[str, str], dict[str, object]]:
    web, headers = _client(repo, maker)
    response = web.post(
        f"{API_PREFIX}/feeding-plans",
        headers=_headers(headers, key),
        json=_plan_payload(),
    )
    assert response.status_code == 201, response.text
    return web, headers, response.json()["data"]


def _approve_plan(repo: InMemoryAdminRepository, *, maker: str = "analyst", suffix: str = "one"):
    maker_web, maker_headers, plan = _create_plan(repo, maker, f"create-{suffix}")
    submitted = maker_web.post(
        f"{API_PREFIX}/feeding-plans/{plan['plan_id']}/submit",
        headers=_headers(maker_headers, f"submit-{suffix}"),
        json={"version": 1, "evidence_set_hash": plan["evidence_set_hash"]},
    )
    assert submitted.status_code == 200, submitted.text
    pending = submitted.json()["data"]
    reviewer_web, reviewer_headers = _client(repo, "reviewer")
    approved = reviewer_web.post(
        f"{API_PREFIX}/feeding-plans/{plan['plan_id']}/review",
        headers=_headers(reviewer_headers, f"review-{suffix}"),
        json={
            "version": 2,
            "review_request_id": pending["review_request_id"],
            "decision": "APPROVED",
            "evidence_set_hash": plan["evidence_set_hash"],
        },
    )
    assert approved.status_code == 200, approved.text
    return approved.json()["data"]


def test_advice_rejects_test_source_self_review_stale_bad_and_invalid_calibration() -> None:
    cases = (
        (
            _advice("test", source_type=EvidenceSourceType.TEST_GENERATOR),
            "EVIDENCE_PRODUCTION_SOURCE_REQUIRED",
        ),
        (_advice("bad", quality=DataQuality.BAD), "EVIDENCE_QUALITY_NOT_GOOD"),
        (
            _advice("stale", observed_at=NOW - timedelta(hours=2)),
            "EVIDENCE_STALE",
        ),
        (_advice("cal", calibration=False), "EVIDENCE_CALIBRATION_INVALID"),
        *(
            (
                _advice(f"corrected-{quality.value}", correction_quality=quality),
                "EVIDENCE_EFFECTIVE_BAD_CORRECTION",
            )
            for quality in (DataQuality.SUSPECT, DataQuality.BAD, DataQuality.MISSING)
        ),
    )
    for advice, reason in cases:
        repo = _repository(advices=(advice,))
        web, headers = _client(repo, "reviewer")
        response = web.post(
            f"{API_PREFIX}/decision-advice/{advice.advice_id}/review",
            headers=_headers(headers, f"review-{advice.advice_id}"),
            json={
                "version": 1,
                "decision": "APPROVED",
                "evidence_set_hash": advice.evidence_set_hash,
            },
        )
        assert response.status_code == 409
        assert response.json()["error"]["reason_code"] == reason

    self_advice = _advice("self", generated_by="platform")
    repo = _repository(advices=(self_advice,))
    web, headers = _client(repo, "platform")
    denied = web.post(
        f"{API_PREFIX}/decision-advice/self/review",
        headers=_headers(headers, "self-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "evidence_set_hash": self_advice.evidence_set_hash,
        },
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["reason_code"] == "ADVICE_SELF_REVIEW_FORBIDDEN"


def test_advice_approval_freezes_typed_evidence_and_lists_with_cursor() -> None:
    first, second = _advice("advice-a"), _advice("advice-b")
    repo = _repository(advices=(first, second))
    web, headers = _client(repo, "reviewer")
    page = web.get(f"{API_PREFIX}/decision-advice?limit=1")
    assert page.status_code == 200 and len(page.json()["data"]) == 1
    assert page.headers.get("X-Next-Cursor")
    approved = web.post(
        f"{API_PREFIX}/decision-advice/{first.advice_id}/review",
        headers=_headers(headers, "advice-approve"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "evidence_set_hash": first.evidence_set_hash,
        },
    )
    assert approved.status_code == 200
    payload = approved.json()["data"]
    assert payload["review_status"] == "APPROVED"
    assert payload["valid_until"] and payload["evidence_set_hash"] == first.evidence_set_hash
    assert payload["evidence"][0]["evidence_class"] == "OBSERVATION"
    assert web.patch(
        f"{API_PREFIX}/decision-advice/{first.advice_id}",
        headers=_headers(headers, "evidence-replace"),
        json={"evidence": []},
    ).status_code == 405


def test_evidence_ids_are_registry_only_and_inline_fact_claims_are_rejected() -> None:
    repo = _repository(evidence_registry=())
    web, headers = _client(repo, "analyst")
    missing = web.post(
        f"{API_PREFIX}/feeding-plans",
        headers=_headers(headers, "missing-evidence"),
        json=_plan_payload(evidence_ids=[f"forged-{index}" for index in range(6)]),
    )
    assert missing.status_code == 409
    assert missing.json()["error"]["reason_code"] == "EVIDENCE_REFERENCE_NOT_FOUND"

    inline = _plan_payload(evidence_ids=[f"forged-{index}" for index in range(6)])
    inline.update(
        {
            "evidence": _evidence_json(),
            "base_feed_rate": 1,
            "policy_approved_by": "browser-claims-approved",
            "factors": {"climate": 100},
            "node_id": "ED1-B",
        }
    )
    rejected = web.post(
        f"{API_PREFIX}/feeding-plans",
        headers=_headers(headers, "inline-evidence"),
        json=inline,
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["reason_code"] == "REQUEST_INVALID"
    paths = web.app.openapi()["paths"]
    assert not any("evidence-registry" in path or path.endswith("/evidence") for path in paths)

    trusted_repo = _repository()
    trusted_web, trusted_headers = _client(trusted_repo, "analyst")
    for gateway_code in ("UNKNOWN-GATEWAY", "GW-B"):
        target = _plan_payload()
        target["gateway_code"] = gateway_code
        denied_target = trusted_web.post(
            f"{API_PREFIX}/feeding-plans",
            headers=_headers(trusted_headers, f"gateway-{gateway_code}"),
            json=target,
        )
        assert denied_target.status_code == 409
        assert denied_target.json()["error"]["reason_code"] == "FEEDING_ACTIVE_GATEWAY_REQUIRED"


def test_water_advice_rejects_batch_only_and_future_facts_block_advice_and_plan() -> None:
    batch_evidence = Phase4EvidenceRecord(
        evidence_id="batch-only",
        evidence_class=EvidenceClass.BATCH,
        source_id="batch-a",
        station_id="station-a",
        batch_id="batch-a",
        source_type=EvidenceSourceType.MANUAL,
        quality=DataQuality.GOOD,
    )
    batch_advice_evidence = (batch_evidence,)
    batch_advice = DecisionAdviceRecord(
        advice_id="batch-water",
        station_id="station-a",
        batch_id="batch-a",
        advice_type="WATER_QUALITY",
        severity=AdviceSeverity.INFO,
        title="invalid batch-only water advice",
        content="must not approve",
        confidence=1,
        rule_version="rule-v1",
        generated_by="analyst",
        generated_at=NOW - timedelta(minutes=2),
        valid_from=NOW - timedelta(minutes=2),
        valid_until=NOW + timedelta(hours=1),
        evidence=batch_advice_evidence,
        evidence_set_hash=evidence_set_hash(batch_advice_evidence),
    )
    repo = _repository(advices=(batch_advice,), evidence_registry=batch_advice_evidence)
    reviewer, reviewer_headers = _client(repo, "reviewer")
    denied = reviewer.post(
        f"{API_PREFIX}/decision-advice/{batch_advice.advice_id}/review",
        headers=_headers(reviewer_headers, "batch-water-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "evidence_set_hash": batch_advice.evidence_set_hash,
        },
    )
    assert denied.status_code == 409
    assert denied.json()["error"]["reason_code"] == "ADVICE_REQUIRED_EVIDENCE_MISSING"

    future_advice = _advice("future-advice", observed_at=NOW + timedelta(hours=1))
    repo = _repository(advices=(future_advice,))
    reviewer, reviewer_headers = _client(repo, "reviewer")
    future_review = reviewer.post(
        f"{API_PREFIX}/decision-advice/{future_advice.advice_id}/review",
        headers=_headers(reviewer_headers, "future-advice-review"),
        json={
            "version": 1,
            "decision": "APPROVED",
            "evidence_set_hash": future_advice.evidence_set_hash,
        },
    )
    assert future_review.status_code == 409
    assert future_review.json()["error"]["reason_code"] == "EVIDENCE_FUTURE"

    future_registry = list(_feeding_evidence())
    future_registry[0] = replace(
        future_registry[0],
        observed_at=NOW + timedelta(hours=1),
        fresh_until=NOW + timedelta(hours=2),
    )
    repo = _repository(evidence_registry=tuple(future_registry))
    analyst, analyst_headers = _client(repo, "analyst")
    future_plan = analyst.post(
        f"{API_PREFIX}/feeding-plans",
        headers=_headers(analyst_headers, "future-plan"),
        json=_plan_payload(evidence_ids=[item.evidence_id for item in future_registry]),
    )
    assert future_plan.status_code == 409
    assert future_plan.json()["error"]["reason_code"] == "EVIDENCE_FUTURE"


def test_feeding_maker_checker_request_consumption_safety_lock_and_prepare_boundary() -> None:
    repo = _repository()
    approved = _approve_plan(repo)
    reviewer, reviewer_headers = _client(repo, "reviewer")
    reused = reviewer.post(
        f"{API_PREFIX}/feeding-plans/{approved['plan_id']}/review",
        headers=_headers(reviewer_headers, "review-reused"),
        json={
            "version": 3,
            "review_request_id": approved["review_request_id"],
            "decision": "APPROVED",
            "evidence_set_hash": approved["evidence_set_hash"],
        },
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["reason_code"] == "FEEDING_REVIEW_REQUEST_ALREADY_CONSUMED"

    control, control_headers = _client(repo, "control")
    lock = control.post(
        f"{API_PREFIX}/feeding/safety-locks",
        headers=_headers(control_headers, "lock"),
        json={"station_id": "station-a", "batch_id": "batch-a", "reason": "local inspection"},
    )
    assert lock.status_code == 201
    blocked = control.post(
        f"{API_PREFIX}/feeding-plans/{approved['plan_id']}/prepare-command",
        headers=_headers(control_headers, "prepare-blocked"),
        json={"version": 3, "evidence_set_hash": approved["evidence_set_hash"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["reason_code"] == "FEEDING_LOCAL_SAFETY_LOCK_ACTIVE"

    self_repo = _repository()
    maker, maker_headers, self_plan = _create_plan(self_repo, "platform", "self-plan")
    pending = maker.post(
        f"{API_PREFIX}/feeding-plans/{self_plan['plan_id']}/submit",
        headers=_headers(maker_headers, "self-plan-submit"),
        json={"version": 1, "evidence_set_hash": self_plan["evidence_set_hash"]},
    ).json()["data"]
    self_review = maker.post(
        f"{API_PREFIX}/feeding-plans/{self_plan['plan_id']}/review",
        headers=_headers(maker_headers, "self-plan-review"),
        json={
            "version": 2,
            "review_request_id": pending["review_request_id"],
            "decision": "APPROVED",
            "evidence_set_hash": self_plan["evidence_set_hash"],
        },
    )
    assert self_review.status_code == 403
    assert self_review.json()["error"]["reason_code"] == "FEEDING_SELF_REVIEW_FORBIDDEN"


@pytest.mark.parametrize("replacement_quality", [DataQuality.SUSPECT, DataQuality.BAD, DataQuality.MISSING])
def test_prepare_rechecks_correction_approved_after_plan_approval(
    replacement_quality: DataQuality,
) -> None:
    observation = ObservationFactRecord(
        event_id="source-count",
        ingest_message_id="ingest-count",
        station_id="station-a",
        gateway_id="gateway-a",
        sensor_id="sensor-count",
        metric_code=42403,
        observed_at=NOW - timedelta(minutes=1),
        value_text="100",
        source_type="DEVICE",
        quality=DataQuality.GOOD,
        time_source="DEVICE",
        trace_id="trace-count",
    )
    repo = _repository(observations=(observation,))
    approved = _approve_plan(repo, suffix=f"correction-{replacement_quality.value}")
    correction = repo.create_telemetry_correction(
        observation_event_id=observation.event_id,
        correction_type=TelemetryCorrectionType.RECLASSIFY_QUALITY,
        operation=TelemetryCorrectionOperation.APPLY,
        replacement_quality=replacement_quality,
        corrected_value=None,
        reason="post-approval quality correction",
        evidence_hash="a" * 64,
        supersedes_correction_id=None,
        revokes_correction_id=None,
        base_version=1,
        actor_id="platform",
        at=NOW,
        command=_write_command("platform", f"correction-create-{replacement_quality.value}"),
    ).value
    repo.review_telemetry_correction(
        correction.correction_id,
        expected_version=1,
        decision="APPROVED",
        reviewer_id="reviewer",
        supplied_payload_hash=correction.payload_hash,
        supplied_object_hash=correction.target_object_hash,
        supplied_scope_hash=correction.scope_hash,
        supplied_leaf_hash=correction.submitted_leaf_hash,
        at=NOW,
        command=_write_command("reviewer", f"correction-review-{replacement_quality.value}"),
    )
    assert repo.observation_has_blocking_correction(observation.event_id) is True

    control, control_headers = _client(repo, "control")
    blocked = control.post(
        f"{API_PREFIX}/feeding-plans/{approved['plan_id']}/prepare-command",
        headers=_headers(control_headers, f"prepare-corrected-{replacement_quality.value}"),
        json={"version": 3, "evidence_set_hash": approved["evidence_set_hash"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["reason_code"] == "EVIDENCE_EFFECTIVE_BAD_CORRECTION"


def test_daily_limit_is_atomic_under_concurrent_prepare_and_openapi_has_no_control_routes() -> None:
    repo = _repository()
    first = _approve_plan(repo, suffix="first")
    second = _approve_plan(repo, suffix="second")
    one, one_headers = _client(repo, "control")
    two, two_headers = _client(repo, "control")
    gate = Barrier(2)

    def prepare(web: TestClient, headers: dict[str, str], plan: dict[str, object], key: str):
        gate.wait()
        return web.post(
            f"{API_PREFIX}/feeding-plans/{plan['plan_id']}/prepare-command",
            headers=_headers(headers, key),
            json={"version": 3, "evidence_set_hash": plan["evidence_set_hash"]},
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(
            executor.map(
                lambda args: prepare(*args),
                [(one, one_headers, first, "prepare-one"), (two, two_headers, second, "prepare-two")],
            )
        )
    assert sorted(response.status_code for response in responses) == [201, 409]
    success = next(response for response in responses if response.status_code == 201).json()["data"]
    assert success["command_status"] == "PENDING_NOT_DISPATCHED"
    assert success["command"]["command_status"] == "PENDING_NOT_DISPATCHED"
    assert success["command"]["dispatch_registered"] is False
    failure = next(response for response in responses if response.status_code == 409)
    assert failure.json()["error"]["reason_code"] == "FEEDING_DAILY_LIMIT_EXCEEDED"

    paths = create_admin_app(repository=repo).openapi()["paths"]
    forbidden = (
        "/feeding-commands/{command_id}/dispatch",
        "/feeding-commands/{command_id}/receipts",
        "/feeding/emergency-stop",
    )
    assert not any(value in paths for value in forbidden)
    assert not any("SUCCEEDED" in str(operation) for operation in paths.values())
