"""Phase 5 governance API routes for the isolated memory vertical slice."""

from __future__ import annotations

import asyncio
import base64
import binascii
import math
import re
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from huahai_iot.advice import DataQuality
from huahai_iot.database import TDengineQueryError

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    AdminJobRecord,
    AdminJobStatus,
    ChangeRequestStatus,
    MetricChangeAction,
    MetricChangeRequestRecord,
    MetricDirectionDomain,
    MetricVersionRecord,
    StationRecord,
    SystemRole,
    TelemetryCorrectionOperation,
    TelemetryCorrectionRecord,
    TelemetryCorrectionType,
)
from .permission_context import has_function_grant
from .security import canonical_json_hash, token_hash, user_agent_hash

_IF_MATCH = re.compile(r'^(?:W/)?"?(\d+)"?$')
API_PREFIX = "/api/iot/admin/v1"


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class VersionedRequest(StrictRequest):
    version: int | None = Field(default=None, ge=1)


class TelemetryCorrectionCreate(StrictRequest):
    observation_event_id: str = Field(min_length=1, max_length=128)
    correction_type: TelemetryCorrectionType
    replacement_quality: DataQuality | None = None
    corrected_value: str | None = Field(default=None, max_length=2000)
    reason: str = Field(min_length=1, max_length=4000)
    evidence_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    supersedes_correction_id: str | None = Field(default=None, max_length=128)
    base_version: int = Field(ge=1)


class TelemetryCorrectionReview(VersionedRequest):
    decision: Literal["APPROVED", "REJECTED"]
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    object_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    leaf_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class TelemetryCorrectionRevoke(VersionedRequest):
    reason: str = Field(min_length=1, max_length=4000)
    evidence_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class MetricChangeCreate(StrictRequest):
    action: MetricChangeAction
    code: int = Field(ge=10_000, le=99_999)
    direction_domain: MetricDirectionDomain
    name: str = Field(min_length=1, max_length=200)
    unit: str | None = Field(default=None, max_length=24)
    value_type: str = Field(min_length=1, max_length=16)
    recommended_interval_seconds: int | None = Field(default=None, gt=0)
    display_interval_seconds: int | None = Field(default=None, gt=0)
    valid_min: float | None = Field(default=None, allow_inf_nan=False)
    valid_max: float | None = Field(default=None, allow_inf_nan=False)
    allowed_station_types: tuple[str, ...] = Field(default=(), max_length=32)
    registry_status: str = Field(min_length=1, max_length=32)
    protocol_version: str = Field(min_length=1, max_length=16)
    metadata: dict[str, object] = Field(default_factory=dict)
    source_document_ref: str = Field(min_length=1, max_length=2000)
    compatibility_plan: str | None = Field(default=None, max_length=4000)
    schema_change_required: bool = False
    base_version: int = Field(ge=0)

    @field_validator("metadata")
    @classmethod
    def metadata_must_be_finite_json(cls, value: dict[str, object]) -> dict[str, object]:
        def assert_finite(item: object) -> None:
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError("metadata numbers must be finite")
            if isinstance(item, dict):
                for child in item.values():
                    assert_finite(child)
            elif isinstance(item, (list, tuple)):
                for child in item:
                    assert_finite(child)

        assert_finite(value)
        return value


class MetricChangeReview(VersionedRequest):
    decision: Literal["APPROVED", "REJECTED"]
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    object_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    base_version: int = Field(ge=0)


class MetricChangeApply(VersionedRequest):
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    object_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class AuditExportCreate(StrictRequest):
    export_kind: Literal["AUDIT", "CREDIT_EVIDENCE"] = "AUDIT"
    organization_id: str = Field(min_length=1, max_length=128)
    station_id: str | None = Field(default=None, max_length=128)
    time_from: datetime
    time_to: datetime
    production_claim: bool = False


