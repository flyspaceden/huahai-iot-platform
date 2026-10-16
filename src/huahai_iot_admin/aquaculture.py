"""Aquaculture exhibition routes and capability-scoped PostgreSQL adapter."""

from __future__ import annotations

import re
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot.aquaculture import public_unit, replay, update_rule

from .metadata_repository import MetadataRepositoryError, WriteCommand
from .models import SecurityAuditEvent, SystemRole
from .permission_context import has_function_grant
from .security import canonical_json_hash, token_hash, user_agent_hash

PREFIX = "/api/iot/admin/v1/aquaculture"


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class RulePatch(StrictBody):
    min: float | None = None
    max: float | None = None
    critical_min: float | None = None
    critical_max: float | None = None
    ideal_min: float | None = None
    ideal_max: float | None = None
    duration_seconds: float | None = Field(default=None, ge=0, le=86400)
    recovery_seconds: float | None = Field(default=None, ge=0, le=86400)
    margin: float | None = Field(default=None, ge=0)
    basis_note: str | None = Field(default=None, min_length=1, max_length=2000)


class ScenarioBody(StrictBody):
    scenario_id: str = Field(min_length=1, max_length=32)


class AckBody(StrictBody):
    event_id: str = Field(min_length=1, max_length=256)
    note: str = Field(default="", max_length=2000)


