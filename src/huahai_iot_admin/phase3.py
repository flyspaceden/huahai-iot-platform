"""Phase 3 production-batch, quality-evidence and alert API slices."""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .generated_codes import generated_code
from .permission_context import has_function_grant
from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    AlertRecord,
    BatchStatus,
    InspectionAttachmentRecord,
    InspectionRecord,
    ProductionBatchRecord,
    SecurityAuditEvent,
    StationRecord,
    SystemRole,
)
from .security import canonical_json_hash, token_hash, user_agent_hash

API_PREFIX = "/api/iot/admin/v1"
_IF_MATCH = re.compile(r'^(?:W/)?"?([1-9][0-9]*)"?$')


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class VersionedRequest(StrictRequest):
    version: int | None = Field(default=None, ge=1)


class BatchCreate(StrictRequest):
    station_id: str = Field(min_length=1, max_length=128)
    batch_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    commodity: str = Field(min_length=1, max_length=256)
    planned_started_at: datetime | None = None


class BatchPatch(VersionedRequest):
    commodity: str | None = Field(default=None, min_length=1, max_length=256)
    planned_started_at: datetime | None = None


class BatchTransition(VersionedRequest):
    target_status: BatchStatus


class InspectionCreate(StrictRequest):
    batch_id: str = Field(min_length=1, max_length=128)
    result_payload: dict[str, object]
    source_type: Literal["LAB", "MANUAL", "TEST_GENERATOR"] = "MANUAL"


class InspectionRevision(StrictRequest):
    supersedes_revision_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)
    result_payload: dict[str, object]
    source_type: Literal["LAB", "MANUAL", "TEST_GENERATOR"] = "MANUAL"


class InspectionCancel(VersionedRequest):
    reason: str = Field(min_length=1, max_length=1024)


class AttachmentCreate(StrictRequest):
    filename: str = Field(min_length=1, max_length=256)
    content_type: Literal["application/pdf", "image/jpeg", "image/png"]
    byte_size: int = Field(ge=1, le=52_428_800)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChangeRequestApply(StrictRequest):
    change_request_id: str = Field(min_length=1, max_length=128)
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class AlertTransition(VersionedRequest):
    conclusion: str | None = Field(default=None, min_length=1, max_length=2048)
    evidence_ref: str | None = Field(default=None, min_length=1, max_length=512)


def _enum(value: object) -> object:
    return value.value if hasattr(value, "value") else value


def _batch_json(item: ProductionBatchRecord) -> dict[str, object]:
    return {
        "batch_id": item.batch_id,
        "station_id": item.station_id,
        "batch_code": item.batch_code,
        "commodity": item.commodity,
        "farm_managed": item.farm_managed,
        "planned_started_at": item.planned_started_at.isoformat() if item.planned_started_at else None,
        "status": _enum(item.status),
        "source_type": item.source_type,
        "version": item.version,
    }


def _inspection_json(item: InspectionRecord) -> dict[str, object]:
    return {
        "inspection_id": item.inspection_id,
        "original_inspection_id": item.original_inspection_id,
        "supersedes_revision_id": item.supersedes_inspection_id,
        "batch_id": item.batch_id,
        "revision_no": item.revision_no,
        "status": _enum(item.status),
        "result_payload": item.result_payload,
        "payload_hash": item.payload_hash,
        "created_by": item.created_by,
        "source_type": item.source_type,
        "created_at": item.created_at.isoformat(),
        "finalized_at": item.finalized_at.isoformat() if item.finalized_at else None,
        "finalized_by": item.finalized_by,
        "cancelled_at": item.cancelled_at.isoformat() if item.cancelled_at else None,
        "cancelled_by": item.cancelled_by,
        "cancellation_reason": item.cancellation_reason,
        "version": item.version,
    }


def _attachment_json(item: InspectionAttachmentRecord) -> dict[str, object]:
    # This intentionally exposes only registration metadata: no URL, bytes, or upload contract exists.
    return {
        "attachment_id": item.attachment_id,
        "inspection_id": item.inspection_id,
        "filename": item.filename,
        "content_type": item.content_type,
        "byte_size": item.byte_size,
        "sha256": item.sha256,
        "storage_status": _enum(item.storage_status),
        "created_by": item.created_by,
        "created_at": item.created_at.isoformat(),
    }