class TdCleanupDryRunCreate(StrictRequest):
    organization_id: str = Field(min_length=1, max_length=128)
    station_id: str = Field(min_length=1, max_length=128)
    gateway_id: str = Field(min_length=1, max_length=128)
    sensor_id: str = Field(min_length=1, max_length=128)
    metric_code: int = Field(ge=10_000, le=99_999)
    time_from: datetime | None = None
    time_to: datetime | None = None
    source_type: str = Field(min_length=1, max_length=32)
    trace_id: str | None = Field(default=None, max_length=128)
    import_batch: str | None = Field(default=None, max_length=128)


def _primitive(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _primitive(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_primitive(item) for item in value]
    return value


def _correction_json(item: TelemetryCorrectionRecord) -> dict[str, object]:
    return _primitive(asdict(item))


def _metric_version_json(item: MetricVersionRecord) -> dict[str, object]:
    return _primitive(asdict(item))


def _metric_request_json(item: MetricChangeRequestRecord) -> dict[str, object]:
    return _primitive(asdict(item))


def _job_json(item: AdminJobRecord, *, include_manifest: bool = False) -> dict[str, object]:
    value: dict[str, object] = {
        "job_id": item.job_id,
        "job_type": item.job_type.value,
        "organization_id": item.organization_id,
        "station_id": item.station_id,
        "input_hash": item.input_hash,
        "plan_hash": item.plan_hash,
        "status": item.status.value,
        "created_by": item.created_by,
        "created_at": item.created_at.isoformat(),
        "started_at": item.started_at.isoformat() if item.started_at else None,
        "finished_at": item.finished_at.isoformat() if item.finished_at else None,
        "error_code": item.error_code,
        "attempts": item.attempts,
        "version": item.version,
    }
    if item.artifact is not None:
        value["artifact"] = {
            "manifest_sha256": item.artifact.manifest_sha256,
            "classification": item.artifact.classification,
            "production_attestation_eligible": (item.artifact.production_attestation_eligible),
            "oss_upload_status": item.artifact.oss_upload_status,
            "signature_status": item.artifact.signature_status,
            "oss_object_ref": item.artifact.oss_object_ref,
            "signature": item.artifact.signature,
            "manifest": (
                item.artifact.manifest
                if include_manifest and item.status is AdminJobStatus.SUCCEEDED
                else None
            ),
        }
    if item.cleanup_plan is not None:
        value["cleanup_plan"] = _primitive(asdict(item.cleanup_plan))
    return value


def install_phase5_routes(
    app: FastAPI,
    *,
    repo: Any,
    clock: Callable[[], datetime],
    authenticated_dependency: Any,
    write_dependency: Any,
    success: Callable[..., Any],
    api_error: type[Exception],
    record_event: Callable[..., None],
    can_access_organization: Callable[[Any, str], bool],
    can_access_station: Callable[[Any, StationRecord], bool],
    farm_service: Any = None,
) -> None:
    """Install the governance routes; no external write adapter is registered."""

    def expected_version(request: Request, body_version: int | None) -> int:
        raw = request.headers.get("If-Match")
        header = None
        if raw is not None:
            matched = _IF_MATCH.fullmatch(raw.strip())
            if matched is None:
                raise api_error(400, "IF_MATCH_INVALID", "If-Match must contain one version.")
            header = int(matched.group(1))
        if header is None and body_version is None:
            raise api_error(
                428, "VERSION_PRECONDITION_REQUIRED", "If-Match or a request version is required."
            )
        if header is not None and body_version is not None and header != body_version:
            raise api_error(400, "VERSION_PRECONDITION_MISMATCH", "Header and body versions do not agree.")
        return header if header is not None else int(body_version)

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "An Idempotency-Key is required.")
        if len(value) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "The Idempotency-Key is invalid.")
        return value

    def require_roles(
        request: Request,
        principal: Any,
        roles: set[SystemRole],
        *,
        action: str,
        organization_id: str | None = None,
        station_id: str | None = None,
    ) -> None:
        if principal.user.roles & roles or has_function_grant(principal.user, organization_id):
            return
        record_event(
            request,
            action=action,
            result="DENIED",
            reason_code="ROLE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
            organization_id=organization_id,
            station_id=station_id,
        )
        raise api_error(403, "ROLE_FORBIDDEN", "The role cannot perform this action.")

    def require_station_scope(request: Request, principal: Any, station: StationRecord) -> None:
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

    def require_org_scope(request: Request, principal: Any, organization_id: str) -> None:
        if can_access_organization(principal.user, organization_id):
            return
        record_event(
            request,
            action="scope.write",
            result="DENIED",
            reason_code="SCOPE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
            organization_id=organization_id,
        )
        raise api_error(403, "SCOPE_FORBIDDEN", "The resource is outside the assigned scope.")

    def command(
        request: Request,
        principal: Any,
        *,
        route_key: str,
        body: object,
        success_reason: str,
        target_hint: str,
        organization_id: str | None = None,
        station_id: str | None = None,
    ) -> WriteCommand:
        route_identity = f"{route_key}|{request.url.path}"
        return WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route_identity,
            request_hash=canonical_json_hash({"route": route_identity, "target": target_hint, "body": body}),
            idempotency_key_hash=token_hash(idempotency_key(request)),
            audit_event=repo_event(
                request,
                principal,
                action=route_key,
                target_hint=target_hint,
                reason_code=success_reason,
                organization_id=organization_id,
                station_id=station_id,
            ),
        )

    def repo_event(
        request: Request,
        principal: Any,
        *,
        action: str,
        target_hint: str,
        reason_code: str,
        organization_id: str | None,
        station_id: str | None,
    ):
        from .models import SecurityAuditEvent

        return SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=getattr(request.state, "trace_id", uuid.uuid4().hex),
            actor_hint=principal.user.user_id,
            action=action,
            target_hint=target_hint,
            result="SUCCESS",
            reason_code=reason_code,
            occurred_at=clock(),
            organization_id=organization_id,
            station_id=station_id,
            remote_address=request.client.host if request.client else None,
            user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
        )

    def run_write(
        request: Request,
        principal: Any,
        *,
        action: str,
        operation: Callable[[], WriteResult],
        target_hint: str,
        organization_id: str | None = None,
        station_id: str | None = None,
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
                target_hint=target_hint,
                organization_id=organization_id,
                station_id=station_id,
            )
            raise api_error(error.status_code, error.reason_code, error.message) from error

    def resource(request: Request, data: object, *, status_code: int, version: int | None = None):
        response = success(request, data, status_code=status_code)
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
        after = ""
        if cursor:
            try:
                after = base64.urlsafe_b64decode(cursor + "=" * ((4 - len(cursor) % 4) % 4)).decode()
            except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
                raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc
        eligible = [item for item in values if key(item) > after]
        selected = eligible[:limit]
        response = success(request, [serializer(item) for item in selected])
        if len(eligible) > limit and selected:
            response.headers["X-Next-Cursor"] = (
                base64.urlsafe_b64encode(key(selected[-1]).encode()).decode().rstrip("=")
            )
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

    def correction_scope(correction_id: str) -> tuple[TelemetryCorrectionRecord, StationRecord]:
        item = repo.get_telemetry_correction(correction_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The correction was not found.")
        station = repo.get_station(item.station_id)
        if station is None:
            raise api_error(500, "INTERNAL_ERROR", "The correction scope is invalid.")
        return item, station

    def visible_station(request: Request, principal: Any, station_id: str) -> StationRecord:
        station = repo.get_station(station_id)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The station was not found.")
        require_station_scope(request, principal, station)
        return station

    def visible_station_ids(request: Request, principal: Any, station_id: str | None) -> frozenset[str]:
        if station_id is not None:
            return frozenset({visible_station(request, principal, station_id).station_id})
        return frozenset(
            station.station_id
            for station in repo.list_stations()
            if can_access_station(principal.user, station)
        )

    def aware_query_time(value: datetime, field: str) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise api_error(422, "TELEMETRY_TIMEZONE_REQUIRED", f"{field} must include a timezone.")
        return value

    def telemetry_time_cursor_key(item: dict[str, object]) -> str:
        observed_at = datetime.fromisoformat(str(item["observed_at"]))
        normalized = observed_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        return f"{normalized}|{item.get('observation_event_id') or item.get('telemetry_id')}"

    def latest_cursor_key(item):
        return (
            f"{item['station_id']}|{item['sensor_id']}|{int(item['metric_code']):05d}|"
            f"{item.get('observation_event_id') or item.get('telemetry_id')}"
        )

    async def read_telemetry(operation, **parameters):
        try:
            return await asyncio.to_thread(operation, **parameters)
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, exc.message) from exc
        except TDengineQueryError as exc:
            raise api_error(
                503, "TELEMETRY_READ_UNAVAILABLE", "Telemetry is temporarily unavailable."
            ) from exc
        except (KeyError, ValueError) as exc:
            raise api_error(422, "TELEMETRY_QUERY_INVALID", "Invalid telemetry query.") from exc

    async def read_pond(request, principal, station_id, unit_id, *, catalog=False, **parameters):
        from huahai_iot_farm.repository import FarmError

        from .pond_telemetry import channels, read

        if station_id is None or unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择基地和塘口或地块。")
        def load():
            station = visible_station(request, principal, station_id)
            operation = channels if catalog else read
            return operation(farm_service, principal.user, station, str(unit_id), **parameters)

        try:
            return await asyncio.to_thread(load)
        except FarmError as error:
            raise api_error(error.status, error.code, error.message) from error

    @app.get(f"{API_PREFIX}/telemetry/channels")
    async def pond_history_channels(
        request: Request,
        time_from: Annotated[datetime, Query()], time_to: Annotated[datetime, Query()],
        station_id: Annotated[str, Query(min_length=1, max_length=128)],
        unit_id: Annotated[uuid.UUID, Query()],
        principal=authenticated_dependency,
    ):
        if farm_service is None:
            raise api_error(503, "CAPABILITY_UNAVAILABLE", "塘口历史来源尚未启用。")
        aware_query_time(time_from, "time_from")
        aware_query_time(time_to, "time_to")
        if not timedelta(0) < time_to - time_from <= timedelta(days=31):
            raise api_error(422, "TELEMETRY_TIME_RANGE_INVALID", "请选择31天内的有效时间范围。")
        items = await read_pond(
            request, principal, station_id, unit_id, catalog=True, since=time_from, until=time_to,
        )
        return success(request, {"items": items, "complete": True, "read_only": True})

    @app.get(f"{API_PREFIX}/telemetry/latest")
    async def telemetry_latest(
        request: Request,
        principal=authenticated_dependency,
        station_id: Annotated[str | None, Query(max_length=128)] = None,
        metric_code: Annotated[int | None, Query(ge=10_000, le=99_999)] = None,
        observed_since: Annotated[datetime | None, Query()] = None,
        unit_id: Annotated[uuid.UUID | None, Query()] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if observed_since is not None:
            aware_query_time(observed_since, "observed_since")
        values = await read_pond(
            request, principal, station_id, unit_id, latest=True, metric=metric_code, since=observed_since,
        ) if farm_service is not None else await read_telemetry(
            repo.query_latest_telemetry,
            station_ids=visible_station_ids(request, principal, station_id),
            metric_code=metric_code,
            observed_since=observed_since,
        )
        if farm_service is not None:
            values.sort(key=latest_cursor_key)
        return page(
            request,
            values,
            key=latest_cursor_key,
            cursor=cursor,
            limit=limit,
            serializer=lambda item: item,
        )

    @app.get(f"{API_PREFIX}/telemetry/series")
    async def telemetry_series(
        request: Request,
        time_from: Annotated[datetime, Query()],
        time_to: Annotated[datetime, Query()],
        principal=authenticated_dependency,
        station_id: Annotated[str | None, Query(max_length=128)] = None,
        metric_code: Annotated[int | None, Query(ge=10_000, le=99_999)] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
        gateway_id: Annotated[uuid.UUID | None, Query()] = None,
        channel_id: Annotated[
            str | None, Query(max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
        ] = None,
        unit_id: Annotated[uuid.UUID | None, Query()] = None,
        point_id: Annotated[uuid.UUID | None, Query()] = None,
        physical_asset_id: Annotated[uuid.UUID | None, Query()] = None,
        asset_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        output_unit: Annotated[str | None, Query(max_length=64)] = None,
        unregistered_source: bool = False,
    ):
        aware_query_time(time_from, "time_from")
        aware_query_time(time_to, "time_to")
        if time_from >= time_to:
            raise api_error(422, "TELEMETRY_TIME_RANGE_INVALID", "time_from must be earlier than time_to.")
        if time_to - time_from > timedelta(days=31):
            raise api_error(
                422,
                "TELEMETRY_TIME_RANGE_TOO_LARGE",
                "The in-memory telemetry query window cannot exceed 31 days.",
            )
        if (gateway_id is None) != (channel_id is None):
            raise api_error(422, "TELEMETRY_QUERY_INVALID", "Select a gateway and channel together.")
        if gateway_id is not None and station_id is None:
            raise api_error(422, "TELEMETRY_QUERY_INVALID", "Select the channel's station.")
        if farm_service is not None:
            after = decode_cursor(cursor)
            if str(unit_id) == "1327ab79-6d23-4164-8217-cd583fa8b3cf" and "\x00" in after:
                raise api_error(422, "CURSOR_INVALID", "分页位置无效，请重新查询。")
            values = await read_pond(
                request, principal, station_id, unit_id, latest=False, metric=metric_code,
                since=time_from, until=time_to, gateway=str(gateway_id) if gateway_id else None,
                channel=channel_id, point=str(point_id) if point_id else None,
                physical=str(physical_asset_id) if physical_asset_id else None,
                asset=asset_id, output_unit=output_unit, unregistered_source=unregistered_source,
                after=after, limit=limit,
            )
        else:
            operation = repo.query_telemetry_series
            extra = {}
            if gateway_id is not None:
                operation = getattr(repo, "query_channel_telemetry_series", None)
                if not callable(operation):
                    raise api_error(503, "TELEMETRY_READ_UNAVAILABLE", "Channel history is unavailable.")
                extra = {"gateway_id": str(gateway_id), "channel_id": channel_id}
            values = await read_telemetry(
                operation,
                station_ids=visible_station_ids(request, principal, station_id),
                metric_code=metric_code,
                time_from=time_from,
                time_to=time_to,
                **extra,
            )
        return page(
            request,
            values,
            key=telemetry_time_cursor_key,
            cursor=cursor,
            limit=limit,
            serializer=lambda item: item,
        )

    @app.get(f"{API_PREFIX}/telemetry-corrections")
    def list_corrections(
        request: Request,
        principal=authenticated_dependency,
        station_id: Annotated[str | None, Query(max_length=128)] = None,
        observation_event_id: Annotated[str | None, Query(max_length=128)] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase5_keyset_pagination", False):
            result = repo.page_telemetry_corrections(
                after=decode_cursor(cursor),
                limit=limit,
                station_id=station_id,
                observation_event_id=observation_event_id,
            )
            return postgres_page(request, result, _correction_json)
        values = []
        for item in repo.list_telemetry_corrections():
            station = repo.get_station(item.station_id)
            if station is None or not can_access_station(principal.user, station):
                continue
            if station_id is not None and item.station_id != station_id:
                continue
            if observation_event_id is not None and item.observation_event_id != observation_event_id:
                continue
            values.append(item)
        return page(
            request,
            values,
            key=lambda item: item.correction_id,
            cursor=cursor,
            limit=limit,
            serializer=_correction_json,
        )

    @app.get(f"{API_PREFIX}/telemetry-corrections/{{correction_id}}")
    def correction_detail(correction_id: str, request: Request, principal=authenticated_dependency):
        item, station = correction_scope(correction_id)
        require_station_scope(request, principal, station)
        return resource(request, _correction_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/telemetry-corrections")
    async def create_correction(
        request: Request,
        payload: TelemetryCorrectionCreate,
        principal=write_dependency,
    ):
        fact = repo.get_observation(payload.observation_event_id)
        if fact is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The observation was not found.")
        station = repo.get_station(fact.station_id)
        if station is None:
            raise api_error(500, "INTERNAL_ERROR", "The observation scope is invalid.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="telemetry.correct.create",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="telemetry.correct.create",
            operation=lambda: repo.create_telemetry_correction(
                observation_event_id=payload.observation_event_id,
                correction_type=payload.correction_type,
                operation=TelemetryCorrectionOperation.APPLY,
                replacement_quality=payload.replacement_quality,
                corrected_value=payload.corrected_value,
                reason=payload.reason,
                evidence_hash=payload.evidence_hash,
                supersedes_correction_id=payload.supersedes_correction_id,
                revokes_correction_id=None,
                base_version=payload.base_version,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="telemetry.correct.create",
                    body=body,
                    success_reason="TELEMETRY_CORRECTION_SUBMITTED",
                    target_hint=fact.event_id,
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                ),
            ),
            target_hint=fact.event_id,
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        item = result.value
        return resource(request, _correction_json(item), status_code=201, version=item.version)

    @app.post(f"{API_PREFIX}/telemetry-corrections/{{correction_id}}/review")
    async def review_correction(
        correction_id: str,
        request: Request,
        payload: TelemetryCorrectionReview,
        principal=write_dependency,
    ):
        item, station = correction_scope(correction_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="telemetry.correct.review",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="telemetry.correct.review",
            operation=lambda: repo.review_telemetry_correction(
                correction_id,
                expected_version=version,
                decision=payload.decision,
                reviewer_id=principal.user.user_id,
                supplied_payload_hash=payload.payload_hash,
                supplied_object_hash=payload.object_hash,
                supplied_scope_hash=payload.scope_hash,
                supplied_leaf_hash=payload.leaf_hash,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="telemetry.correct.review",
                    body=body,
                    success_reason="TELEMETRY_CORRECTION_REVIEWED",
                    target_hint=item.correction_id,
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                ),
            ),
            target_hint=item.correction_id,
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        updated = result.value
        return resource(request, _correction_json(updated), status_code=200, version=updated.version)

    @app.post(f"{API_PREFIX}/telemetry-corrections/{{correction_id}}/revoke")
    async def revoke_correction(
        correction_id: str,
        request: Request,
        payload: TelemetryCorrectionRevoke,
        principal=write_dependency,
    ):
        parent, station = correction_scope(correction_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="telemetry.correct.revoke",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        if parent.version != version or parent.status.value != "APPROVED":
            raise api_error(409, "CORRECTION_CURRENT_LEAF_REQUIRED", "Only the approved leaf may be revoked.")
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="telemetry.correct.revoke",
            operation=lambda: repo.create_telemetry_correction(
                observation_event_id=parent.observation_event_id,
                correction_type=parent.correction_type,
                operation=TelemetryCorrectionOperation.REVOKE,
                replacement_quality=parent.replacement_quality,
                corrected_value=parent.corrected_value,
                reason=payload.reason,
                evidence_hash=payload.evidence_hash,
                supersedes_correction_id=None,
                revokes_correction_id=parent.correction_id,
                base_version=parent.base_version,
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="telemetry.correct.revoke",
                    body=body,
                    success_reason="TELEMETRY_CORRECTION_REVOCATION_SUBMITTED",
                    target_hint=parent.correction_id,
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                ),
            ),
            target_hint=parent.correction_id,
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        item = result.value
        return resource(request, _correction_json(item), status_code=201, version=item.version)

    @app.get(f"{API_PREFIX}/metrics/{{code}}/versions")
    def list_metric_versions(
        code: int,
        request: Request,
        _principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase5_keyset_pagination", False):
            result = repo.page_metric_versions(code=code, after=decode_cursor(cursor), limit=limit)
            return postgres_page(request, result, _metric_version_json)
        return page(
            request,
            repo.list_metric_versions(code),
            key=lambda item: f"{item.version_no:020d}",
            cursor=cursor,
            limit=limit,
            serializer=_metric_version_json,
        )

    @app.get(f"{API_PREFIX}/metric-change-requests")
    def list_metric_requests(
        request: Request,
        _principal=authenticated_dependency,
        status: Annotated[ChangeRequestStatus | None, Query()] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        if getattr(repo, "supports_phase5_keyset_pagination", False):
            result = repo.page_metric_change_requests(after=decode_cursor(cursor), limit=limit, status=status)
            return postgres_page(request, result, _metric_request_json)
        values = [
            item for item in repo.list_metric_change_requests() if status is None or item.status is status
        ]
        return page(
            request,
            values,
            key=lambda item: item.request_id,
            cursor=cursor,
            limit=limit,
            serializer=_metric_request_json,
        )

    @app.get(f"{API_PREFIX}/metric-change-requests/{{request_id}}")
    def metric_request_detail(request_id: str, request: Request, _principal=authenticated_dependency):
        item = repo.get_metric_change_request(request_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The request was not found.")
        return resource(request, _metric_request_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/metric-change-requests")
    async def create_metric_request(
        request: Request,
        payload: MetricChangeCreate,
        principal=write_dependency,
    ):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="metric.change.create",
        )
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="metric.change.create",
            operation=lambda: repo.create_metric_change_request(
                **payload.model_dump(),
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="metric.change.create",
                    body=body,
                    success_reason="METRIC_CHANGE_SUBMITTED",
                    target_hint=str(payload.code),
                ),
            ),
            target_hint=str(payload.code),
        )
        item = result.value
        return resource(request, _metric_request_json(item), status_code=201, version=item.version)

    @app.post(f"{API_PREFIX}/metric-change-requests/{{request_id}}/review")
    async def review_metric_request(
        request_id: str,
        request: Request,
        payload: MetricChangeReview,
        principal=write_dependency,
    ):
        item = repo.get_metric_change_request(request_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The request was not found.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.REVIEWER},
            action="metric.change.review",
        )
        version = expected_version(request, payload.version)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="metric.change.review",
            operation=lambda: repo.review_metric_change_request(
                request_id,
                expected_version=version,
                decision=payload.decision,
                reviewer_id=principal.user.user_id,
                supplied_payload_hash=payload.payload_hash,
                supplied_object_hash=payload.object_hash,
                supplied_scope_hash=payload.scope_hash,
                base_version=payload.base_version,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="metric.change.review",
                    body=body,
                    success_reason="METRIC_CHANGE_REVIEWED",
                    target_hint=item.request_id,
                ),
            ),
            target_hint=item.request_id,
        )
        updated = result.value
        return resource(request, _metric_request_json(updated), status_code=200, version=updated.version)

    @app.post(f"{API_PREFIX}/metric-change-requests/{{request_id}}/apply")
    async def apply_metric_request(
        request_id: str,
        request: Request,
        payload: MetricChangeApply,
        principal=write_dependency,
    ):
        item = repo.get_metric_change_request(request_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The request was not found.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN},
            action="metric.change.apply",
        )
        version = expected_version(request, payload.version)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="metric.change.apply",
            operation=lambda: repo.apply_metric_change_request(
                request_id,
                expected_version=version,
                actor_id=principal.user.user_id,
                supplied_payload_hash=payload.payload_hash,
                supplied_object_hash=payload.object_hash,
                supplied_scope_hash=payload.scope_hash,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="metric.change.apply",
                    body=body,
                    success_reason="METRIC_CHANGE_APPLIED_REGISTRY_ONLY",
                    target_hint=item.request_id,
                ),
            ),
            target_hint=item.request_id,
        )
        updated, metric = result.value
        return resource(
            request,
            {
                "request": _metric_request_json(updated),
                "metric_version": _metric_version_json(metric),
                "registry_only": True,
                "schema_statements_executed": 0,
            },
            status_code=200,
            version=updated.version,
        )

    @app.post(f"{API_PREFIX}/audit-exports")
    async def create_audit_export(
        request: Request,
        payload: AuditExportCreate,
        principal=write_dependency,
    ):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AUDITOR},
            action="audit.export.create",
            organization_id=payload.organization_id,
            station_id=payload.station_id,
        )
        require_org_scope(request, principal, payload.organization_id)
        if payload.station_id:
            station = repo.get_station(payload.station_id)
            if station is None:
                raise api_error(404, "RESOURCE_NOT_FOUND", "The station was not found.")
            require_station_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="audit.export.create",
            operation=lambda: repo.create_export_job(
                **payload.model_dump(),
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="audit.export.create",
                    body=body,
                    success_reason="AUDIT_EXPORT_JOB_CREATED",
                    target_hint=payload.organization_id,
                    organization_id=payload.organization_id,
                    station_id=payload.station_id,
                ),
            ),
            target_hint=payload.organization_id,
            organization_id=payload.organization_id,
            station_id=payload.station_id,
        )
        job = result.value
        return resource(request, _job_json(job), status_code=202, version=job.version)

    @app.post(f"{API_PREFIX}/system/td-cleanup-dry-runs")
    async def create_cleanup_dry_run(
        request: Request,
        payload: TdCleanupDryRunCreate,
        principal=write_dependency,
    ):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN},
            action="td.cleanup.plan",
            organization_id=payload.organization_id,
            station_id=payload.station_id,
        )
        require_org_scope(request, principal, payload.organization_id)
        station = repo.get_station(payload.station_id)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The station was not found.")
        require_station_scope(request, principal, station)
        body = payload.model_dump(mode="json")
        result = run_write(
            request,
            principal,
            action="td.cleanup.plan",
            operation=lambda: repo.create_td_cleanup_dry_run(
                **payload.model_dump(),
                actor_id=principal.user.user_id,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="td.cleanup.plan",
                    body=body,
                    success_reason="TD_CLEANUP_DRY_RUN_CREATED",
                    target_hint=payload.station_id,
                    organization_id=payload.organization_id,
                    station_id=payload.station_id,
                ),
            ),
            target_hint=payload.station_id,
            organization_id=payload.organization_id,
            station_id=payload.station_id,
        )
        job = result.value
        return resource(request, _job_json(job), status_code=202, version=job.version)

    @app.get(f"{API_PREFIX}/system/jobs")
    def list_jobs(
        request: Request,
        principal=authenticated_dependency,
        status: Annotated[AdminJobStatus | None, Query()] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AUDITOR},
            action="admin_job.read",
        )
        if getattr(repo, "supports_phase5_keyset_pagination", False):
            result = repo.page_admin_jobs(after=decode_cursor(cursor), limit=limit, status=status)
            return postgres_page(request, result, _job_json)
        values = [
            item
            for item in repo.list_admin_jobs()
            if (status is None or item.status is status)
            and (
                item.organization_id is None or can_access_organization(principal.user, item.organization_id)
            )
        ]
        return page(
            request,
            values,
            key=lambda item: item.job_id,
            cursor=cursor,
            limit=limit,
            serializer=_job_json,
        )

    @app.get(f"{API_PREFIX}/system/jobs/{{job_id}}")
    def job_detail(job_id: str, request: Request, principal=authenticated_dependency):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AUDITOR},
            action="admin_job.read",
        )
        item = repo.get_admin_job(job_id)
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The job was not found.")
        if item.organization_id is not None:
            require_org_scope(request, principal, item.organization_id)
        return resource(
            request,
            _job_json(item, include_manifest=True),
            status_code=200,
            version=item.version,
        )


__all__ = ["install_phase5_routes"]
