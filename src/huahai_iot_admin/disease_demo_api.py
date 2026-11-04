"""Authenticated, station-scoped persistence for isolated disease demonstrations."""

from __future__ import annotations

import re
from copy import deepcopy
from hashlib import sha256
from threading import RLock
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot_admin.disease_demo_engine import DemoRun, restore_demo_run

from .disease_demo_scenarios import SCENARIOS
from .metadata_repository import MetadataRepositoryError, WriteCommand
from .models import SecurityAuditEvent, SystemRole
from .permission_context import has_function_grant
from .security import canonical_json_hash, token_hash, user_agent_hash

PREFIX = "/api/iot/admin/v1/disease-demo"
SECTORS = ("aquaculture", "plant")
MANAGER_ROLES = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}
_SCENARIOS = {item["id"]: item for item in SCENARIOS}
_DEFAULT_SCENARIO = {"aquaculture": "water_baseline", "plant": "plant_baseline"}


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class ResetBody(StrictBody):
    scenario_id: str = Field(min_length=1, max_length=32)
    seed: int = Field(default=42, ge=0, le=1_000_000)


class AdvanceBody(StrictBody):
    steps: int = Field(default=1, ge=1, le=36)


class AckBody(StrictBody):
    event_id: str = Field(min_length=1, max_length=128)
    note: str = Field(min_length=2, max_length=500)


class TaskBody(StrictBody):
    task_id: str = Field(min_length=1, max_length=128)
    note: str = Field(min_length=2, max_length=500)


class MemoryDiseaseDemoStore:
    """Test adapter; production uses the protected PostgreSQL RPC mixin."""

    def __init__(self):
        self._lock = RLock()
        self._rows: dict[tuple[str, str], dict] = {}
        self._idempotency: dict[tuple[str, str, str], dict] = {}
        self.audit: list[dict] = []

    def disease_demo_snapshot(self, station_id: str):
        with self._lock:
            states = {
                sector: {"version": row["version"], "snapshot": deepcopy(row["snapshot"])}
                for (target, sector), row in self._rows.items()
                if target == station_id
            }
        return {
            "station_id": station_id,
            "source_type": "TEST_GENERATOR",
            "data_truth": "TEST_ONLY",
            "states": states,
        }

    def disease_demo_write(self, station_id, sector, operation, expected, snapshot, command, current):
        with self._lock:
            idem_key = (command.actor_id, command.route_key, command.idempotency_key_hash)
            cached = self._idempotency.get(idem_key)
            if cached is not None:
                if cached["request_hash"] != command.request_hash:
                    raise MetadataRepositoryError(
                        409, "IDEMPOTENCY_KEY_REUSED", "Idempotency key was reused."
                    )
                return {"value": deepcopy(cached["value"]), "replayed": True}
            row = self._rows.get((station_id, sector))
            actual = row["version"] if row else 0
            if actual != expected:
                raise MetadataRepositoryError(409, "VERSION_CONFLICT", "Reload before saving.")
            version = actual + 1
            saved = deepcopy(snapshot)
            saved["version"] = version
            result = {"station_id": station_id, "sector": sector, "version": version,
                      "snapshot": deepcopy(saved)}
            self._rows[station_id, sector] = {"version": version, "snapshot": saved}
            self._idempotency[idem_key] = {"request_hash": command.request_hash, "value": deepcopy(result)}
            self.audit.append({"station_id": station_id, "sector": sector, "operation": operation,
                               "actor_id": command.actor_id, "version": version})
            return {"value": result, "replayed": False}


class PostgresDiseaseDemoMixin:
    """Production persistence through station-scoped authorization RPCs only."""

    def disease_demo_available(self):
        installed = self._rpc(
            "SELECT to_regprocedure('admin_rpc.disease_demo_contract_status()') IS NOT NULL"
        )
        if not installed:
            partial = self._rpc(
                "SELECT to_regclass('iot.disease_demo_runs') IS NOT NULL "
                "OR to_regprocedure('admin_rpc.disease_demo_snapshot(uuid)') IS NOT NULL"
            )
            if partial:
                raise RuntimeError("POSTGRES_DISEASE_DEMO_PARTIAL_INSTALL")
            return False
        contract = self._rpc("SELECT admin_rpc.disease_demo_contract_status()")
        return isinstance(contract, dict) and contract.get("applied") is True

    def validate_disease_demo_contract(self):
        contract = self._rpc("SELECT admin_rpc.disease_demo_contract_status()")
        if not isinstance(contract, dict) or not all(
            contract.get(key) is True
            for key in ("applied", "force_rls", "login_no_table_access", "runtime_no_write", "rpc_complete")
        ):
            raise RuntimeError("POSTGRES_DISEASE_DEMO_CONTRACT_INVALID")
        return contract

    def _disease_demo_scope(self, station_id):
        station = self.get_station(station_id)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "Station not found.")
        return {"organization_id": station.organization_id, "station_id": station_id}

    def disease_demo_snapshot(self, station_id):
        return self._protected_rpc(
            "station.read",
            "SELECT admin_rpc.disease_demo_snapshot(%s::uuid)",
            (station_id,),
            **self._disease_demo_scope(station_id),
        )

    def disease_demo_write(self, station_id, sector, operation, expected, snapshot, command, current):
        for attempt in range(3):
            try:
                return self._protected_rpc(
                    "station.update",
                    "SELECT admin_rpc.disease_demo_write(%s::uuid,%s,%s,%s,%s,%s)",
                    (station_id, sector, operation, expected, Jsonb(snapshot), self._command(command)),
                    write=True,
                    **self._disease_demo_scope(station_id),
                )
            except MetadataRepositoryError as error:
                if error.reason_code != "SERIALIZATION_CONFLICT" or attempt == 2:
                    raise