_ALERT_STATES = {"OPEN": 0, "ACKNOWLEDGED": 1}
_ALERT_LEVELS = {"CRITICAL": 0, "HIGH": 1, "WARNING": 2, "MEDIUM": 2, "LOW": 3, "INFO": 3}


def _alert_json(item: AlertRecord) -> dict[str, object]:
    return {
        "alert_id": item.alert_id,
        "station_id": item.station_id,
        "alert_code": item.alert_code,
        "severity": item.severity,
        "message": item.message,
        "source_type": item.source_type,
        "status": _enum(item.status),
        "acknowledged_by": item.acknowledged_by,
        "acknowledged_at": item.acknowledged_at.isoformat() if item.acknowledged_at else None,
        "resolved_by": item.resolved_by,
        "resolved_at": item.resolved_at.isoformat() if item.resolved_at else None,
        "suppressed_by": item.suppressed_by,
        "suppressed_at": item.suppressed_at.isoformat() if item.suppressed_at else None,
        "disposition_conclusion": item.disposition_conclusion,
        "disposition_evidence_ref": item.disposition_evidence_ref,
        "version": item.version,
    }


def _alert_order(item: AlertRecord) -> tuple[int, float, str]:
    """没确认的在前、确认了没处理的其次，这两类按严重程度；处理完的排最后，最近处理的在前。"""
    state = _ALERT_STATES.get(str(_enum(item.status)), 2)
    handled = item.resolved_at or item.suppressed_at
    if state == 2:
        return state, -handled.timestamp() if handled else 0.0, item.alert_id
    return state, _ALERT_LEVELS.get(item.severity, 9), item.alert_id


