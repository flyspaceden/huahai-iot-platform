"""Phase 4 AI-advice review and controlled-feeding administration routes."""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot.advice import AdviceStatus
from huahai_iot.feeding import FeedingPlanStatus

from .permission_context import has_function_grant
from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    DecisionAdviceRecord,
    FeedingCommandDraftRecord,
    FeedingDailyLedgerRecord,
    FeedingPlanRecord,
    FeedingSafetyLockRecord,
    Phase4EvidenceRecord,
    SecurityAuditEvent,
    StationRecord,
    SystemRole,
)
from .security import canonical_json_hash, token_hash, user_agent_hash

API_PREFIX = "/api/iot/admin/v1"
_IF_MATCH = re.compile(r'^(?:W/)?"?([1-9][0-9]*)"?$')
AdminFeedingStatus = Literal[
    "DRAFT",
    "PENDING_REVIEW",
    "APPROVED",
    "REJECTED",
    "CANCELLED",
    "EXPIRED",
]


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class VersionedRequest(StrictRequest):
    version: int | None = Field(default=None, ge=1)


class AdviceReview(VersionedRequest):
    decision: Literal["APPROVED", "REJECTED"]
    evidence_set_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    comment: str | None = Field(default=None, max_length=2000)


class AdviceExpire(VersionedRequest):
    pass


class FeedingPlanCreate(StrictRequest):
    station_id: str = Field(min_length=1, max_length=128)
    batch_id: str = Field(min_length=1, max_length=128)
    gateway_code: str = Field(min_length=1, max_length=128)
    species: str = Field(min_length=1, max_length=128)
    growth_stage: str = Field(min_length=1, max_length=128)
    policy_version: str = Field(min_length=1, max_length=128)
    remaining_windows: int = Field(ge=1, le=100)
    machine_and_batch_limit_kg: float = Field(gt=0)
    evidence_ids: tuple[str, ...] = Field(min_length=6, max_length=64)
    valid_until: datetime


class FeedingPlanSubmit(VersionedRequest):
    evidence_set_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class FeedingPlanReview(VersionedRequest):
    review_request_id: str = Field(min_length=1, max_length=128)
    decision: Literal["APPROVED", "REJECTED"]
    evidence_set_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    comment: str | None = Field(default=None, max_length=2000)


class FeedingCommandPrepare(VersionedRequest):
    evidence_set_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class SafetyLockCreate(StrictRequest):
    station_id: str = Field(min_length=1, max_length=128)
    batch_id: str | None = Field(default=None, max_length=128)
    reason: str = Field(min_length=1, max_length=2000)


class SafetyLockReleaseRequest(VersionedRequest):
    pass


class SafetyLockRelease(VersionedRequest):
    release_request_id: str = Field(min_length=1, max_length=128)
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _enum(value: object) -> object:
    return value.value if hasattr(value, "value") else value


def _evidence_json(item: Phase4EvidenceRecord) -> dict[str, object]:
    return {
        "evidence_id": item.evidence_id,
        "evidence_class": _enum(item.evidence_class),
        "source_id": item.source_id,
        "station_id": item.station_id,
        "batch_id": item.batch_id,
        "source_type": _enum(item.source_type),
        "quality": _enum(item.quality),
        "observed_at": item.observed_at.isoformat() if item.observed_at else None,
        "metric_code": item.metric_code,
        "value": item.value,
        "unit": item.unit,
        "fresh_until": item.fresh_until.isoformat() if item.fresh_until else None,
        "calibration_id": item.calibration_id,
        "calibration_valid_from": (
            item.calibration_valid_from.isoformat() if item.calibration_valid_from else None
        ),
        "calibration_valid_until": (
            item.calibration_valid_until.isoformat() if item.calibration_valid_until else None
        ),
        "calibration_revoked_at": (
            item.calibration_revoked_at.isoformat() if item.calibration_revoked_at else None
        ),
        "calibration_quality": item.calibration_quality,
        "calibration_purpose": item.calibration_purpose,
        "rate_kg_per_sec": item.rate_kg_per_sec,
        "effective_correction_quality": _enum(item.effective_correction_quality),
        "effective_correction_invalidates": item.effective_correction_invalidates,
    }


