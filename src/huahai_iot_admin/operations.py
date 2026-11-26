"""Read-only Phase 6 operations surfaces.

This module deliberately exposes no retry, outbox, TDengine mutation, cleanup,
backup, or restore operation.  It joins the existing PostgreSQL inbox evidence
to authenticated administration sessions and reports unavailable dependency
signals as ``UNVERIFIED`` instead of inventing a healthy state.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request

from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .permission_context import has_function_grant

API_PREFIX = "/api/iot/admin/v1"
_GLOBAL_OPERATIONS_ROLES = {
    SystemRole.PLATFORM_SUPER_ADMIN,
    SystemRole.AUDITOR,
}


def _decode_cursor(
    cursor: str | None,
    *,
    identity_field: str,
    api_error: type[Exception],
) -> tuple[datetime | None, str | None]:
    if not cursor:
        return None, None
    try:
        decoded = base64.urlsafe_b64decode(
            cursor + "=" * ((4 - len(cursor) % 4) % 4)
        ).decode("utf-8")
        payload = json.loads(decoded)
        if not isinstance(payload, dict) or set(payload) != {"at", identity_field}:
            raise ValueError("unexpected cursor fields")
        timestamp = datetime.fromisoformat(str(payload["at"]).replace("Z", "+00:00"))
        identity = str(payload[identity_field])
        if timestamp.tzinfo is None or timestamp.utcoffset() is None or not identity:
            raise ValueError("invalid cursor values")
        return timestamp.astimezone(UTC), identity
    except (ValueError, TypeError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise api_error(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc


def _encode_cursor(timestamp: str, identity_field: str, identity: str) -> str:
    payload = json.dumps(
        {"at": timestamp, identity_field: identity},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def install_operations_routes(
    app: FastAPI,
    *,
    repo: Any,
    clock: Callable[[], datetime],
    authenticated_dependency: Any,
    success: Callable[..., Any],
    api_error: type[Exception],
    record_event: Callable[..., None],
    can_access_organization: Callable[[Any, str], bool],
    can_access_station: Callable[[Any, Any], bool],
    disk_root: Path | None = None,
) -> None:
    """Install only the reviewed read-only operations routes.

    disk_root 是农事照片的私有存储目录（农事服务的 private_storage_root），
    系统健康页的“磁盘”一项检查它所在磁盘的用量；没启用农事时为 None，磁盘一项保持“尚未配置”。
    """

    def run_read(operation: Callable[[], Any]) -> Any:
        try:
            return operation()
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, exc.message) from exc

    def page_response(request: Request, result: Any, *, identity_field: str):
        response = success(request, list(result.items))
        if result.next_key is not None:
            timestamp, identity = result.next_key
            response.headers["X-Next-Cursor"] = _encode_cursor(
                timestamp, identity_field, identity
            )
        return response

    @app.get(f"{API_PREFIX}/ingest/messages")
    def ingest_messages(
        request: Request,
        principal=authenticated_dependency,
        organization_id: Annotated[str | None, Query(max_length=128)] = None,
        station_id: Annotated[str | None, Query(max_length=128)] = None,
        status: Annotated[
            Literal["RECEIVED", "PROCESSING", "PROCESSED", "RETRY", "REJECTED", "DEAD"]
            | None,
            Query(),
        ] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=512),
    ):
        if not hasattr(repo, "page_ingest_messages"):
            raise api_error(
                503,
                "ADMIN_CAPABILITY_DISABLED",
                "The ingest message administration adapter is not configured.",
            )
        scoped_organization = organization_id
        if station_id is not None:
            station = repo.get_station(station_id)
            if station is None:
                raise api_error(404, "RESOURCE_NOT_FOUND", "The station was not found.")
            if not can_access_station(principal.user, station):
                record_event(
                    request,
                    action="ingest.read",
                    result="DENIED",
                    reason_code="SCOPE_FORBIDDEN",
                    actor_hint=principal.user.user_id,
                    target_hint=station_id,
                    organization_id=station.organization_id,
                    station_id=station_id,
                )
                raise api_error(403, "SCOPE_FORBIDDEN", "The resource is outside the assigned scope.")
            if scoped_organization is not None and scoped_organization != station.organization_id:
                raise api_error(
                    422,
                    "INGEST_SCOPE_INVALID",
                    "The station is outside the organization filter.",
                )
            scoped_organization = station.organization_id
        elif organization_id is not None and not can_access_organization(
            principal.user, organization_id
        ):
            record_event(
                request,
                action="ingest.read",
                result="DENIED",
                reason_code="SCOPE_FORBIDDEN",
                actor_hint=principal.user.user_id,
                target_hint=organization_id,
                organization_id=organization_id,
            )
            raise api_error(403, "SCOPE_FORBIDDEN", "The resource is outside the assigned scope.")

        after_at, after_id = _decode_cursor(
            cursor, identity_field="message_id", api_error=api_error
        )
        result = run_read(
            lambda: repo.page_ingest_messages(
                organization_id=scoped_organization,
                station_id=station_id,
                status=status,
                after_received_at=after_at,
                after_message_id=after_id,
                limit=limit,
            ),
        )
        return page_response(request, result, identity_field="message_id")

    @app.get(f"{API_PREFIX}/ingest/rejections")
    async def ingest_rejections(
        request: Request,
        principal=authenticated_dependency,
        reason_code: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=512),
    ):
        if not hasattr(repo, "page_ingest_rejections"):
            raise api_error(
                503,
                "ADMIN_CAPABILITY_DISABLED",
                "The ingest rejection administration adapter is not configured.",
            )
        if not principal.user.roles.intersection(_GLOBAL_OPERATIONS_ROLES):
            record_event(
                request,
                action="ingest.rejection.read",
                result="DENIED",
                reason_code="ROLE_FORBIDDEN",
                actor_hint=principal.user.user_id,
                target_hint="ingest-rejections",
            )
            raise api_error(403, "ROLE_FORBIDDEN", "The role cannot read global rejection evidence.")
        after_at, after_reason = _decode_cursor(
            cursor, identity_field="reason_code", api_error=api_error
        )
        result = await asyncio.to_thread(
            run_read,
            lambda: repo.page_ingest_rejections(
                reason_code=reason_code,
                after_last_seen_at=after_at,
                after_reason_code=after_reason,
                limit=limit,
            ),
        )
        return page_response(request, result, identity_field="reason_code")

    @app.get(f"{API_PREFIX}/system/health")
    async def system_health(request: Request, principal=authenticated_dependency):
        allowed = {
            SystemRole.PLATFORM_SUPER_ADMIN,
            SystemRole.ORG_ADMIN,
            SystemRole.AUDITOR,
        }
        if not principal.user.roles.intersection(allowed) and not any(
            has_function_grant(principal.user, org) for org in principal.user.organization_scopes
        ):
            record_event(
                request,
                action="system.read",
                result="DENIED",
                reason_code="ROLE_FORBIDDEN",
                actor_hint=principal.user.user_id,
                target_hint="system-health",
            )
            raise api_error(403, "ROLE_FORBIDDEN", "The role cannot read system health.")
        checked_at = clock()
        if hasattr(repo, "system_health_snapshot"):
            extra = {} if disk_root is None else {"disk_root": disk_root}
            values = await asyncio.to_thread(
                run_read, lambda: repo.system_health_snapshot(checked_at=checked_at, **extra)
            )
        else:
            values = [
                {
                    "component": component,
                    "status": "UNVERIFIED",
                    "reason_code": "HEALTH_PROBE_NOT_CONFIGURED",
                    "checked_at": checked_at.isoformat(),
                    "evidence": {},
                }
                for component in ("api", "postgresql", "tdengine", "worker", "disk", "backup")
            ]
        return success(request, values)


__all__ = ["install_operations_routes"]
