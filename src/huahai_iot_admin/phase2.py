"""Phase 2 metadata CRUD routes for the isolated administration API."""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from huahai_iot import remote_monitoring

from .generated_codes import generated_code
from .permission_context import has_function_grant
from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    ChangeRequestRecord,
    ChangeRequestStatus,
    GatewayCredentialRecord,
    GatewayRecord,
    GatewayStatus,
    OrganizationRecord,
    OrganizationStatus,
    SecurityAuditEvent,
    SensorCalibrationRecord,
    SensorRecord,
    SensorStatus,
    StationRecord,
    StationStatus,
    SystemRole,
)
from .pond_request_context import current_pond_request
from .security import canonical_json_hash, token_hash, user_agent_hash
from .sensor_documents import DocumentUploadRequest, validate_upload

API_PREFIX = "/api/iot/admin/v1"
_IF_MATCH = re.compile(r'^(?:W/)?"?([1-9][0-9]*)"?$')
# 仓库层把并发冲突也包成 409；它们不是业务拒绝，要让客户端用同一个键重试。
RETRYABLE_WRITE_REASONS = frozenset({"SERIALIZATION_CONFLICT", "IDEMPOTENCY_REQUEST_IN_PROGRESS"})


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class VersionedRequest(StrictRequest):
    version: int | None = Field(default=None, ge=1)


class OrganizationCreate(StrictRequest):
    name: str = Field(min_length=1, max_length=256)
    credit_subject_ref: str | None = Field(default=None, min_length=1, max_length=256)


class OrganizationPatch(VersionedRequest):
    name: str | None = Field(default=None, min_length=1, max_length=256)
    credit_subject_ref: str | None = Field(default=None, max_length=256)
    # 公司类型（水产养殖 / 锦鲤养殖场）；不传不改，传 null 不允许
    business_type: Literal["AQUACULTURE", "KOI"] | None = None

    @field_validator("business_type")
    @classmethod
    def _business_type_not_null(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("business_type cannot be null")
        return value


class OrganizationTransition(VersionedRequest):
    target_status: OrganizationStatus


class RemoteMonitoringRequest(StrictRequest):
    enabled: bool = True
    bbox_wgs84: tuple[float, float, float, float]
    ownership_status: Literal["CONFIRMED", "UNCONFIRMED"] = "UNCONFIRMED"


class StationCreate(StrictRequest):
    organization_id: str = Field(min_length=1, max_length=128)
    station_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    name: str = Field(min_length=1, max_length=256)
    station_type: Literal["CROP", "LIVESTOCK", "POULTRY", "AQUACULTURE", "LAB", "MIXED"]
    subtype: str | None = Field(default=None, max_length=128)
    province: str | None = Field(default=None, max_length=64)
    city: str | None = Field(default=None, max_length=64)
    district: str | None = Field(default=None, max_length=64)
    address_detail: str | None = Field(default=None, max_length=512)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    remote_monitoring: RemoteMonitoringRequest | None = None


class StationPatch(VersionedRequest):
    name: str | None = Field(default=None, min_length=1, max_length=256)
    station_type: Literal["CROP", "LIVESTOCK", "POULTRY", "AQUACULTURE", "LAB", "MIXED"] | None = None
    subtype: str | None = Field(default=None, max_length=128)
    province: str | None = Field(default=None, max_length=64)
    city: str | None = Field(default=None, max_length=64)
    district: str | None = Field(default=None, max_length=64)
    address_detail: str | None = Field(default=None, max_length=512)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    remote_monitoring: RemoteMonitoringRequest | None = None


class StationTransition(VersionedRequest):
    target_status: StationStatus


class GatewayCreate(StrictRequest):
    station_id: str = Field(min_length=1, max_length=128)
    gateway_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    node_id: str | None = Field(default=None, min_length=1, max_length=128)
    serial_no: str | None = Field(default=None, min_length=1, max_length=128)
    firmware_version: str | None = Field(default=None, max_length=64)


class GatewayPatch(VersionedRequest):
    serial_no: str | None = Field(default=None, max_length=128)
    firmware_version: str | None = Field(default=None, max_length=64)


class GatewayRename(VersionedRequest):
    display_name: str = Field(min_length=1, max_length=120)


class GatewayQuarantine(VersionedRequest):
    reason: str = Field(min_length=1, max_length=1024)


class CredentialCreate(StrictRequest):
    credential_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    hash_key_version: str = Field(min_length=1, max_length=64)
    valid_from: datetime
    valid_until: datetime | None = None


class SensorCreate(StrictRequest):
    gateway_id: str = Field(min_length=1, max_length=128)
    sensor_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    metric_code: int = Field(ge=10000, le=99999)
    modbus_address: int | None = Field(default=None, ge=0, le=247)
    install_position: str | None = Field(default=None, max_length=256)


class SensorPatch(VersionedRequest):
    gateway_id: str | None = Field(default=None, min_length=1, max_length=128)
    metric_code: int | None = Field(default=None, ge=10000, le=99999)
    modbus_address: int | None = Field(default=None, ge=0, le=247)
    install_position: str | None = Field(default=None, max_length=256)


class SensorTransition(VersionedRequest):
    target_status: SensorStatus


class CalibrationEvidence(StrictRequest):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=8, max_length=12_000_000)


class CalibrationCreate(StrictRequest):
    version_label: str = Field(min_length=1, max_length=64)
    parameters: dict[str, object]
    calibrated_by: str = Field(min_length=1, max_length=256)
    calibrated_at: datetime
    valid_from: datetime
    due_at: datetime | None = None
    source_type: Literal["LAB", "MANUAL", "LEGACY_IMPORT"] = "MANUAL"
    calibration_purpose: Literal["SENSOR_MEASUREMENT", "FEEDER_DURATION_TO_KG"] = "SENSOR_MEASUREMENT"
    quality_status: Literal["VERIFIED", "UNVERIFIED", "REJECTED"] = "UNVERIFIED"
    evidence_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    channel_instance_id: uuid.UUID | None = None
    evidence_file: CalibrationEvidence | None = None


class ChangeRequestCreate(StrictRequest):
    action: Literal[
        "gateway.activate",
        "gateway.revoke",
        "inspection.finalize",
        "batch.cancel",
        "sensor.calibrate",
    ]
    object_type: Literal["gateway", "inspection", "batch", "sensor"] = "gateway"
    object_id: str = Field(min_length=1, max_length=128)
    base_version: int = Field(ge=1)
    payload: dict[str, object]
    expires_at: datetime | None = None


class ChangeReview(StrictRequest):
    decision: Literal["APPROVE", "REJECT"]
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChangeApply(StrictRequest):
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class GatewayApprovalApply(ChangeApply):
    change_request_id: str = Field(min_length=1, max_length=128)


def _enum(value: object) -> object:
    return value.value if hasattr(value, "value") else value


def _organization_json(item: OrganizationRecord) -> dict[str, object]:
    return {
        "organization_id": item.organization_id,
        "name": item.name,
        "credit_subject_ref": item.credit_subject_ref,
        "status": _enum(item.status),
        "source_type": item.source_type,
        "data_truth": _enum(item.data_truth),
        "truth_label": item.truth_label,
        "field_telemetry_verified": item.field_telemetry_verified,
        "version": item.version,
        "business_type": item.business_type,
    }