def _advice_json(item: DecisionAdviceRecord) -> dict[str, object]:
    return {
        "advice_id": item.advice_id,
        "station_id": item.station_id,
        "batch_id": item.batch_id,
        "advice_type": item.advice_type,
        "severity": _enum(item.severity),
        "title": item.title,
        "content": item.content,
        "confidence": item.confidence,
        "rule_version": item.rule_version,
        "generated_by": item.generated_by,
        "generated_at": item.generated_at.isoformat(),
        "valid_from": item.valid_from.isoformat(),
        "valid_until": item.valid_until.isoformat() if item.valid_until else None,
        "review_status": _enum(item.review_status),
        "reviewed_by": item.reviewed_by,
        "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
        "review_comment": item.review_comment,
        "evidence_set_hash": item.evidence_set_hash,
        "evidence": [_evidence_json(value) for value in item.evidence],
        "version": item.version,
    }


def _feeding_plan_json(item: FeedingPlanRecord) -> dict[str, object]:
    return {
        "plan_id": item.plan_id,
        "station_id": item.station_id,
        "batch_id": item.batch_id,
        "gateway_code": item.gateway_code,
        "node_id": item.node_id,
        "species": item.species,
        "growth_stage": item.growth_stage,
        "policy_version": item.policy_version,
        "surviving_count": item.surviving_count,
        "average_weight_kg": item.average_weight_kg,
        "average_age_days": item.average_age_days,
        "biomass_kg": item.biomass_kg,
        "target_daily_feed_kg": item.target_daily_feed_kg,
        "already_committed_today_kg": item.already_committed_today_kg,
        "target_kg": item.target_kg,
        "status": _enum(item.status),
        "created_by": item.created_by,
        "created_at": item.created_at.isoformat(),
        "valid_until": item.valid_until.isoformat(),
        "submitted_by": item.submitted_by,
        "submitted_at": item.submitted_at.isoformat() if item.submitted_at else None,
        "reviewed_by": item.reviewed_by,
        "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
        "review_comment": item.review_comment,
        "review_request_id": item.review_request_id,
        "review_request_consumed_at": (
            item.review_request_consumed_at.isoformat() if item.review_request_consumed_at else None
        ),
        "evidence_set_hash": item.evidence_set_hash,
        "evidence": [_evidence_json(value) for value in item.evidence],
        "version": item.version,
    }


def _ledger_json(item: FeedingDailyLedgerRecord) -> dict[str, object]:
    return {
        "ledger_id": item.ledger_id,
        "station_id": item.station_id,
        "batch_id": item.batch_id,
        "ledger_date": item.ledger_date.isoformat(),
        "daily_limit_kg": item.daily_limit_kg,
        "executed_kg": item.executed_kg,
        "reserved_kg": item.reserved_kg,
        "version": item.version,
    }


def _command_json(item: FeedingCommandDraftRecord) -> dict[str, object]:
    duration: int | float = int(item.duration_sec) if item.duration_sec.is_integer() else item.duration_sec
    return {
        "command_id": item.command_id,
        "plan_id": item.plan_id,
        "command_status": _enum(item.command_status),
        "target_kg": item.target_kg,
        "calibration_id": item.calibration_id,
        "evidence_set_hash": item.evidence_set_hash,
        "created_at": item.created_at.isoformat(),
        "expires_at": item.expires_at.isoformat(),
        "protocol_draft": {
            "code": 30212,
            "type": "json",
            "data": {"node_id": item.node_id, "duration_sec": duration},
        },
        "dispatch_registered": False,
        "version": item.version,
    }


def _safety_lock_json(item: FeedingSafetyLockRecord) -> dict[str, object]:
    return {
        "lock_id": item.lock_id,
        "station_id": item.station_id,
        "batch_id": item.batch_id,
        "reason": item.reason,
        "created_by": item.created_by,
        "created_at": item.created_at.isoformat(),
        "status": _enum(item.status),
        "release_request_id": item.release_request_id,
        "release_request_hash": item.release_request_hash,
        "release_requested_by": item.release_requested_by,
        "release_requested_at": (
            item.release_requested_at.isoformat() if item.release_requested_at else None
        ),
        "released_by": item.released_by,
        "released_at": item.released_at.isoformat() if item.released_at else None,
        "version": item.version,
    }