class PostgresAquacultureMixin:
    def aquaculture_available(self):
        presence = self._rpc("""
            SELECT jsonb_build_object(
              'contract', to_regprocedure('admin_rpc.aquaculture_contract_status()') IS NOT NULL,
              'tables', (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='iot' AND c.relname IN
                  ('aquaculture_units','aquaculture_rule_versions','aquaculture_runs')))
        """)
        if not presence["contract"]:
            if presence["tables"]:
                raise RuntimeError("POSTGRES_AQUACULTURE_PARTIAL_INSTALL")
            return False
        status = self._rpc("SELECT admin_rpc.aquaculture_contract_status()")
        return status.get("state") != "ROLLED_BACK_PRESERVED"

    def validate_aquaculture_contract(self):
        value = self._rpc("SELECT admin_rpc.aquaculture_contract_status()")
        if not isinstance(value, dict) or not all(
            value.get(key) is True
            for key in ("applied", "force_rls", "login_no_table_access", "runtime_no_write")
        ):
            raise RuntimeError("POSTGRES_AQUACULTURE_CONTRACT_INVALID")
        return value

    def aquaculture_snapshot(self, station_id):
        return self._protected_rpc(
            "alert.read", "SELECT admin_rpc.aquaculture_snapshot(%s)", (str(station_id),)
        )

    def aquaculture_unit(self, identifier):
        return self._protected_rpc("alert.read", "SELECT admin_rpc.aquaculture_unit(%s)", (str(identifier),))

    def aquaculture_write(self, identifier, operation, payload, expected_version, command, current):
        action = "alert.ack" if operation == "ack" else "station.update"
        cached = self._protected_rpc(
            action,
            "SELECT admin_rpc.aquaculture_cached(%s,%s,%s)",
            (str(identifier), operation, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=current["station_id"],
        )
        if cached is not None:
            return {"value": cached, "replayed": True}
        if operation == "rule":
            proposed = update_rule(current, payload)
        elif operation == "scenario":
            proposed = replay(current, payload["scenario_id"])
        else:
            proposed = None
        # SQL checks original request hash before version; retries are safe even
        # when the current state has advanced since the initial request.
        return self._protected_rpc(
            action,
            "SELECT admin_rpc.aquaculture_write(%s,%s,%s,%s,%s,%s)",
            (
                str(identifier),
                operation,
                expected_version,
                Jsonb(payload),
                Jsonb(proposed),
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=current["station_id"],
            write=True,
        )


def install_aquaculture_routes(
    app,
    *,
    repo,
    clock,
    authenticated_dependency,
    write_dependency,
    success,
    api_error,
    record_event,
    can_access_station,
):
    def require_available():
        if not hasattr(repo, "aquaculture_snapshot") or (
            hasattr(repo, "aquaculture_available") and not repo.aquaculture_available()
        ):
            raise api_error(503, "AQUACULTURE_UNAVAILABLE", "Aquaculture storage is not enabled.")

    def fail(error):
        raise api_error(error.status_code, error.reason_code, error.message)

    def station_scope(principal, identifier):
        station = repo.get_station(identifier)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "Station not found.")
        if not can_access_station(principal.user, station):
            raise api_error(403, "SCOPE_FORBIDDEN", "Station outside assigned scope.")
        return station

    def command_for(request, principal, station, operation, identifier, payload, version):
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "An Idempotency-Key is required.")
        if len(key) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "Idempotency key too long.")
        route = f"aquaculture.{operation}|{request.url.path}"
        return WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route,
            request_hash=canonical_json_hash(
                {"route": route, "target": identifier, "body": payload, "version": version}
            ),
            idempotency_key_hash=token_hash(key),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid4().hex),
                actor_hint=principal.user.user_id,
                action=f"aquaculture.{operation}",
                target_hint=identifier,
                result="SUCCESS",
                reason_code="AQUACULTURE_UPDATED",
                occurred_at=clock(),
                organization_id=station.organization_id,
                station_id=station.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

    @app.get(PREFIX)
    def listing(request: Request, station_id: Annotated[UUID, Query()], principal=authenticated_dependency):
        try:
            require_available()
            station_scope(principal, str(station_id))
            value = repo.aquaculture_snapshot(str(station_id))
            return success(request, value, status_code=200)
        except MetadataRepositoryError as error:
            fail(error)

    def write(request, principal, identifier, operation, payload):
        raw = request.headers.get("If-Match", "").strip()
        if not raw:
            raise api_error(428, "VERSION_PRECONDITION_REQUIRED", "If-Match is required.")
        matched = re.fullmatch(r'"?([1-9][0-9]*)"?', raw)
        if not matched:
            raise api_error(400, "IF_MATCH_INVALID", "If-Match must contain a resource version.")
        version = int(matched.group(1))
        try:
            require_available()
            current = repo.aquaculture_unit(str(identifier))
            if current is None:
                raise api_error(404, "RESOURCE_NOT_FOUND", "Unit not found.")
            station = station_scope(principal, current["station_id"])
            if operation != "ack" and not (principal.user.roles & {
                SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN,
            } or has_function_grant(principal.user, station.organization_id)):
                raise api_error(403, "ROLE_FORBIDDEN", "Administrator or explicit function grant required.")
            command = command_for(request, principal, station, operation, str(identifier), payload, version)
            result = repo.aquaculture_write(str(identifier), operation, payload, version, command, current)
            response = success(request, public_unit(result["value"]), status_code=200)
            response.headers["ETag"] = f'"{result["value"]["version"]}"'
            return response
        except ValueError as error:
            raise api_error(422, "REQUEST_INVALID", str(error)) from error
        except MetadataRepositoryError as error:
            record_event(
                request,
                action=f"aquaculture.{operation}",
                result="CONFLICT" if error.status_code == 409 else "DENIED",
                reason_code=error.reason_code,
                actor_hint=principal.user.user_id,
                target_hint=str(identifier),
            )
            fail(error)

    @app.patch(PREFIX + "/{unit_id}/rule")
    def change_rule(unit_id: UUID, request: Request, payload: RulePatch, principal=write_dependency):
        return write(request, principal, unit_id, "rule", payload.model_dump(exclude_unset=True))

    @app.post(PREFIX + "/{unit_id}/scenario")
    def change_scenario(unit_id: UUID, request: Request, payload: ScenarioBody, principal=write_dependency):
        return write(request, principal, unit_id, "scenario", payload.model_dump())

    @app.post(PREFIX + "/{unit_id}/ack")
    def acknowledge(unit_id: UUID, request: Request, payload: AckBody, principal=write_dependency):
        return write(request, principal, unit_id, "ack", payload.model_dump())