def _station_json(item: StationRecord) -> dict[str, object]:
    result = {
        "station_id": item.station_id,
        "organization_id": item.organization_id,
        "station_code": item.station_code,
        "name": item.name,
        "station_type": item.station_type,
        "subtype": item.subtype,
        "province": item.province,
        "city": item.city,
        "district": item.district,
        "latitude": item.latitude,
        "longitude": item.longitude,
        "status": _enum(item.status),
        "source_type": item.source_type,
        "data_truth": _enum(item.data_truth),
        "truth_label": item.truth_label,
        "field_telemetry_verified": item.field_telemetry_verified,
        "gateway_count": item.gateway_count,
        "sensor_count": item.sensor_count,
        "batch_count": item.batch_count,
        "demo_capabilities": item.demo_capabilities,
        "version": item.version,
    }
    if item.address_detail is not None:
        result["address_detail"] = item.address_detail
    if item.remote_monitoring is not None:
        result["remote_monitoring"] = item.remote_monitoring
    return result


def _gateway_json(item: GatewayRecord) -> dict[str, object]:
    value = {
        "gateway_id": item.gateway_id,
        "station_id": item.station_id,
        "gateway_code": item.gateway_code,
        "node_id": item.node_id,
        "serial_no": item.serial_no,
        "firmware_version": item.firmware_version,
        "auth_status": _enum(item.auth_status),
        "version": item.version,
    }

    if item.display_name is not None:
        value.update(display_name=item.display_name, install_position=item.install_position)
    return value


def _credential_json(item: GatewayCredentialRecord) -> dict[str, object]:
    return {
        "credential_id": item.credential_id,
        "gateway_id": item.gateway_id,
        "version_no": item.version_no,
        "credential_hash_fingerprint": item.credential_hash[:12],
        "hash_key_version": item.hash_key_version,
        "valid_from": item.valid_from.isoformat(),
        "valid_until": item.valid_until.isoformat() if item.valid_until else None,
        "revoked_at": item.revoked_at.isoformat() if item.revoked_at else None,
    }


def _sensor_json(item: SensorRecord) -> dict[str, object]:
    return {
        "sensor_id": item.sensor_id,
        "gateway_id": item.gateway_id,
        "sensor_code": item.sensor_code,
        "metric_code": item.metric_code,
        "modbus_address": item.modbus_address,
        "install_position": item.install_position,
        "status": _enum(item.status),
        "version": item.version,
    }


def _calibration_json(item: SensorCalibrationRecord) -> dict[str, object]:
    return {
        "calibration_id": item.calibration_id,
        "sensor_id": item.sensor_id,
        "version_no": item.version_no,
        "version_label": item.version_label,
        "parameters": item.parameters,
        "calibrated_by": item.calibrated_by,
        "calibrated_at": item.calibrated_at.isoformat(),
        "valid_from": item.valid_from.isoformat(),
        "due_at": item.due_at.isoformat() if item.due_at else None,
        "source_type": item.source_type,
        "calibration_purpose": item.calibration_purpose,
        "quality_status": item.quality_status,
        "evidence_hash": item.evidence_hash,
        "revoked_at": item.revoked_at.isoformat() if item.revoked_at else None,
    }


def _change_request_json(item: ChangeRequestRecord) -> dict[str, object]:
    return {
        "request_id": item.request_id,
        "action": item.action,
        "object_type": item.object_type,
        "object_id": item.object_id,
        "organization_id": item.organization_id,
        "station_id": item.station_id,
        "payload": item.payload,
        "payload_hash": item.payload_hash,
        "scope_hash": item.scope_hash,
        "object_hash": item.object_hash,
        "evidence_hash": item.object_hash,
        "plan_hash": item.plan_hash,
        "base_version": item.base_version,
        "status": _enum(item.status),
        "created_by": item.created_by,
        "expires_at": item.expires_at.isoformat(),
        "submitted_at": item.submitted_at.isoformat() if item.submitted_at else None,
        "applied_at": item.applied_at.isoformat() if item.applied_at else None,
        "applied_by": item.applied_by,
        "intended_applier_id": item.intended_applier_id,
        "version": item.version,
        "reviews": [
            {
                **asdict(review),
                "reviewed_at": review.reviewed_at.isoformat(),
            }
            for review in item.reviews
        ],
    }