def _empty_snapshot(station_id: str) -> dict:
    states = {}
    for sector, scenario_id in _DEFAULT_SCENARIO.items():
        run_id = sha256(f"{station_id}:{sector}:{scenario_id}:42".encode()).hexdigest()[:32]
        run = DemoRun(scenario_id, seed=42, run_id=run_id)
        payload = run.payload()
        payload["scope_note"] = "独立演示，不代表当前基地现场采样；不计入真实告警或本站待处置数。"
        states[sector] = {"version": 0, "snapshot": payload}
    return {
        "station_id": station_id,
        "source_type": "TEST_GENERATOR",
        "data_truth": "TEST_ONLY",
        "states": states,
    }


def _with_defaults(value: dict | None, station_id: str) -> dict:
    if not isinstance(value, dict):
        value = _empty_snapshot(station_id)
    states = value.get("states") if isinstance(value.get("states"), dict) else {}
    defaults = _empty_snapshot(station_id)["states"]
    normalized = {}
    for sector in SECTORS:
        item = states.get(sector)
        if (isinstance(item, dict) and isinstance(item.get("snapshot"), dict)
                and type(item.get("version")) is int and item["version"] >= 1):
            snapshot = item["snapshot"]
            if snapshot.get("source_type") != "TEST_GENERATOR" or snapshot.get("data_truth") != "TEST_ONLY":
                raise ValueError("invalid disease demo provenance")
            normalized[sector] = {"version": item["version"], "snapshot": item["snapshot"]}
        else:
            normalized[sector] = defaults[sector]
    return {"station_id": station_id, "source_type": "TEST_GENERATOR", "data_truth": "TEST_ONLY",
            "scenarios": list(_SCENARIOS.values()), "states": normalized}


def _expected_version(request: Request) -> int:
    raw = request.headers.get("If-Match", "").strip()
    if not raw:
        raise ValueError("VERSION_PRECONDITION_REQUIRED")
    matched = re.fullmatch(r'"?(0|[1-9][0-9]*)"?', raw)
    if not matched:
        raise ValueError("IF_MATCH_INVALID")
    return int(matched.group(1))


def _manager(principal, station, api_error):
    if not (principal.user.roles & MANAGER_ROLES or has_function_grant(principal.user, station.organization_id)):
        raise api_error(
            403, "ROLE_FORBIDDEN",
            "Only platform or organization administrators may control demo scenarios.",
        )