def install_phase3_routes(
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
    farm_batch_visibility: Callable[..., set[str]] | None = None,
) -> None:
    """Install Phase 3 without adding an object-store or scan endpoint."""

    def fail(error: MetadataRepositoryError) -> None:
        raise api_error(error.status_code, error.reason_code, error.message)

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
                400, "VERSION_PRECONDITION_MISMATCH", "If-Match and the request version do not agree."
            )
        return header if header is not None else int(body_version)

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

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "An Idempotency-Key is required.")
        if len(value) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "The Idempotency-Key is invalid.")
        return value

    def command(
        request: Request,
        principal: Any,
        *,
        route_key: str,
        body: object,
        success_reason: str,
        station: StationRecord,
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
                organization_id=station.organization_id,
                station_id=station.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

    def run_write(
        request: Request,
        principal: Any,
        action: str,
        operation: Callable[[], WriteResult],
        station: StationRecord,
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
                organization_id=station.organization_id,
                station_id=station.station_id,
            )
            fail(error)
        raise AssertionError("unreachable")

    def resource(request: Request, value: object, *, status_code: int, version: int | None) -> Any:
        response = success(request, value, status_code=status_code)
        if version is not None:
            response.headers["ETag"] = f'"{version}"'
        return response

    def page(
        request: Request,
        items: list[Any],
        *,
        key: Callable[[Any], str],
        cursor: str | None,
        limit: int,
        serializer: Callable[[Any], object],
    ) -> Any:
        after = ""
        if cursor:
            try:
                after = base64.urlsafe_b64decode(cursor + "=" * ((4 - len(cursor) % 4) % 4)).decode("utf-8")
            except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
                raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc
        eligible = [item for item in items if key(item) > after]
        selected = eligible[:limit]
        response = success(request, [serializer(item) for item in selected])
        if len(eligible) > limit and selected:
            response.headers["X-Next-Cursor"] = (
                base64.urlsafe_b64encode(key(selected[-1]).encode()).decode().rstrip("=")
            )
        return response

    def allowed_farm_batches(request, candidates, stations):
        return farm_batch_visibility(request, candidates, stations) if farm_batch_visibility else set()

    def station_for_batch(identifier: str, request: Request) -> tuple[ProductionBatchRecord, StationRecord]:
        batch = repo.get_batch(identifier)
        if batch is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        station = repo.get_station(batch.station_id)
        if station is None:
            raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
        if batch.farm_managed and str(batch.batch_id) not in allowed_farm_batches(request, [batch], {station.station_id: station}):
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        return batch, station

    def station_for_inspection(identifier: str, request: Request) -> tuple[InspectionRecord, StationRecord]:
        item = repo.get_inspection(identifier)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        _batch, station = station_for_batch(item.batch_id, request)
        return item, station

    @app.get(f"{API_PREFIX}/batches")
    def list_batches(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = Query(None, max_length=256),
    ):
        candidates = repo.list_batches()
        station_ids = {item.station_id for item in candidates}
        bulk_stations = getattr(repo, "get_stations", None)
        stations = bulk_stations(station_ids) if bulk_stations is not None else {
            identifier: repo.get_station(identifier) for identifier in station_ids
        }
        allowed = allowed_farm_batches(request, candidates, stations)
        visible = [
            item
            for item in candidates
            if (station := stations[item.station_id]) and can_access_station(principal.user, station)
            and (not item.farm_managed or str(item.batch_id) in allowed)
        ]
        return page(
            request,
            visible,
            key=lambda item: item.batch_code,
            cursor=cursor,
            limit=limit,
            serializer=_batch_json,
        )

    @app.post(f"{API_PREFIX}/batches")
    async def create_batch(request: Request, payload: BatchCreate, principal=write_dependency):
        station = repo.get_station(payload.station_id)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="batch.create",
            station=station,
        )
        require_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        code = payload.batch_code or generated_code(
            actor_id=principal.user.user_id,
            route="batch.create",
            field="batch_code",
            idempotency_key=idempotency_key(request),
            prefix="HH-BA",
        )
        result = run_write(
            request,
            principal,
            "batch.create",
            lambda: repo.create_batch(
                station_id=payload.station_id,
                batch_code=code,
                commodity=payload.commodity,
                planned_started_at=payload.planned_started_at,
                command=command(
                    request,
                    principal,
                    route_key="batch.create",
                    body=body,
                    success_reason="BATCH_CREATED_PLANNED",
                    station=station,
                    target_hint=code,
                ),
            ),
            station,
            code,
        )
        return resource(request, _batch_json(result.value), status_code=201, version=result.value.version)

    @app.get(f"{API_PREFIX}/batches/{{batch_code}}")
    def batch_detail(batch_code: str, request: Request, principal=authenticated_dependency):
        batch, station = station_for_batch(batch_code, request)
        require_scope(request, principal, station)
        return resource(request, _batch_json(batch), status_code=200, version=batch.version)

    @app.patch(f"{API_PREFIX}/batches/{{batch_code}}")
    async def patch_batch(batch_code: str, request: Request, payload: BatchPatch, principal=write_dependency):
        batch, station = station_for_batch(batch_code, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="batch.update",
            station=station,
        )
        require_scope(request, principal, station)
        if batch.farm_managed:
            raise api_error(409, "BATCH_FARM_WORKFLOW_REQUIRED", "请通过生产工作台的塘期和作业管理此批次。")
        changes = payload.model_dump(exclude_unset=True, exclude={"version"})
        if not changes:
            raise api_error(422, "PATCH_EMPTY", "At least one mutable field is required.")
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "batch.update",
            lambda: repo.update_batch(
                batch_code,
                expected_version=version,
                changes=changes,
                command=command(
                    request,
                    principal,
                    route_key="batch.update",
                    body={"version": version, **changes},
                    success_reason="BATCH_UPDATED",
                    station=station,
                    target_hint=batch.batch_code,
                ),
            ),
            station,
            batch.batch_code,
        )
        return resource(request, _batch_json(result.value), status_code=200, version=result.value.version)

    @app.post(f"{API_PREFIX}/batches/{{batch_code}}/transition")
    async def transition_batch(
        batch_code: str, request: Request, payload: BatchTransition, principal=write_dependency
    ):
        batch, station = station_for_batch(batch_code, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="batch.transition",
            station=station,
        )
        require_scope(request, principal, station)
        if batch.farm_managed:
            raise api_error(409, "BATCH_FARM_WORKFLOW_REQUIRED", "请通过生产工作台的塘期和作业管理此批次。")
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "batch.transition",
            lambda: repo.transition_batch(
                batch_code,
                expected_version=version,
                target_status=payload.target_status,
                command=command(
                    request,
                    principal,
                    route_key="batch.transition",
                    body={"version": version, "target_status": payload.target_status.value},
                    success_reason="BATCH_TRANSITIONED",
                    station=station,
                    target_hint=batch.batch_code,
                ),
            ),
            station,
            batch.batch_code,
        )
        return resource(request, _batch_json(result.value), status_code=200, version=result.value.version)

    @app.post(f"{API_PREFIX}/batches/{{batch_code}}/cancel")
    async def cancel_active_batch(
        batch_code: str, request: Request, payload: ChangeRequestApply, principal=write_dependency
    ):
        batch, station = station_for_batch(batch_code, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
            action="batch.cancel",
            station=station,
        )
        require_scope(request, principal, station)
        if batch.farm_managed:
            raise api_error(409, "BATCH_FARM_WORKFLOW_REQUIRED", "请通过生产工作台的塘期和作业管理此批次。")
        result = run_write(
            request,
            principal,
            "batch.cancel",
            lambda: repo.apply_phase3_change_request(
                payload.change_request_id,
                actor_id=principal.user.user_id,
                supplied_payload_hash=payload.payload_hash,
                expected_action="batch.cancel",
                expected_object_id=batch.batch_code,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="batch.cancel",
                    body=payload.model_dump(mode="json"),
                    success_reason="BATCH_CANCELLED",
                    station=station,
                    target_hint=batch.batch_code,
                ),
            ),
            station,
            batch.batch_code,
        )
        change_request, updated = result.value
        return resource(
            request,
            {"change_request_id": change_request.request_id, "batch": _batch_json(updated)},
            status_code=200,
            version=updated.version,
        )

    @app.get(f"{API_PREFIX}/inspections")
    def list_inspections(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = Query(None, max_length=256),
    ):
        candidates = repo.list_inspections()
        batch_ids = {item.batch_id for item in candidates}
        bulk_batches = getattr(repo, "get_batches", None)
        batches = bulk_batches(batch_ids) if bulk_batches is not None else {
            identifier: repo.get_batch(identifier) for identifier in batch_ids
        }
        station_ids = {batch.station_id for batch in batches.values() if batch}
        bulk_stations = getattr(repo, "get_stations", None)
        stations = bulk_stations(station_ids) if bulk_stations is not None else {
            identifier: repo.get_station(identifier) for identifier in station_ids
        }
        allowed = allowed_farm_batches(request, [batch for batch in batches.values() if batch], stations)
        visible = [
            item
            for item in candidates
            if (batch := batches[item.batch_id])
            and (station := stations[batch.station_id])
            and can_access_station(principal.user, station)
            and (not batch.farm_managed or str(batch.batch_id) in allowed)
        ]
        return page(
            request,
            visible,
            key=repo.inspection_cursor_key,
            cursor=cursor,
            limit=limit,
            serializer=_inspection_json,
        )

    @app.post(f"{API_PREFIX}/inspections")
    async def create_inspection(request: Request, payload: InspectionCreate, principal=write_dependency):
        batch, station = station_for_batch(payload.batch_id, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.INSPECTOR},
            action="inspection.create",
            station=station,
        )
        require_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            "inspection.create",
            lambda: repo.create_inspection(
                batch_id=batch.batch_id,
                result_payload=payload.result_payload,
                source_type=payload.source_type,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="inspection.create",
                    body=body,
                    success_reason="INSPECTION_CREATED_PENDING",
                    station=station,
                    target_hint=batch.batch_code,
                ),
            ),
            station,
            batch.batch_code,
        )
        return resource(
            request, _inspection_json(result.value), status_code=201, version=result.value.version
        )

    @app.get(f"{API_PREFIX}/inspections/{{inspection_id}}")
    def inspection_detail(inspection_id: str, request: Request, principal=authenticated_dependency):
        item, station = station_for_inspection(inspection_id, request)
        require_scope(request, principal, station)
        return resource(request, _inspection_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/inspections/{{inspection_id}}/revisions")
    async def revise_inspection(
        inspection_id: str, request: Request, payload: InspectionRevision, principal=write_dependency
    ):
        item, station = station_for_inspection(inspection_id, request)
        if payload.supersedes_revision_id != inspection_id:
            raise api_error(
                409,
                "INSPECTION_REVISION_BINDING_INVALID",
                "The revision must explicitly bind to its URL parent.",
            )
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.INSPECTOR},
            action="inspection.revise",
            station=station,
        )
        require_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            "inspection.revise",
            lambda: repo.append_inspection_revision(
                inspection_id,
                result_payload=payload.result_payload,
                source_type=payload.source_type,
                expected_version=payload.version,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="inspection.revise",
                    body={"inspection_id": inspection_id, **body},
                    success_reason="INSPECTION_REVISION_CREATED_PENDING",
                    station=station,
                    target_hint=inspection_id,
                ),
            ),
            station,
            inspection_id,
        )
        return resource(
            request, _inspection_json(result.value), status_code=201, version=result.value.version
        )

    @app.post(f"{API_PREFIX}/inspections/{{inspection_id}}/cancel")
    async def cancel_pending_inspection(
        inspection_id: str, request: Request, payload: InspectionCancel, principal=write_dependency
    ):
        item, station = station_for_inspection(inspection_id, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.INSPECTOR},
            action="inspection.cancel",
            station=station,
        )
        require_scope(request, principal, station)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "inspection.cancel",
            lambda: repo.cancel_pending_inspection(
                inspection_id,
                expected_version=version,
                reason=payload.reason,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="inspection.cancel",
                    body={"version": version, "reason": payload.reason},
                    success_reason="INSPECTION_CANCELLED",
                    station=station,
                    target_hint=item.inspection_id,
                ),
            ),
            station,
            item.inspection_id,
        )
        return resource(
            request, _inspection_json(result.value), status_code=200, version=result.value.version
        )

    @app.get(f"{API_PREFIX}/inspections/{{inspection_id}}/attachments")
    def list_attachments(
        inspection_id: str,
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = Query(None, max_length=256),
    ):
        _item, station = station_for_inspection(inspection_id, request)
        require_scope(request, principal, station)
        return page(
            request,
            repo.list_inspection_attachments(inspection_id),
            key=lambda item: item.attachment_id,
            cursor=cursor,
            limit=limit,
            serializer=_attachment_json,
        )

    @app.post(f"{API_PREFIX}/inspections/{{inspection_id}}/attachments")
    async def register_attachment(
        inspection_id: str, request: Request, payload: AttachmentCreate, principal=write_dependency
    ):
        _item, station = station_for_inspection(inspection_id, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.INSPECTOR},
            action="inspection.attachment.register",
            station=station,
        )
        require_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            "inspection.attachment.register",
            lambda: repo.register_inspection_attachment(
                inspection_id,
                filename=payload.filename,
                content_type=payload.content_type,
                byte_size=payload.byte_size,
                sha256=payload.sha256,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="inspection.attachment.register",
                    body=body,
                    success_reason="INSPECTION_ATTACHMENT_QUARANTINED",
                    station=station,
                    target_hint=inspection_id,
                ),
            ),
            station,
            inspection_id,
        )
        return resource(request, _attachment_json(result.value), status_code=201, version=None)

    @app.post(f"{API_PREFIX}/inspections/{{inspection_id}}/finalize")
    async def finalize_inspection(
        inspection_id: str, request: Request, payload: ChangeRequestApply, principal=write_dependency
    ):
        item, station = station_for_inspection(inspection_id, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
            action="inspection.finalize",
            station=station,
        )
        require_scope(request, principal, station)
        result = run_write(
            request,
            principal,
            "inspection.finalize",
            lambda: repo.apply_phase3_change_request(
                payload.change_request_id,
                actor_id=principal.user.user_id,
                supplied_payload_hash=payload.payload_hash,
                expected_action="inspection.finalize",
                expected_object_id=inspection_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="inspection.finalize",
                    body=payload.model_dump(mode="json"),
                    success_reason="INSPECTION_FINALIZED",
                    station=station,
                    target_hint=inspection_id,
                ),
            ),
            station,
            inspection_id,
        )
        change_request, updated = result.value
        return resource(
            request,
            {"change_request_id": change_request.request_id, "inspection": _inspection_json(updated)},
            status_code=200,
            version=updated.version,
        )

    @app.get(f"{API_PREFIX}/alerts")
    def list_alerts(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = Query(None, max_length=256),
        offset: int | None = Query(None, ge=0, le=10_000_000),
        station_id: str | None = Query(None, max_length=128),
        severity: str | None = Query(None, max_length=64),
        status: str | None = Query(None, max_length=32),
        q: str | None = Query(None, max_length=64),
    ):
        # severity 可以给几个，用逗号隔开；给了 offset 就按页码取，总数在响应头 X-Total-Count
        if offset is not None and cursor:
            raise api_error(422, "VALIDATION_FAILED", "Use either offset or cursor.")
        wanted, levels = (q or "").strip().casefold(), set(severity.split(",")) if severity else None
        candidates = [
            item
            for item in repo.list_alerts()
            if (station_id is None or item.station_id == station_id)
            and (levels is None or item.severity in levels)
            and (status is None or _enum(item.status) == status)
            and any(wanted in text.casefold() for text in (item.message, item.alert_code, item.alert_id))
        ]
        stations = {identifier: repo.get_station(identifier) for identifier in {item.station_id for item in candidates}}
        visible = [
            item
            for item in candidates
            if (station := stations[item.station_id]) and can_access_station(principal.user, station)
        ]
        if offset is None:
            # 库里把两类事件各自排好再接起来，不是整体有序；按编号重排，游标翻页才不会漏
            return page(
                request,
                sorted(visible, key=lambda item: item.alert_id),
                key=lambda item: item.alert_id,
                cursor=cursor,
                limit=limit,
                serializer=_alert_json,
            )
        visible.sort(key=_alert_order)
        response = success(request, [_alert_json(item) for item in visible[offset : offset + limit]])
        response.headers["X-Total-Count"] = str(len(visible))
        return response

    def alert_station(alert_id: str) -> tuple[AlertRecord, StationRecord]:
        item = repo.get_alert(alert_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        station = repo.get_station(item.station_id)
        if station is None:
            raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
        return item, station

    @app.get(f"{API_PREFIX}/alerts/{{alert_id}}")
    def alert_detail(alert_id: str, request: Request, principal=authenticated_dependency):
        item, station = alert_station(alert_id)
        require_scope(request, principal, station)
        return resource(request, _alert_json(item), status_code=200, version=item.version)

    def install_alert_transition(
        path_action: str, action: str, roles: set[SystemRole], success_reason: str
    ) -> None:
        @app.post(f"{API_PREFIX}/alerts/{{alert_id}}/{path_action}")
        async def transition_alert(
            alert_id: str, request: Request, payload: AlertTransition, principal=write_dependency
        ):
            item, station = alert_station(alert_id)
            require_roles(request, principal, roles, action=f"alert.{action}", station=station)
            require_scope(request, principal, station)
            version = expected_version(request, payload.version)
            result = run_write(
                request,
                principal,
                f"alert.{action}",
                lambda: repo.transition_alert(
                    alert_id,
                    expected_version=version,
                    action=action,
                    actor_id=principal.user.user_id,
                    at=clock(),
                    conclusion=payload.conclusion,
                    evidence_ref=payload.evidence_ref,
                    command=command(
                        request,
                        principal,
                        route_key=f"alert.{action}",
                        body={
                            "version": version,
                            "conclusion": payload.conclusion,
                            "evidence_ref": payload.evidence_ref,
                        },
                        success_reason=success_reason,
                        station=station,
                        target_hint=item.alert_id,
                    ),
                ),
                station,
                item.alert_id,
            )
            return resource(request, _alert_json(result.value), status_code=200, version=result.value.version)

    install_alert_transition(
        "ack",
        "ack",
        {
            SystemRole.PLATFORM_SUPER_ADMIN,
            SystemRole.ORG_ADMIN,
            SystemRole.STATION_OPERATOR,
            SystemRole.CONTROL_OPERATOR,
        },
        "ALERT_ACKNOWLEDGED",
    )
    install_alert_transition(
        "acknowledge",
        "ack",
        {
            SystemRole.PLATFORM_SUPER_ADMIN,
            SystemRole.ORG_ADMIN,
            SystemRole.STATION_OPERATOR,
            SystemRole.CONTROL_OPERATOR,
        },
        "ALERT_ACKNOWLEDGED",
    )
    install_alert_transition(
        "resolve",
        "resolve",
        {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
        "ALERT_RESOLVED",
    )
    install_alert_transition(
        "suppress",
        "suppress",
        {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
        "ALERT_SUPPRESSED",
    )


__all__ = ["install_phase3_routes"]