def install_phase2_routes(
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
    require_pond_context: bool = False,
) -> None:
    """Register the Phase 2 vertical slices without coupling to public APIs."""

    def fail(error: MetadataRepositoryError) -> None:
        raise api_error(error.status_code, error.reason_code, error.message)

    def stable_body(payload: BaseModel) -> dict[str, object]:
        return payload.model_dump(mode="json", exclude_none=False)

    def monitoring_request(value, principal, longitude, latitude, previous=None):
        expiry = dict(principal.user.role_valid_until)
        can_confirm = SystemRole.PLATFORM_SUPER_ADMIN in principal.user.roles and (
            SystemRole.PLATFORM_SUPER_ADMIN not in expiry or expiry[SystemRole.PLATFORM_SUPER_ADMIN] > clock()
        )
        try:
            remote_monitoring.configure(
                value, previous, longitude, latitude, clock(), can_confirm=can_confirm
            )
            return remote_monitoring.validate_request(value, longitude, latitude)
        except ValueError as error:
            raise api_error(
                403 if str(error) == "REMOTE_CONFIRMATION_FORBIDDEN" else 422,
                str(error),
                "请核对监测范围与归属确认权限。",
            ) from error

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "An Idempotency-Key is required.")
        if len(value) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "The Idempotency-Key is invalid.")
        return value

    def expected_version(request: Request, body_version: int | None) -> int:
        raw = request.headers.get("If-Match")
        header_version: int | None = None
        if raw is not None:
            matched = _IF_MATCH.fullmatch(raw.strip())
            if matched is None:
                raise api_error(400, "IF_MATCH_INVALID", "If-Match must contain one resource version.")
            header_version = int(matched.group(1))
        if header_version is None and body_version is None:
            raise api_error(
                428,
                "VERSION_PRECONDITION_REQUIRED",
                "If-Match or a request version is required.",
            )
        if header_version is not None and body_version is not None and header_version != body_version:
            raise api_error(
                400,
                "VERSION_PRECONDITION_MISMATCH",
                "If-Match and the request version do not agree.",
            )
        return header_version if header_version is not None else int(body_version)

    def aware(value: datetime, field: str) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise api_error(422, "DATETIME_TIMEZONE_REQUIRED", f"{field} must include a timezone.")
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

    def command(
        request: Request,
        principal: Any,
        *,
        route_key: str,
        body: object,
        success_reason: str,
        organization_id: str | None,
        station_id: str | None,
        target_hint: str,
        idempotent: bool,
    ) -> WriteCommand:
        key_hash = token_hash(idempotency_key(request)) if idempotent else None
        route_identity = f"{route_key}|{request.url.path}"
        request_hash = canonical_json_hash(
            {
                "route": route_identity,
                "target": target_hint,
                "body": body,
            }
        )
        return WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route_identity,
            request_hash=request_hash,
            idempotency_key_hash=key_hash,
            audit_event=SecurityAuditEvent(
                event_id=uuid.uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid.uuid4().hex),
                actor_hint=principal.user.user_id,
                action=route_key,
                target_hint=target_hint,
                result="SUCCESS",
                reason_code=success_reason,
                occurred_at=clock(),
                organization_id=organization_id,
                station_id=station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

    def run_write(
        request: Request,
        principal: Any,
        action: str,
        operation: Callable[[], WriteResult],
        *,
        organization_id: str | None,
        station_id: str | None,
        target_hint: str,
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
            fail(error)
        raise AssertionError("unreachable")

    def resource_response(request: Request, data: object, *, status_code: int, version: int | None = None):
        response = success(request, data, status_code=status_code)
        if version is not None:
            response.headers["ETag"] = f'"{version}"'
        return response

    def page_response(
        request: Request,
        items: list[Any],
        *,
        key: Callable[[Any], str],
        cursor: str | None,
        limit: int,
        serializer: Callable[[Any], object],
    ):
        after = ""
        if cursor:
            try:
                padding = "=" * ((4 - len(cursor) % 4) % 4)
                after = base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
            except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
                raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc
        eligible = [item for item in items if key(item) > after]
        page = eligible[:limit]
        response = success(request, [serializer(item) for item in page])
        if len(eligible) > limit and page:
            next_cursor = base64.urlsafe_b64encode(key(page[-1]).encode("utf-8"))
            response.headers["X-Next-Cursor"] = next_cursor.decode("ascii").rstrip("=")
        return response

    def decode_cursor(cursor: str | None) -> str:
        if not cursor:
            return ""
        try:
            padding = "=" * ((4 - len(cursor) % 4) % 4)
            return base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc

    def postgres_page(request: Request, result: Any, serializer: Callable[[Any], object]):
        response = success(request, [serializer(item) for item in result.items])
        if result.next_key:
            encoded = base64.urlsafe_b64encode(result.next_key.encode("utf-8"))
            response.headers["X-Next-Cursor"] = encoded.decode("ascii").rstrip("=")
        return response

    @app.post(f"{API_PREFIX}/organizations")
    async def create_organization(request: Request, payload: OrganizationCreate, principal=write_dependency):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN},
            action="organization.create",
        )
        body = stable_body(payload)
        result = run_write(
            request,
            principal,
            "organization.create",
            lambda: repo.create_organization(
                name=payload.name,
                credit_subject_ref=payload.credit_subject_ref,
                command=command(
                    request,
                    principal,
                    route_key="organization.create",
                    body=body,
                    success_reason="ORGANIZATION_CREATED",
                    organization_id=None,
                    station_id=None,
                    target_hint="organization:new",
                    idempotent=True,
                ),
            ),
            organization_id=None,
            station_id=None,
            target_hint="organization:new",
        )
        item = result.value
        return resource_response(request, _organization_json(item), status_code=201, version=item.version)

    @app.patch(f"{API_PREFIX}/organizations/{{organization_id}}")
    async def patch_organization(
        organization_id: str,
        request: Request,
        payload: OrganizationPatch,
        principal=write_dependency,
    ):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN},
            action="organization.update",
            organization_id=organization_id,
        )
        changes = payload.model_dump(exclude_unset=True, exclude={"version"})
        if not changes:
            raise api_error(422, "PATCH_EMPTY", "At least one mutable field is required.")
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "organization.update",
            lambda: repo.update_organization(
                organization_id,
                expected_version=version,
                changes=changes,
                command=command(
                    request,
                    principal,
                    route_key="organization.update",
                    body={"version": version, **changes},
                    success_reason="ORGANIZATION_UPDATED",
                    organization_id=organization_id,
                    station_id=None,
                    target_hint=organization_id,
                    idempotent=False,
                ),
            ),
            organization_id=organization_id,
            station_id=None,
            target_hint=organization_id,
        )
        item = result.value
        return resource_response(request, _organization_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/organizations/{{organization_id}}/transition")
    async def transition_organization(
        organization_id: str,
        request: Request,
        payload: OrganizationTransition,
        principal=write_dependency,
    ):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN},
            action="organization.transition",
            organization_id=organization_id,
        )
        version = expected_version(request, payload.version)
        body = {"version": version, "target_status": payload.target_status.value}
        result = run_write(
            request,
            principal,
            "organization.transition",
            lambda: repo.transition_organization(
                organization_id,
                expected_version=version,
                target_status=payload.target_status,
                command=command(
                    request,
                    principal,
                    route_key="organization.transition",
                    body=body,
                    success_reason="ORGANIZATION_TRANSITIONED",
                    organization_id=organization_id,
                    station_id=None,
                    target_hint=organization_id,
                    idempotent=True,
                ),
            ),
            organization_id=organization_id,
            station_id=None,
            target_hint=organization_id,
        )
        item = result.value
        return resource_response(request, _organization_json(item), status_code=200, version=item.version)

    def activate_created_station(request: Request, principal: Any, item: StationRecord) -> StationRecord:
        """接着启用刚建的基地；业务规则不让启用或数据库拒绝时，基地已经建好，原样返回。"""
        try:
            return run_write(
                request,
                principal,
                "station.transition",
                lambda: repo.transition_station(
                    item.station_id,
                    expected_version=item.version,
                    target_status=StationStatus.ACTIVE,
                    command=command(
                        request,
                        principal,
                        route_key="station.transition",
                        body={"version": item.version, "target_status": StationStatus.ACTIVE.value},
                        success_reason="STATION_TRANSITIONED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=item.station_code,
                        idempotent=True,
                    ),
                ),
                organization_id=item.organization_id,
                station_id=item.station_id,
                target_hint=item.station_code,
            ).value
        except api_error as error:
            if error.status_code >= 500 or error.reason_code in RETRYABLE_WRITE_REASONS:
                raise
            return item

    @app.post(f"{API_PREFIX}/stations")
    async def create_station(request: Request, payload: StationCreate, principal=write_dependency):
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN},
            action="station.create",
            organization_id=payload.organization_id,
        )
        require_org_scope(request, principal, payload.organization_id)
        body = stable_body(payload)
        # 新增可选字段不改变旧建档请求的幂等摘要；显式地址仍参与摘要。
        if payload.address_detail is None:
            body.pop("address_detail", None)
        if payload.remote_monitoring is None:
            body.pop("remote_monitoring", None)
        values = payload.model_dump()
        requested = values["remote_monitoring"]
        if requested is None and payload.longitude is not None and payload.latitude is not None:
            requested = {
                "enabled": True,
                "bbox_wgs84": remote_monitoring.default_bbox(payload.longitude, payload.latitude),
                "ownership_status": "UNCONFIRMED",
            }
        if requested is not None:
            values["remote_monitoring"] = monitoring_request(
                requested, principal, payload.longitude, payload.latitude
            )
        code = payload.station_code or generated_code(
            actor_id=principal.user.user_id,
            route="station.create",
            field="station_code",
            idempotency_key=idempotency_key(request),
            prefix="HH-ST",
        )
        values["station_code"] = code
        result = run_write(
            request,
            principal,
            "station.create",
            lambda: repo.create_station(
                **values,
                command=command(
                    request,
                    principal,
                    route_key="station.create",
                    body=body,
                    success_reason="STATION_CREATED",
                    organization_id=payload.organization_id,
                    station_id=None,
                    target_hint=code,
                    idempotent=True,
                ),
            ),
            organization_id=payload.organization_id,
            station_id=None,
            target_hint=code,
        )
        item = result.value
        if item.status == StationStatus.INACTIVE:
            item = activate_created_station(request, principal, item)
        return resource_response(request, _station_json(item), status_code=201, version=item.version)

    @app.patch(f"{API_PREFIX}/stations/{{station_code}}")
    async def patch_station(
        station_code: str,
        request: Request,
        payload: StationPatch,
        principal=write_dependency,
    ):
        station = repo.get_station(station_code)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="station.update",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        changes = payload.model_dump(exclude_unset=True, exclude={"version"})
        if "remote_monitoring" in changes:
            changes["remote_monitoring"] = monitoring_request(
                changes["remote_monitoring"],
                principal,
                changes.get("longitude", station.longitude),
                changes.get("latitude", station.latitude),
                station.remote_monitoring,
            )
        elif station.remote_monitoring and ("longitude" in changes or "latitude" in changes):
            monitoring_request(
                {k: station.remote_monitoring[k] for k in ("enabled", "bbox_wgs84", "ownership_status")},
                principal,
                changes.get("longitude", station.longitude),
                changes.get("latitude", station.latitude),
                station.remote_monitoring,
            )
        if not changes:
            raise api_error(422, "PATCH_EMPTY", "At least one mutable field is required.")
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "station.update",
            lambda: repo.update_station(
                station_code,
                expected_version=version,
                changes=changes,
                command=command(
                    request,
                    principal,
                    route_key="station.update",
                    body={"version": version, **changes},
                    success_reason="STATION_UPDATED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=station.station_code,
                    idempotent=False,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=station.station_code,
        )
        item = result.value
        return resource_response(request, _station_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/stations/{{station_code}}/transition")
    async def transition_station(
        station_code: str,
        request: Request,
        payload: StationTransition,
        principal=write_dependency,
    ):
        station = repo.get_station(station_code)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="station.transition",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        body = {"version": version, "target_status": payload.target_status.value}
        result = run_write(
            request,
            principal,
            "station.transition",
            lambda: repo.transition_station(
                station_code,
                expected_version=version,
                target_status=payload.target_status,
                command=command(
                    request,
                    principal,
                    route_key="station.transition",
                    body=body,
                    success_reason="STATION_TRANSITIONED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=station.station_code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=station.station_code,
        )
        item = result.value
        return resource_response(request, _station_json(item), status_code=200, version=item.version)

    @app.get(f"{API_PREFIX}/gateways")
    def list_gateways(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
        status: Annotated[GatewayStatus | None, Query()] = None,
    ):
        visible = []
        # 仅在本请求复用已授权目录，每行仍执行基地范围校验。
        gateways = repo.list_gateways()
        stations = {station.station_id: station for station in repo.list_stations()} if gateways else {}
        for gateway in gateways:
            station = stations.get(gateway.station_id)
            if (
                station is not None
                and can_access_station(principal.user, station)
                and (status is None or gateway.auth_status == status)
            ):
                visible.append(gateway)
        return page_response(
            request,
            visible,
            key=lambda item: item.gateway_code,
            cursor=cursor,
            limit=limit,
            serializer=_gateway_json,
        )

    @app.post(f"{API_PREFIX}/gateways")
    async def create_gateway(request: Request, payload: GatewayCreate, principal=write_dependency):
        if require_pond_context:
            raise api_error(409, "POND_ONBOARDING_REQUIRED", "请先选塘，再使用新增盒子接入流程。")
        station = repo.get_station(payload.station_id)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="gateway.create",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        body = stable_body(payload)
        values = payload.model_dump()
        code = payload.gateway_code or generated_code(
            actor_id=principal.user.user_id,
            route="gateway.create",
            field="gateway_code",
            idempotency_key=idempotency_key(request),
            prefix="HH-GW",
        )
        values["gateway_code"] = code
        # Reserved identity only. Creation still yields PENDING, without any
        # credentials or claim that this identity has been installed on hardware.
        values["node_id"] = payload.node_id or generated_code(
            actor_id=principal.user.user_id,
            route="gateway.create",
            field="node_id",
            idempotency_key=idempotency_key(request),
            prefix="pending-node",
        )
        result = run_write(
            request,
            principal,
            "gateway.create",
            lambda: repo.create_gateway(
                **values,
                command=command(
                    request,
                    principal,
                    route_key="gateway.create",
                    body=body,
                    success_reason="GATEWAY_CREATED_PENDING",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=code,
        )
        item = result.value
        return resource_response(request, _gateway_json(item), status_code=201, version=item.version)

    def gateway_and_station(identifier: str):
        gateway = repo.get_gateway(identifier)
        if gateway is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        station = repo.get_station(gateway.station_id)
        if station is None:
            raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
        return gateway, station

    @app.get(f"{API_PREFIX}/gateways/{{gateway_code}}")
    def gateway_detail(gateway_code: str, request: Request, principal=authenticated_dependency):
        gateway, station = gateway_and_station(gateway_code)
        require_station_scope(request, principal, station)
        return resource_response(request, _gateway_json(gateway), status_code=200, version=gateway.version)

    @app.patch(f"{API_PREFIX}/gateways/{{gateway_code}}")
    async def patch_gateway(
        gateway_code: str,
        request: Request,
        payload: GatewayPatch,
        principal=write_dependency,
    ):
        changes = payload.model_dump(exclude_unset=True, exclude={"version"})
        if not changes:
            raise api_error(422, "PATCH_EMPTY", "请填写要修改的设备资料。")
        if require_pond_context:
            pond = getattr(request.state, "pond_request_context", None)
            if pond is None:
                raise api_error(422, "POND_REQUIRED", "请先选择塘口。")
            if changes.keys() != {"serial_no"}:
                raise api_error(422, "POND_GATEWAY_SERIAL_ONLY", "塘口设备档案仅支持更正序列号。")
            version = expected_version(request, payload.version)
            try:
                scope = repo.gateway_serial_context(gateway_code, pond.unit_id)
            except MetadataRepositoryError as error:
                fail(error)
            organization_id, station_id = scope["organization_id"], scope["station_id"]
            result = run_write(
                request, principal, "gateway.update",
                lambda: repo.update_gateway(
                    scope["gateway_id"], expected_version=version, changes=changes, at=clock(),
                    unit_id=pond.unit_id,
                    command=command(
                        request, principal, route_key="gateway.update",
                        body={"version": version, **changes}, success_reason="GATEWAY_UPDATED",
                        organization_id=organization_id, station_id=station_id,
                        target_hint=gateway_code, idempotent=False,
                    ),
                ),
                organization_id=organization_id, station_id=station_id, target_hint=gateway_code,
            )
            item = result.value
            return resource_response(request, _gateway_json(item), status_code=200, version=item.version)
        gateway, station = gateway_and_station(gateway_code)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="gateway.update",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "gateway.update",
            lambda: repo.update_gateway(
                gateway_code,
                expected_version=version,
                changes=changes,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="gateway.update",
                    body={"version": version, **changes},
                    success_reason="GATEWAY_UPDATED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=gateway.gateway_code,
                    idempotent=False,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=gateway.gateway_code,
        )
        item = result.value
        return resource_response(request, _gateway_json(item), status_code=200, version=item.version)

    @app.patch(f"{API_PREFIX}/gateways/{{gateway_id}}/name")
    async def rename_gateway(
        gateway_id: str,
        request: Request,
        payload: GatewayRename,
        principal=write_dependency,
    ):
        pond = getattr(request.state, "pond_request_context", None)
        organization_id = station_id = None
        if not require_pond_context:
            _, station = gateway_and_station(gateway_id)
            organization_id, station_id = station.organization_id, station.station_id
            require_roles(
                request,
                principal,
                {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
                action="gateway.update",
                organization_id=organization_id,
                station_id=station_id,
            )
            require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        # 按塘时公司、基地由数据库函数查出来核对并写进审计：没装的盒子在后台目录里查不到
        result = run_write(
            request,
            principal,
            "gateway.update",
            lambda: repo.rename_gateway(
                gateway_id,
                expected_version=version,
                display_name=payload.display_name,
                unit_id=pond.unit_id if pond else None,
                command=command(
                    request,
                    principal,
                    route_key="gateway.rename",
                    body={"version": version, "display_name": payload.display_name},
                    success_reason="GATEWAY_RENAMED",
                    organization_id=organization_id,
                    station_id=station_id,
                    target_hint=gateway_id,
                    idempotent=False,
                ),
            ),
            organization_id=organization_id,
            station_id=station_id,
            target_hint=gateway_id,
        )
        item = result.value
        return resource_response(request, _gateway_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/gateways/{{gateway_code}}/quarantine")
    async def quarantine_gateway(
        gateway_code: str,
        request: Request,
        payload: GatewayQuarantine,
        principal=write_dependency,
    ):
        gateway, station = gateway_and_station(gateway_code)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="gateway.quarantine",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        body = {"version": version, "reason": payload.reason}
        result = run_write(
            request,
            principal,
            "gateway.quarantine",
            lambda: repo.quarantine_gateway(
                gateway_code,
                expected_version=version,
                command=command(
                    request,
                    principal,
                    route_key="gateway.quarantine",
                    body=body,
                    success_reason="GATEWAY_QUARANTINED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=gateway.gateway_code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=gateway.gateway_code,
        )
        item = result.value
        return resource_response(request, _gateway_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/gateways/{{gateway_code}}/credential-versions")
    async def create_credential(
        gateway_code: str,
        request: Request,
        payload: CredentialCreate,
        principal=write_dependency,
    ):
        gateway, station = gateway_and_station(gateway_code)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN},
            action="gateway.credential.register_hash",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        valid_from = aware(payload.valid_from, "valid_from")
        valid_until = aware(payload.valid_until, "valid_until") if payload.valid_until else None
        body = stable_body(payload)
        result = run_write(
            request,
            principal,
            "gateway.credential.register_hash",
            lambda: repo.create_gateway_credential(
                gateway_code,
                credential_hash=payload.credential_hash,
                hash_key_version=payload.hash_key_version,
                valid_from=valid_from,
                valid_until=valid_until,
                command=command(
                    request,
                    principal,
                    route_key="gateway.credential.register_hash",
                    body=body,
                    success_reason="GATEWAY_CREDENTIAL_HASH_REGISTERED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=gateway.gateway_code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=gateway.gateway_code,
        )
        return resource_response(request, _credential_json(result.value), status_code=201)

    @app.get(f"{API_PREFIX}/gateways/{{gateway_code}}/credential-versions")
    def list_credentials(gateway_code: str, request: Request, principal=authenticated_dependency):
        gateway, station = gateway_and_station(gateway_code)
        require_station_scope(request, principal, station)
        return success(
            request,
            [_credential_json(item) for item in repo.list_gateway_credentials(gateway.gateway_id)],
        )

    @app.get(f"{API_PREFIX}/sensors")
    def list_sensors(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
        status: Annotated[SensorStatus | None, Query()] = None,
    ):
        visible = []
        sensors = repo.list_sensors()
        gateways = {gateway.gateway_id: gateway for gateway in repo.list_gateways()} if sensors else {}
        needs_stations = any(sensor.gateway_id in gateways for sensor in sensors)
        stations = {station.station_id: station for station in repo.list_stations()} if needs_stations else {}
        for sensor in sensors:
            gateway = gateways.get(sensor.gateway_id)
            station = stations.get(gateway.station_id) if gateway is not None else None
            if (
                station is not None
                and can_access_station(principal.user, station)
                and (status is None or sensor.status == status)
            ):
                visible.append(sensor)
        return page_response(
            request,
            visible,
            key=lambda item: item.sensor_code,
            cursor=cursor,
            limit=limit,
            serializer=_sensor_json,
        )

    @app.post(f"{API_PREFIX}/sensors")
    async def create_sensor(request: Request, payload: SensorCreate, principal=write_dependency):
        if require_pond_context:
            raise api_error(409, "POND_ONBOARDING_REQUIRED", "请先选塘，再使用传感器采集配置流程。")
        gateway, station = gateway_and_station(payload.gateway_id)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="sensor.create",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        body = stable_body(payload)
        values = payload.model_dump()
        code = payload.sensor_code or generated_code(
            actor_id=principal.user.user_id,
            route="sensor.create",
            field="sensor_code",
            idempotency_key=idempotency_key(request),
            prefix="HH-SN",
        )
        values["sensor_code"] = code
        result = run_write(
            request,
            principal,
            "sensor.create",
            lambda: repo.create_sensor(
                **values,
                command=command(
                    request,
                    principal,
                    route_key="sensor.create",
                    body=body,
                    success_reason="SENSOR_CREATED_INACTIVE",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=code,
        )
        item = result.value
        return resource_response(request, _sensor_json(item), status_code=201, version=item.version)

    def sensor_gateway_station(identifier: str):
        sensor = repo.get_sensor(identifier)
        if sensor is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        gateway = repo.get_gateway(sensor.gateway_id)
        station = repo.get_station(gateway.station_id) if gateway else None
        if gateway is None or station is None:
            raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
        return sensor, gateway, station

    @app.get(f"{API_PREFIX}/sensors/{{sensor_code}}")
    def sensor_detail(sensor_code: str, request: Request, principal=authenticated_dependency):
        sensor, _gateway, station = sensor_gateway_station(sensor_code)
        require_station_scope(request, principal, station)
        return resource_response(request, _sensor_json(sensor), status_code=200, version=sensor.version)

    @app.patch(f"{API_PREFIX}/sensors/{{sensor_code}}")
    async def patch_sensor(
        sensor_code: str,
        request: Request,
        payload: SensorPatch,
        principal=write_dependency,
    ):
        if require_pond_context:
            raise api_error(409, "POND_SENSOR_CONFIGURATION_REQUIRED", "请在当前塘的采集配置中编辑探头。")
        sensor, _gateway, station = sensor_gateway_station(sensor_code)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="sensor.update",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        changes = payload.model_dump(exclude_unset=True, exclude={"version"})
        if not changes:
            raise api_error(422, "PATCH_EMPTY", "At least one mutable field is required.")
        if payload.gateway_id is not None:
            _target_gateway, target_station = gateway_and_station(payload.gateway_id)
            require_station_scope(request, principal, target_station)
            if target_station.organization_id != station.organization_id:
                raise api_error(
                    409,
                    "SENSOR_CROSS_ORGANIZATION_MOVE_FORBIDDEN",
                    "A sensor cannot be moved across organizations.",
                )
        version = expected_version(request, payload.version)
        result = run_write(
            request,
            principal,
            "sensor.update",
            lambda: repo.update_sensor(
                sensor_code,
                expected_version=version,
                changes=changes,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="sensor.update",
                    body={"version": version, **changes},
                    success_reason="SENSOR_UPDATED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=sensor.sensor_code,
                    idempotent=False,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=sensor.sensor_code,
        )
        item = result.value
        return resource_response(request, _sensor_json(item), status_code=200, version=item.version)

    @app.post(f"{API_PREFIX}/sensors/{{sensor_code}}/calibrations")
    async def create_calibration(
        sensor_code: str,
        request: Request,
        payload: CalibrationCreate,
        principal=write_dependency,
    ):
        sensor, _gateway, station = sensor_gateway_station(sensor_code)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN},
            action="sensor.calibrate",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        calibrated_at = aware(payload.calibrated_at, "calibrated_at")
        valid_from = aware(payload.valid_from, "valid_from")
        due_at = aware(payload.due_at, "due_at") if payload.due_at else None
        body = payload.model_dump(mode="json", exclude={"channel_instance_id", "evidence_file"})
        pond = current_pond_request.get()
        evidence = None
        if payload.channel_instance_id or payload.evidence_file:
            if not (pond and payload.channel_instance_id and payload.evidence_file
                    and hasattr(repo, "create_bound_calibration_request")):
                raise api_error(422, "CALIBRATION_REQUEST_INVALID", "请选择实装通道并上传标定原件。")
            if (payload.calibration_purpose != "SENSOR_MEASUREMENT" or due_at is None
                    or calibrated_at > clock() or not calibrated_at <= valid_from < due_at
                    or due_at <= clock() or payload.source_type == "LEGACY_IMPORT"):
                raise api_error(422, "CALIBRATION_REQUEST_INVALID", "请核对实际标定时间、有效期和资料来源。")
            try:
                evidence = validate_upload(DocumentUploadRequest(
                    organization_id=station.organization_id,
                    template_id="calibration",
                    **payload.evidence_file.model_dump(),
                ))
            except ValueError as error:
                raise api_error(422, "CALIBRATION_EVIDENCE_INVALID", "请上传清晰的 PNG 或 JPG 标定原件。") from error
            if evidence.state != "READY":
                raise api_error(422, "CALIBRATION_EVIDENCE_INVALID", "请上传 PNG 或 JPG 标定原件。")
            body.update(evidence_hash=evidence.sha256, quality_status="VERIFIED")
        elif not payload.evidence_hash:
            raise api_error(422, "CALIBRATION_EVIDENCE_INVALID", "缺少标定证据。")
        if getattr(repo, "capabilities", {}).get("phase2.calibration_maker_checker", False):
            expires_at = clock() + timedelta(hours=1)
            command_body = {"sensor_code": sensor.sensor_code, **body}
            if evidence is not None:
                command_body.update(
                    unit_id=pond.unit_id,
                    channel_instance_id=str(payload.channel_instance_id),
                    filename=evidence.request.filename,
                    media_type=evidence.media_type,
                )
            write_command = command(
                request,
                principal,
                route_key="sensor.calibrate.request",
                body=command_body,
                success_reason="SENSOR_CALIBRATION_CHANGE_REQUEST_CREATED",
                organization_id=station.organization_id,
                station_id=station.station_id,
                target_hint=sensor.sensor_code,
                idempotent=True,
            )
            def create_request():
                if evidence is not None:
                    return repo.create_bound_calibration_request(
                        sensor.sensor_id, pond.unit_id, payload.channel_instance_id,
                        sensor.version, body, expires_at, write_command, evidence,
                    )
                return repo.create_change_request(
                    action="sensor.calibrate",
                    object_type="sensor",
                    object_id=sensor.sensor_code,
                    base_version=sensor.version,
                    payload=body,
                    expires_at=expires_at,
                    command=write_command,
                )

            result = run_write(
                request, principal, "sensor.calibrate.request", create_request,
                organization_id=station.organization_id,
                station_id=station.station_id,
                target_hint=sensor.sensor_code,
            )
            item = result.value
            return resource_response(
                request, _change_request_json(item), status_code=201, version=item.version
            )
        result = run_write(
            request,
            principal,
            "sensor.calibrate",
            lambda: repo.create_sensor_calibration(
                sensor_code,
                version_label=payload.version_label,
                parameters=payload.parameters,
                calibrated_by=payload.calibrated_by,
                calibrated_at=calibrated_at,
                valid_from=valid_from,
                due_at=due_at,
                source_type=payload.source_type,
                calibration_purpose=payload.calibration_purpose,
                quality_status=payload.quality_status,
                evidence_hash=payload.evidence_hash,
                command=command(
                    request,
                    principal,
                    route_key="sensor.calibrate",
                    body=body,
                    success_reason="SENSOR_CALIBRATION_VERSION_CREATED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=sensor.sensor_code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=sensor.sensor_code,
        )
        return resource_response(request, _calibration_json(result.value), status_code=201)

    @app.get(f"{API_PREFIX}/sensors/{{sensor_code}}/calibration-targets")
    def calibration_targets(sensor_code: str, request: Request, principal=authenticated_dependency):
        sensor, _gateway, station = sensor_gateway_station(sensor_code)
        require_roles(
            request, principal, {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN},
            action="sensor.calibrate", organization_id=station.organization_id, station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        pond = current_pond_request.get()
        if not pond or not hasattr(repo, "calibration_targets"):
            return success(request, [])
        try:
            return success(request, repo.calibration_targets(
                sensor.sensor_id, pond.unit_id, station.organization_id, station.station_id,
            ))
        except MetadataRepositoryError as error:
            fail(error)

    @app.get(f"{API_PREFIX}/sensors/{{sensor_code}}/calibrations")
    def list_calibrations(
        sensor_code: str,
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        sensor, _gateway, station = sensor_gateway_station(sensor_code)
        require_station_scope(request, principal, station)
        if getattr(repo, "supports_calibration_keyset_pagination", False):
            after = decode_cursor(cursor)
            result = repo.page_sensor_calibrations(sensor_id=sensor.sensor_id, after=after, limit=limit)
            return postgres_page(request, result, _calibration_json)
        return page_response(
            request,
            repo.list_sensor_calibrations(sensor.sensor_id),
            key=lambda item: f"{item.version_no:010d}:{item.calibration_id}",
            cursor=cursor,
            limit=limit,
            serializer=_calibration_json,
        )

    @app.post(f"{API_PREFIX}/sensors/{{sensor_code}}/transition")
    async def transition_sensor(
        sensor_code: str,
        request: Request,
        payload: SensorTransition,
        principal=write_dependency,
    ):
        sensor, _gateway, station = sensor_gateway_station(sensor_code)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR},
            action="sensor.transition",
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        version = expected_version(request, payload.version)
        body = {"version": version, "target_status": payload.target_status.value}
        result = run_write(
            request,
            principal,
            "sensor.transition",
            lambda: repo.transition_sensor(
                sensor_code,
                expected_version=version,
                target_status=payload.target_status,
                at=clock(),
                command=command(
                    request,
                    principal,
                    route_key="sensor.transition",
                    body=body,
                    success_reason="SENSOR_TRANSITIONED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=sensor.sensor_code,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=sensor.sensor_code,
        )
        item = result.value
        return resource_response(request, _sensor_json(item), status_code=200, version=item.version)

    @app.get(f"{API_PREFIX}/metrics")
    def list_metrics(
        request: Request,
        _principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        return page_response(
            request,
            repo.list_metrics(),
            key=lambda item: f"{item.code:05d}",
            cursor=cursor,
            limit=limit,
            serializer=lambda item: {
                "code": item.code,
                "name": item.name,
                "unit": item.unit,
                "value_type": item.value_type,
                "registry_status": item.registry_status,
            },
        )

    @app.get(f"{API_PREFIX}/change-requests")
    def list_change_requests_route(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
        status: Annotated[ChangeRequestStatus | None, Query()] = None,
        organization_id: str | None = Query(default=None, max_length=128),
        station_id: str | None = Query(default=None, max_length=128),
    ):
        if organization_id is not None:
            require_org_scope(request, principal, organization_id)
        if station_id is not None:
            station = repo.get_station(station_id)
            if station is None:
                raise api_error(404, "RESOURCE_NOT_FOUND", "The station was not found.")
            require_station_scope(request, principal, station)
            if organization_id is not None and station.organization_id != organization_id:
                raise api_error(422, "SCOPE_FILTER_INVALID", "The scope filters do not match.")
        after_request_id: str | None = None
        if cursor:
            try:
                padding = "=" * ((4 - len(cursor) % 4) % 4)
                after_request_id = base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
            except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
                raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc
        try:
            page, next_request_id = repo.page_change_requests(
                actor_id=principal.user.user_id,
                after_request_id=after_request_id,
                limit=limit,
                status=status,
                organization_id=organization_id,
                station_id=station_id,
            )
        except MetadataRepositoryError as error:
            fail(error)
        response = success(request, [_change_request_json(item) for item in page])
        if next_request_id:
            response.headers["X-Next-Cursor"] = (
                base64.urlsafe_b64encode(next_request_id.encode("utf-8")).decode("ascii").rstrip("=")
            )
        return response

    @app.post(f"{API_PREFIX}/change-requests")
    async def create_change_request_route(
        request: Request,
        payload: ChangeRequestCreate,
        principal=write_dependency,
    ):
        if payload.object_type == "gateway":
            target, station = gateway_and_station(payload.object_id)
            target_id = target.gateway_code
        elif payload.object_type == "inspection":
            target = repo.get_inspection(payload.object_id)
            if target is None:
                raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            batch = repo.get_batch(target.batch_id)
            station = repo.get_station(batch.station_id) if batch is not None else None
            if station is None:
                raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
            target_id = target.inspection_id
        elif payload.object_type == "batch":
            target = repo.get_batch(payload.object_id)
            if target is None:
                raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            station = repo.get_station(target.station_id)
            if station is None:
                raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
            target_id = target.batch_code
        else:
            target, _gateway, station = sensor_gateway_station(payload.object_id)
            target_id = target.sensor_code
        change_request_roles = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}
        if payload.action == "inspection.finalize":
            change_request_roles.add(SystemRole.INSPECTOR)
        elif payload.action == "batch.cancel":
            change_request_roles.add(SystemRole.STATION_OPERATOR)
        require_roles(
            request,
            principal,
            change_request_roles,
            action=payload.action,
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        require_station_scope(request, principal, station)
        expires_at = (
            aware(payload.expires_at, "expires_at") if payload.expires_at else clock() + timedelta(hours=1)
        )
        body = stable_body(payload)
        result = run_write(
            request,
            principal,
            "change_request.create",
            lambda: repo.create_change_request(
                action=payload.action,
                object_type=payload.object_type,
                object_id=target_id,
                base_version=payload.base_version,
                payload=payload.payload,
                expires_at=expires_at,
                command=command(
                    request,
                    principal,
                    route_key="change_request.create",
                    body=body,
                    success_reason="CHANGE_REQUEST_CREATED",
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    target_hint=target_id,
                    idempotent=True,
                ),
            ),
            organization_id=station.organization_id,
            station_id=station.station_id,
            target_hint=target_id,
        )
        item = result.value
        return resource_response(request, _change_request_json(item), status_code=201, version=item.version)

    def request_with_scope(request_id: str, request: Request):
        item = repo.get_change_request(request_id)
        if request.url.path.rsplit("/", 1)[-1] in {"calibration-submit", "calibration-reviews", "calibration-apply"} and (
            item is None or item.action != "sensor.calibrate"
        ):
            raise api_error(404, "RESOURCE_NOT_FOUND", "找不到标定申请。")
        if item is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        if item.action == "sensor.calibrate" and item.payload.get("parameters", {}).get("calibration_archive") is True:
            try:
                repo.calibration_evidence(request_id, include_content=False)
            except MetadataRepositoryError as error:
                fail(error)
        if (item.object_type, item.action) in {("admin_user", "iam.role.assign"), ("admin_user_access", "iam.access.maintain")}:
            return item, None
        station = repo.get_station(item.station_id)
        if station is None:
            raise api_error(500, "INTERNAL_ERROR", "The request could not be completed.")
        return item, station

    def require_iam_request_scope(item: ChangeRequestRecord, principal: Any) -> None:
        try:
            target = repo.get_managed_user(item.object_id, actor_id=principal.user.user_id)
        except MetadataRepositoryError as error:
            fail(error)
        if target is None:
            raise api_error(403, "SCOPE_FORBIDDEN", "The request is outside the assigned scope.")

    @app.get(f"{API_PREFIX}/change-requests/{{request_id}}")
    def change_request_detail(request_id: str, request: Request, principal=authenticated_dependency):
        item, station = request_with_scope(request_id, request)
        if station is not None:
            require_station_scope(request, principal, station)
        else:
            require_iam_request_scope(item, principal)
        return resource_response(request, _change_request_json(item), status_code=200, version=item.version)

    @app.get(f"{API_PREFIX}/change-requests/{{request_id}}/calibration-evidence")
    def calibration_evidence(request_id: uuid.UUID, _principal=authenticated_dependency):
        if not hasattr(repo, "calibration_evidence"):
            raise api_error(404, "RESOURCE_NOT_FOUND", "找不到标定原件。")
        try:
            original = repo.calibration_evidence(request_id)
        except MetadataRepositoryError as error:
            fail(error)
        extension = "png" if original["media_type"] == "image/png" else "jpg"
        return Response(
            base64.b64decode(original["content_base64"]),
            media_type=original["media_type"],
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Content-Disposition": f'attachment; filename="calibration.{extension}"'},
        )

    @app.post(f"{API_PREFIX}/change-requests/{{request_id}}/submit")
    @app.post(f"{API_PREFIX}/change-requests/{{request_id}}/calibration-submit")
    async def submit_change_request_route(request_id: str, request: Request, principal=write_dependency):
        item, station = request_with_scope(request_id, request)
        if station is not None:
            require_station_scope(request, principal, station)
        else:
            require_iam_request_scope(item, principal)
        result = run_write(
            request,
            principal,
            "change_request.submit",
            lambda: (
                repo.submit_user_role_change_request(
                    request_id,
                    actor_id=principal.user.user_id,
                    at=clock(),
                    command=command(
                        request,
                        principal,
                        route_key="change_request.submit",
                        body={"request_id": request_id},
                        success_reason="CHANGE_REQUEST_SUBMITTED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=request_id,
                        idempotent=True,
                    ),
                )
                if item.action in {"iam.role.assign", "iam.access.maintain"}
                else repo.submit_change_request(
                    request_id,
                    actor_id=principal.user.user_id,
                    at=clock(),
                    command=command(
                        request,
                        principal,
                        route_key="change_request.submit",
                        body={"request_id": request_id},
                        success_reason="CHANGE_REQUEST_SUBMITTED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=request_id,
                        idempotent=True,
                    ),
                )
            ),
            organization_id=item.organization_id,
            station_id=item.station_id,
            target_hint=request_id,
        )
        updated = result.value
        return resource_response(
            request, _change_request_json(updated), status_code=200, version=updated.version
        )

    @app.post(f"{API_PREFIX}/change-requests/{{request_id}}/reviews")
    @app.post(f"{API_PREFIX}/change-requests/{{request_id}}/calibration-reviews")
    async def review_change_request_route(
        request_id: str,
        request: Request,
        payload: ChangeReview,
        principal=write_dependency,
    ):
        item, station = request_with_scope(request_id, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
            action="change_request.review",
            organization_id=item.organization_id,
            station_id=item.station_id,
        )
        if station is not None:
            require_station_scope(request, principal, station)
        else:
            require_iam_request_scope(item, principal)
        body = stable_body(payload)
        result = run_write(
            request,
            principal,
            "change_request.review",
            lambda: (
                repo.review_user_role_change_request(
                    request_id,
                    reviewer_id=principal.user.user_id,
                    decision=payload.decision,
                    supplied_payload_hash=payload.payload_hash,
                    at=clock(),
                    command=command(
                        request,
                        principal,
                        route_key="change_request.review",
                        body={"request_id": request_id, **body},
                        success_reason="CHANGE_REQUEST_REVIEW_RECORDED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=request_id,
                        idempotent=True,
                    ),
                )
                if item.action in {"iam.role.assign", "iam.access.maintain"}
                else repo.review_change_request(
                    request_id,
                    reviewer_id=principal.user.user_id,
                    decision=payload.decision,
                    supplied_payload_hash=payload.payload_hash,
                    at=clock(),
                    command=command(
                        request,
                        principal,
                        route_key="change_request.review",
                        body={"request_id": request_id, **body},
                        success_reason="CHANGE_REQUEST_REVIEW_RECORDED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=request_id,
                        idempotent=True,
                    ),
                )
            ),
            organization_id=item.organization_id,
            station_id=item.station_id,
            target_hint=request_id,
        )
        updated = result.value
        return resource_response(
            request, _change_request_json(updated), status_code=200, version=updated.version
        )

    def apply_request(
        *,
        request_id: str,
        request: Request,
        principal: Any,
        payload_hash: str,
        expected_action: str | None,
        expected_object_id: str | None,
    ):
        item, station = request_with_scope(request_id, request)
        require_roles(
            request,
            principal,
            {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER},
            action="change_request.apply",
            organization_id=item.organization_id,
            station_id=item.station_id,
        )
        if station is not None:
            require_station_scope(request, principal, station)
        else:
            require_iam_request_scope(item, principal)
        body = {
            "request_id": request_id,
            "payload_hash": payload_hash,
            "expected_action": expected_action,
            "expected_object_id": expected_object_id,
        }
        result = run_write(
            request,
            principal,
            "change_request.apply",
            lambda: (
                repo.apply_user_role_change_request(
                    request_id,
                    actor_id=principal.user.user_id,
                    supplied_payload_hash=payload_hash,
                    at=clock(),
                    command=command(
                        request,
                        principal,
                        route_key="change_request.apply",
                        body=body,
                        success_reason="CHANGE_REQUEST_APPLIED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=request_id,
                        idempotent=True,
                    ),
                )
                if item.action in {"iam.role.assign", "iam.access.maintain"}
                else repo.apply_change_request(
                    request_id,
                    actor_id=principal.user.user_id,
                    supplied_payload_hash=payload_hash,
                    at=clock(),
                    expected_action=expected_action,
                    expected_object_id=expected_object_id,
                    command=command(
                        request,
                        principal,
                        route_key="change_request.apply",
                        body=body,
                        success_reason="CHANGE_REQUEST_APPLIED",
                        organization_id=item.organization_id,
                        station_id=item.station_id,
                        target_hint=request_id,
                        idempotent=True,
                    ),
                )
            ),
            organization_id=item.organization_id,
            station_id=item.station_id,
            target_hint=request_id,
        )
        updated_request, target = result.value
        if item.action in {"iam.role.assign", "iam.access.maintain"}:
            from .api import _managed_user_json

            return resource_response(
                request,
                {
                    "change_request": _change_request_json(updated_request),
                    "user": _managed_user_json(target),
                },
                status_code=200,
                version=target.version,
            )
        if item.action == "sensor.calibrate":
            return resource_response(
                request,
                {
                    "change_request": _change_request_json(updated_request),
                    "calibration": _calibration_json(target),
                },
                status_code=200,
            )
        gateway = target
        return resource_response(
            request,
            {
                "change_request": _change_request_json(updated_request),
                "gateway": _gateway_json(gateway),
            },
            status_code=200,
            version=gateway.version,
        )

    @app.post(f"{API_PREFIX}/change-requests/{{request_id}}/apply")
    @app.post(f"{API_PREFIX}/change-requests/{{request_id}}/calibration-apply")
    async def apply_change_request_route(
        request_id: str,
        request: Request,
        payload: ChangeApply,
        principal=write_dependency,
    ):
        return apply_request(
            request_id=request_id,
            request=request,
            principal=principal,
            payload_hash=payload.payload_hash,
            expected_action=None,
            expected_object_id=None,
        )

    @app.post(f"{API_PREFIX}/gateways/{{gateway_code}}/activate")
    async def activate_gateway(
        gateway_code: str,
        request: Request,
        payload: GatewayApprovalApply,
        principal=write_dependency,
    ):
        return apply_request(
            request_id=payload.change_request_id,
            request=request,
            principal=principal,
            payload_hash=payload.payload_hash,
            expected_action="gateway.activate",
            expected_object_id=gateway_code,
        )

    @app.post(f"{API_PREFIX}/gateways/{{gateway_code}}/revoke")
    async def revoke_gateway(
        gateway_code: str,
        request: Request,
        payload: GatewayApprovalApply,
        principal=write_dependency,
    ):
        return apply_request(
            request_id=payload.change_request_id,
            request=request,
            principal=principal,
            payload_hash=payload.payload_hash,
            expected_action="gateway.revoke",
            expected_object_id=gateway_code,
        )


__all__ = ["install_phase2_routes"]