def install_phase4_routes(
    app: FastAPI,
    *,
    repo: Any,
    clock: Callable[[], datetime],
    authenticated_dependency: Any,
    write_dependency: Any,
    success: Callable[..., Any],
    api_error: type[Exception],
    record_event: Callable[..., None],
    can_access_station: Callable[[Any, StationRecord], bool],
) -> None:
    """Install the v1 review/prepare slice without dispatch or receipt routes."""

    def expected_version(request: Request, body_version: int | None) -> int:
        raw = request.headers.get("If-Match")
        header = None
        if raw is not None:
            matched = _IF_MATCH.fullmatch(raw.strip())
            if matched is None:
                raise api_error(400, "IF_MATCH_INVALID", "If-Match must contain one resource version.")
            header = int(matched.group(1))
        if header is None and body_version is None:
            raise api_error(
                428, "VERSION_PRECONDITION_REQUIRED", "If-Match or a request version is required."
            )
        if header is not None and body_version is not None and header != body_version:
            raise api_error(
                400, "VERSION_PRECONDITION_MISMATCH", "If-Match and request version do not agree."
            )
        return header if header is not None else int(body_version)

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "An Idempotency-Key is required.")
        if len(value) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "The Idempotency-Key is invalid.")
        return value

    def require_roles(
        request: Request, principal: Any, roles: set[SystemRole], *, action: str, station: StationRecord
    ) -> None:
        if principal.user.roles & roles or has_function_grant(principal.user, station.organization_id):
            return
        record_event(
            request,
            action=action,
            result="DENIED",
            reason_code="ROLE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        raise api_error(403, "ROLE_FORBIDDEN", "The role cannot perform this action.")

    def require_scope(request: Request, principal: Any, station: StationRecord) -> None:
        if can_access_station(principal.user, station):
            return
        record_event(
            request,
            action="scope.write",
            result="DENIED",
            reason_code="SCOPE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        raise api_error(403, "SCOPE_FORBIDDEN", "The resource is outside the assigned scope.")

    def station(identifier: str) -> StationRecord:
        value = repo.get_station(identifier)
        if value is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        return value

    def command(
        request: Request,
        principal: Any,
        *,
        route_key: str,
        body: object,
        success_reason: str,
        station_value: StationRecord,
        target_hint: str,
    ) -> WriteCommand:
        route_identity = f"{route_key}|{request.url.path}"
        return WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route_identity,
            request_hash=canonical_json_hash({"route": route_identity, "target": target_hint, "body": body}),
            idempotency_key_hash=token_hash(idempotency_key(request)),
            audit_event=SecurityAuditEvent(
                event_id=uuid.uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid.uuid4().hex),
                actor_hint=principal.user.user_id,
                action=route_key,
                target_hint=target_hint,
                result="SUCCESS",
                reason_code=success_reason,
                occurred_at=clock(),
                organization_id=station_value.organization_id,
                station_id=station_value.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

    def run_write(
        request: Request,
        principal: Any,
        action: str,
        operation: Callable[[], WriteResult],
        station_value: StationRecord,
        target: str,
    ) -> WriteResult:
        try:
            return operation()
        except MetadataRepositoryError as error:
            record_event(
                request,
                action=action,
                result="CONFLICT" if error.status_code == 409 else "DENIED",
                reason_code=error.reason_code,
                actor_hint=principal.user.user_id,
                target_hint=target,
                organization_id=station_value.organization_id,
                station_id=station_value.station_id,
            )
            raise api_error(error.status_code, error.reason_code, error.message) from error

    def resource(request: Request, value: object, *, status_code: int, version: int | None):
        response = success(request, value, status_code=status_code)
        if version is not None:
            response.headers["ETag"] = f'"{version}"'
        return response

    def page(
        request: Request,
        values: list[Any],
        *,
        key: Callable[[Any], str],
        cursor: str | None,
        limit: int,
        serializer: Callable[[Any], object],
    ):
        after = decode_cursor(cursor)
        eligible = [value for value in values if key(value) > after]
        selected = eligible[:limit]
        response = success(request, [serializer(value) for value in selected])
        if len(eligible) > limit and selected:
            response.headers["X-Next-Cursor"] = encode_cursor(key(selected[-1]))
        return response

    def decode_cursor(cursor: str | None) -> str:
        if not cursor:
            return ""
        try:
            return base64.urlsafe_b64decode(cursor + "=" * ((4 - len(cursor) % 4) % 4)).decode()
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc

    def encode_cursor(value: str) -> str:
        return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")

    def postgres_page(request: Request, result: Any, serializer: Callable[[Any], object]):
        response = success(request, [serializer(value) for value in result.items])
        if result.next_key is not None:
            response.headers["X-Next-Cursor"] = encode_cursor(result.next_key)
        return response

    def advice_with_station(advice_id: str) -> tuple[DecisionAdviceRecord, StationRecord]:
        item = repo.get_advice(advice_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        return item, station(item.station_id)

    def plan_with_station(plan_id: str) -> tuple[FeedingPlanRecord, StationRecord]:
        item = repo.get_feeding_plan(plan_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        return item, station(item.station_id)

    @app.get(f"{API_PREFIX}/decision-advice")
    async def list_advice(
        request: Request,
        principal=authenticated_dependency,
        review_status: Annotated[AdviceStatus | None, Query()] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase4_keyset_pagination", False):
            result = repo.page_advices(after=decode_cursor(cursor), limit=limit, review_status=review_status)
            return postgres_page(request, result, _advice_json)
        visible = [
            item
            for item in repo.list_advices()
            if (station_value := repo.get_station(item.station_id))
            and can_access_station(principal.user, station_value)
            and (review_status is None or item.review_status is review_status)
        ]
        return page(
            request,
            visible,
            key=lambda item: item.advice_id,
            cursor=cursor,
            limit=limit,
            serializer=_advice_json,
        )

    @app.get(f"{API_PREFIX}/decision-advice/{{advice_id}}")
    async def advice_detail(advice_id: str, request: Request, principal=authenticated_dependency):
        item, station_value = advice_with_station(advice_id)
        require_scope(request, principal, station_value)
        return resource(request, _advice_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/decision-advice/{{advice_id}}/review")
    async def review_advice_route(
        advice_id: str, request: Request, payload: AdviceReview, principal=write_dependency
    ):
        item, station_value = advice_with_station(advice_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="advice.review",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            "advice.review",
            lambda: repo.review_advice(
                advice_id,
                expected_version=version,
                decision=AdviceStatus(payload.decision),
                reviewer_id=principal.user.user_id,
                supplied_evidence_set_hash=payload.evidence_set_hash,
                comment=payload.comment,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="advice.review",
                    body=body,
                    success_reason="ADVICE_REVIEW_RECORDED",
                    station_value=station_value,
                    target_hint=item.advice_id,
                ),
            ),
            station_value,
            item.advice_id,
        )
        updated = result.value
        return resource(request, _advice_json(updated), status_code=200, version=updated.version)

    @app.post(f"{API_PREFIX}/decision-advice/{{advice_id}}/expire")
    async def expire_advice_route(
        advice_id: str, request: Request, payload: AdviceExpire, principal=write_dependency
    ):
        item, station_value = advice_with_station(advice_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="advice.expire",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "advice.expire",
            lambda: repo.expire_advice(
                advice_id,
                expected_version=version,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="advice.expire",
                    body={"version": version},
                    success_reason="ADVICE_EXPIRED",
                    station_value=station_value,
                    target_hint=item.advice_id,
                ),
            ),
            station_value,
            item.advice_id,
        )
        updated = result.value
        return resource(request, _advice_json(updated), status_code=200, version=updated.version)

    @app.get(f"{API_PREFIX}/feeding-plans")
    async def list_feeding_plans(
        request: Request,
        principal=authenticated_dependency,
        status: Annotated[AdminFeedingStatus | None, Query()] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase4_keyset_pagination", False):
            result = repo.page_feeding_plans(after=decode_cursor(cursor), limit=limit, status=status)
            return postgres_page(request, result, _feeding_plan_json)
        visible = [
            item
            for item in repo.list_feeding_plans()
            if (station_value := repo.get_station(item.station_id))
            and can_access_station(principal.user, station_value)
            and (status is None or item.status.value == status)
        ]
        return page(
            request,
            visible,
            key=lambda item: item.plan_id,
            cursor=cursor,
            limit=limit,
            serializer=_feeding_plan_json,
        )

    @app.post(f"{API_PREFIX}/feeding-plans")
    async def create_feeding_plan_route(
        request: Request, payload: FeedingPlanCreate, principal=write_dependency
    ):
        station_value = station(payload.station_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AI_ANALYST},
            action="feeding.plan.create",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            "feeding.plan.create",
            lambda: repo.create_feeding_plan(
                station_id=station_value.station_id,
                batch_id=payload.batch_id,
                gateway_code=payload.gateway_code,
                species=payload.species,
                growth_stage=payload.growth_stage,
                policy_version=payload.policy_version,
                remaining_windows=payload.remaining_windows,
                machine_and_batch_limit_kg=payload.machine_and_batch_limit_kg,
                evidence_ids=payload.evidence_ids,
                valid_until=payload.valid_until,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.plan.create",
                    body=body,
                    success_reason="FEEDING_PLAN_CREATED_DRAFT",
                    station_value=station_value,
                    target_hint=payload.batch_id,
                ),
            ),
            station_value,
            payload.batch_id,
        )
        item = result.value
        return resource(request, _feeding_plan_json(item), status_code=201, version=item.version)

    @app.get(f"{API_PREFIX}/feeding-plans/{{plan_id}}")
    async def feeding_plan_detail(plan_id: str, request: Request, principal=authenticated_dependency):
        item, station_value = plan_with_station(plan_id)
        require_scope(request, principal, station_value)
        return resource(request, _feeding_plan_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/feeding-plans/{{plan_id}}/submit")
    async def submit_feeding_plan_route(
        plan_id: str, request: Request, payload: FeedingPlanSubmit, principal=write_dependency
    ):
        item, station_value = plan_with_station(plan_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AI_ANALYST},
            action="feeding.plan.submit",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "feeding.plan.submit",
            lambda: repo.submit_feeding_plan(
                plan_id,
                expected_version=version,
                actor_id=principal.user.user_id,
                supplied_evidence_set_hash=payload.evidence_set_hash,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.plan.submit",
                    body=payload.model_dump(mode="json"),
                    success_reason="FEEDING_PLAN_SUBMITTED",
                    station_value=station_value,
                    target_hint=item.plan_id,
                ),
            ),
            station_value,
            item.plan_id,
        )
        updated = result.value
        return resource(request, _feeding_plan_json(updated), status_code=200, version=updated.version)

    @app.post(f"{API_PREFIX}/feeding-plans/{{plan_id}}/review")
    async def review_feeding_plan_route(
        plan_id: str, request: Request, payload: FeedingPlanReview, principal=write_dependency
    ):
        item, station_value = plan_with_station(plan_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="feeding.plan.review",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "feeding.plan.review",
            lambda: repo.review_feeding_plan(
                plan_id,
                expected_version=version,
                review_request_id=payload.review_request_id,
                decision=FeedingPlanStatus(payload.decision),
                reviewer_id=principal.user.user_id,
                supplied_evidence_set_hash=payload.evidence_set_hash,
                comment=payload.comment,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.plan.review",
                    body=payload.model_dump(mode="json"),
                    success_reason="FEEDING_PLAN_REVIEW_APPLIED",
                    station_value=station_value,
                    target_hint=item.plan_id,
                ),
            ),
            station_value,
            item.plan_id,
        )
        updated = result.value
        return resource(request, _feeding_plan_json(updated), status_code=200, version=updated.version)

    @app.post(f"{API_PREFIX}/feeding-plans/{{plan_id}}/prepare-command")
    async def prepare_feeding_command_route(
        plan_id: str, request: Request, payload: FeedingCommandPrepare, principal=write_dependency
    ):
        item, station_value = plan_with_station(plan_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.CONTROL_OPERATOR},
            action="feeding.command.prepare",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "feeding.command.prepare",
            lambda: repo.prepare_feeding_command(
                plan_id,
                expected_version=version,
                actor_id=principal.user.user_id,
                supplied_evidence_set_hash=payload.evidence_set_hash,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.command.prepare",
                    body=payload.model_dump(mode="json"),
                    success_reason="FEEDING_COMMAND_PREPARED_NOT_DISPATCHED",
                    station_value=station_value,
                    target_hint=item.plan_id,
                ),
            ),
            station_value,
            item.plan_id,
        )
        draft, ledger, reservation = result.value
        command_data = _command_json(draft)
        return resource(
            request,
            {
                **command_data,
                "command": command_data,
                "ledger": _ledger_json(ledger),
                "reservation_id": reservation.reservation_id,
            },
            status_code=201,
            version=draft.version,
        )

    @app.get(f"{API_PREFIX}/feeding-ledgers")
    async def list_feeding_ledgers(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase4_keyset_pagination", False):
            result = repo.page_feeding_ledgers(after=decode_cursor(cursor), limit=limit)
            return postgres_page(request, result, _ledger_json)
        visible = [
            item
            for item in repo.list_feeding_ledgers()
            if (station_value := repo.get_station(item.station_id))
            and can_access_station(principal.user, station_value)
        ]
        return page(
            request,
            visible,
            key=lambda item: f"{item.ledger_date.isoformat()}:{item.ledger_id}",
            cursor=cursor,
            limit=limit,
            serializer=_ledger_json,
        )

    @app.get(f"{API_PREFIX}/feeding/safety-locks")
    async def list_safety_locks(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase4_keyset_pagination", False):
            result = repo.page_feeding_safety_locks(after=decode_cursor(cursor), limit=limit)
            return postgres_page(request, result, _safety_lock_json)
        visible = [
            item
            for item in repo.list_feeding_safety_locks()
            if (station_value := repo.get_station(item.station_id))
            and can_access_station(principal.user, station_value)
        ]
        return page(
            request,
            visible,
            key=lambda item: item.lock_id,
            cursor=cursor,
            limit=limit,
            serializer=_safety_lock_json,
        )

    @app.post(f"{API_PREFIX}/feeding/safety-locks")
    async def create_safety_lock(request: Request, payload: SafetyLockCreate, principal=write_dependency):
        station_value = station(payload.station_id)
        require_roles(
            request,
            principal,
            {
                SystemRole.PLATFORM_SUPER_ADMIN,
                SystemRole.CONTROL_OPERATOR,
                SystemRole.STATION_OPERATOR,
            },
            action="feeding.safety_lock.create",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        result = run_write(
            request,
            principal,
            "feeding.safety_lock.create",
            lambda: repo.create_feeding_safety_lock(
                station_id=station_value.station_id,
                batch_id=payload.batch_id,
                reason=payload.reason,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.safety_lock.create",
                    body=payload.model_dump(mode="json"),
                    success_reason="FEEDING_LOCAL_SAFETY_LOCK_CREATED",
                    station_value=station_value,
                    target_hint=payload.batch_id or station_value.station_id,
                ),
            ),
            station_value,
            payload.batch_id or station_value.station_id,
        )
        item = result.value
        return resource(request, _safety_lock_json(item), status_code=201, version=item.version)

    @app.post(f"{API_PREFIX}/feeding/safety-locks/{{lock_id}}/release-request")
    async def request_safety_lock_release(
        lock_id: str,
        request: Request,
        payload: SafetyLockReleaseRequest,
        principal=write_dependency,
    ):
        item = repo.get_feeding_safety_lock(lock_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        station_value = station(item.station_id)
        require_roles(
            request,
            principal,
            {
                SystemRole.PLATFORM_SUPER_ADMIN,
                SystemRole.CONTROL_OPERATOR,
            },
            action="feeding.safety_lock.release_request",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "feeding.safety_lock.release_request",
            lambda: repo.request_feeding_safety_lock_release(
                lock_id,
                expected_version=version,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.safety_lock.release_request",
                    body={"version": version},
                    success_reason="FEEDING_SAFETY_RELEASE_REQUESTED",
                    station_value=station_value,
                    target_hint=lock_id,
                ),
            ),
            station_value,
            lock_id,
        )
        updated = result.value
        return resource(request, _safety_lock_json(updated), status_code=200, version=updated.version)

    @app.post(f"{API_PREFIX}/feeding/safety-locks/{{lock_id}}/release")
    async def release_safety_lock(
        lock_id: str, request: Request, payload: SafetyLockRelease, principal=write_dependency
    ):
        item = repo.get_feeding_safety_lock(lock_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        station_value = station(item.station_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.CONTROL_OPERATOR},
            action="feeding.safety_lock.release",
            station=station_value,
        )
        require_scope(request, principal, station_value)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "feeding.safety_lock.release",
            lambda: repo.release_feeding_safety_lock(
                lock_id,
                expected_version=version,
                release_request_id=payload.release_request_id,
                supplied_request_hash=payload.request_hash,
                reviewer_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="feeding.safety_lock.release",
                    body=payload.model_dump(mode="json"),
                    success_reason="FEEDING_LOCAL_SAFETY_LOCK_RELEASED",
                    station_value=station_value,
                    target_hint=lock_id,
                ),
            ),
            station_value,
            lock_id,
        )
        updated = result.value
        return resource(request, _safety_lock_json(updated), status_code=200, version=updated.version)


__all__ = ["install_phase4_routes"]