def install_disease_demo_routes(
    app, *, repo, clock, authenticated_dependency, write_dependency, success, api_error,
    can_access_station, store=None,
):
    repository = store or repo
    if not callable(getattr(repository, "disease_demo_snapshot", None)) or not callable(
        getattr(repository, "disease_demo_write", None)
    ):
        repository = MemoryDiseaseDemoStore()

    def require_available():
        if not isinstance(repository, MemoryDiseaseDemoStore) and (
            not hasattr(repository, "disease_demo_available") or not repository.disease_demo_available()
        ):
            raise api_error(503, "DISEASE_DEMO_UNAVAILABLE", "Disease demo storage is not enabled.")

    def station_scope(principal, identifier):
        station = repo.get_station(identifier)
        status = getattr(getattr(station, "status", None), "value", getattr(station, "status", None))
        organization = repo.get_organization(station.organization_id) if station is not None else None
        organization_status = getattr(
            getattr(organization, "status", None), "value", getattr(organization, "status", None)
        )
        if (station is None or status != "ACTIVE" or organization is None or organization_status != "ACTIVE"
                or not can_access_station(principal.user, station)):
            raise api_error(404, "RESOURCE_NOT_FOUND", "Station is unavailable.")
        return station

    def current_snapshot(station_id):
        require_available()
        try:
            return _with_defaults(repository.disease_demo_snapshot(station_id), station_id)
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, error.message) from error

    def respond(request, value):
        response = success(request, value, status_code=200)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def write(request, principal, station, sector, operation, body):
        require_available()
        _manager(principal, station, api_error)
        if sector not in SECTORS:
            raise api_error(404, "RESOURCE_NOT_FOUND", "Unknown demo sector.")
        try:
            expected = _expected_version(request)
        except ValueError as error:
            code = str(error)
            status = 428 if code == "VERSION_PRECONDITION_REQUIRED" else 400
            raise api_error(status, code, "A valid If-Match version is required.") from error
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key or len(key) > 256:
            reason = "IDEMPOTENCY_KEY_REQUIRED" if not key else "IDEMPOTENCY_KEY_INVALID"
            raise api_error(428 if not key else 422, reason, "A bounded Idempotency-Key is required.")
        before = current_snapshot(str(station.station_id))
        current = before["states"][sector]
        route = f"disease-demo.{operation}|{request.url.path}"
        payload = body.model_dump()
        command = WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route,
            request_hash=canonical_json_hash({"route": route, "station": str(station.station_id),
                                              "sector": sector, "version": expected, "body": payload}),
            idempotency_key_hash=token_hash(key),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid4().hex),
                actor_hint=principal.user.user_id,
                action=f"disease_demo.{operation}",
                target_hint=f"{station.station_id}:{sector}",
                result="SUCCESS",
                reason_code="DISEASE_DEMO_UPDATED",
                occurred_at=clock(),
                organization_id=station.organization_id,
                station_id=station.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

        def persist(proposed):
            try:
                return repository.disease_demo_write(
                    str(station.station_id), sector, operation, expected, proposed, command, current
                )
            except MetadataRepositoryError as error:
                raise api_error(error.status_code, error.reason_code, error.message) from error

        # Let the store resolve an uncertain retry before replaying state transitions.
        # This also makes a retry safe after a run has reached its final step.
        if current["version"] != expected:
            result = persist(current["snapshot"])
            value = result["value"]
            response = respond(request, value)
            response.headers["ETag"] = f'"{value["version"]}"'
            return response

        stored = current["snapshot"]
        try:
            if operation == "reset":
                scenario_id = body.scenario_id
                scenario = _SCENARIOS.get(scenario_id)
                if scenario is None or scenario["sector"] != sector:
                    raise ValueError("unknown scenario for sector")
                run = DemoRun(scenario_id, seed=body.seed)
            else:
                run = restore_demo_run(stored)
                if operation == "advance":
                    run.advance(body.steps)
                elif operation == "ack":
                    note = body.note.strip()
                    if len(note) < 2:
                        raise ValueError("note is too short")
                    run.acknowledge(body.event_id, note)
                elif operation == "task":
                    note = body.note.strip()
                    if len(note) < 2:
                        raise ValueError("note is too short")
                    run.complete_task(body.task_id, note)
                else:
                    raise ValueError("unsupported operation")
            snapshot = run.payload()
        except (KeyError, ValueError) as error:
            reason = str(error)
            status = 404 if isinstance(error, KeyError) else 422
            raise api_error(status, "DEMO_STATE_INVALID", reason) from error
        snapshot["scope_note"] = "独立演示，不代表当前基地现场采样；不计入真实告警或本站待处置数。"
        result = persist(snapshot)
        value = result["value"]
        response = respond(request, value)
        response.headers["ETag"] = f'"{value["version"]}"'
        return response

    @app.get("/api/iot/admin/v1/screen-overview/disease-demo")
    @app.get(PREFIX)
    def read_demo(request: Request, station_id: Annotated[UUID, Query()], principal=authenticated_dependency):
        station_scope(principal, str(station_id))
        return respond(request, current_snapshot(str(station_id)))

    @app.post(PREFIX + "/{station_id}/{sector}/reset")
    def reset_demo(
        request: Request, station_id: UUID, sector: Literal["aquaculture", "plant"], body: ResetBody,
        principal=write_dependency,
    ):
        station = station_scope(principal, str(station_id))
        return write(request, principal, station, sector, "reset", body)

    @app.post(PREFIX + "/{station_id}/{sector}/advance")
    def advance_demo(
        request: Request, station_id: UUID, sector: Literal["aquaculture", "plant"], body: AdvanceBody,
        principal=write_dependency,
    ):
        station = station_scope(principal, str(station_id))
        return write(request, principal, station, sector, "advance", body)

    @app.post(PREFIX + "/{station_id}/{sector}/ack")
    def acknowledge_demo(request: Request, station_id: UUID, sector: Literal["aquaculture", "plant"],
                        body: AckBody, principal=write_dependency):
        station = station_scope(principal, str(station_id))
        return write(request, principal, station, sector, "ack", body)

    @app.post(PREFIX + "/{station_id}/{sector}/complete-task")
    def complete_demo_task(request: Request, station_id: UUID, sector: Literal["aquaculture", "plant"],
                           body: TaskBody, principal=write_dependency):
        station = station_scope(principal, str(station_id))
        return write(request, principal, station, sector, "task", body)

    from .water_monitor import install_water_monitor_routes

    install_water_monitor_routes(
        app, repo=repo, clock=clock, authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency, success=success, api_error=api_error,
        can_access_station=can_access_station,
    )
