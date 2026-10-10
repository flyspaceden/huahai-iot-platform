"""Station-scoped real pond bindings and persistent environmental case details."""

import re
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .metadata_repository import MetadataRepositoryError, WriteCommand
from .models import SecurityAuditEvent, SystemRole
from .security import canonical_json_hash, token_hash, user_agent_hash

PREFIX = "/api/iot/admin/v1/real-cases"
MANAGERS = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}
OPERATORS = MANAGERS | {SystemRole.STATION_OPERATOR, SystemRole.CONTROL_OPERATOR}


class ChannelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gateway_id: UUID
    channel_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class PondBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    pond_id: UUID
    pond_name: str = Field(min_length=1, max_length=100)
    batch_id: UUID
    species_name: str = Field(min_length=1, max_length=100)
    scientific_name: str = Field(default="", max_length=100)
    growth_stage: str = Field(min_length=1, max_length=100)
    water_type: Literal["FRESHWATER", "BRACKISH", "MARINE", "UNKNOWN"] = "UNKNOWN"
    age_days: int | None = Field(default=None, ge=0, le=3650)
    estimated_fish_count: int | None = Field(default=None, ge=0, le=1000000000)
    average_weight_g: float | None = Field(default=None, gt=0, le=1000000, allow_inf_nan=False)
    water_volume_m3: float | None = Field(default=None, gt=0, le=1000000000, allow_inf_nan=False)
    husbandry_observed_on: date | None = None
    confirmed_same_pond: Literal[True]
    enabled: bool = True
    channels: list[ChannelSelection] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def distinct(self):
        if len({(c.gateway_id, c.channel_id) for c in self.channels}) != len(self.channels):
            raise ValueError("Duplicate channel")
        estimates = (self.age_days, self.estimated_fish_count, self.average_weight_g, self.water_volume_m3)
        if any(v is not None for v in estimates) and self.husbandry_observed_on is None:
            raise ValueError("Husbandry observation date required")
        if (
            self.husbandry_observed_on
            and self.husbandry_observed_on > datetime.now(ZoneInfo("Asia/Shanghai")).date()
        ):
            raise ValueError("Future observation date")
        return self


class CaseNote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["ACKNOWLEDGE", "NOTE", "CLOSE_REVIEW"] = "NOTE"
    note: str = Field(min_length=1, max_length=2000)


class PostgresCaseStore:
    def __init__(self, repo):
        self.repo = repo

    def rpc(self, station, action, sql, args=(), write=False):
        for attempt in range(3):
            try:
                return self.repo._protected_rpc(
                    action,
                    sql,
                    args,
                    write=write,
                    station_id=station.station_id,
                    organization_id=station.organization_id,
                    statement_timeout_ms=5000,
                )
            except MetadataRepositoryError as e:
                if e.reason_code != "SERIALIZATION_CONFLICT" or attempt == 2:
                    raise

    def profiles(self, s):
        return self.rpc(s, "station.read", "SELECT admin_rpc.pond_case_profiles(%s)", (s.station_id,))

    def cases(self, s, id=None):
        return self.rpc(s, "alert.read", "SELECT admin_rpc.pond_cases(%s,%s)", (s.station_id, id))

    def configure(self, s, id, version, body, cmd):
        return self.rpc(
            s,
            "station.update",
            "SELECT admin_rpc.pond_case_configure(%s,%s,%s,%s,%s)",
            (s.station_id, id, version, Jsonb(body), self.repo._command(cmd)),
            True,
        )

    def pause(self, s, id, version, cmd):
        return self.rpc(
            s,
            "station.update",
            "SELECT admin_rpc.pond_case_pause(%s,%s,%s,%s)",
            (s.station_id, id, version, self.repo._command(cmd)),
            True,
        )

    def note(self, s, id, version, body, cmd):
        return self.rpc(
            s,
            "alert.ack",
            "SELECT admin_rpc.pond_case_note(%s,%s,%s,%s,%s,%s)",
            (s.station_id, id, version, body["action"], body["note"], self.repo._command(cmd)),
            True,
        )


def install_real_case_routes(
    app,
    *,
    repo,
    clock,
    authenticated_dependency,
    write_dependency,
    success,
    api_error,
    can_access_station,
    store=None,
):
    current = store or (PostgresCaseStore(repo) if hasattr(repo, "_protected_rpc") else None)

    def scope(principal, id):
        if current is None:
            raise api_error(503, "REAL_CASE_STORAGE_UNAVAILABLE", "病例持久化服务尚未配置")
        s = repo.get_station(str(id))
        o = repo.get_organization(s.organization_id) if s else None
        if (
            not s
            or not o
            or str(s.status) != "ACTIVE"
            or str(o.status) != "ACTIVE"
            or str(s.source_type) == "TEST_GENERATOR"
            or str(getattr(s, "data_truth", "")) == "TEST_ONLY"
            or not can_access_station(principal.user, s)
        ):
            raise api_error(404, "RESOURCE_NOT_FOUND", "基地不在当前授权范围")
        return s

    def respond(request, fn):
        try:
            data = fn()
        except MetadataRepositoryError as e:
            raise api_error(e.status_code, e.reason_code, e.message) from e
        response = success(request, data, status_code=200)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def command(request, principal, s, body, id):
        match = re.fullmatch(r'"?(0|[1-9][0-9]{0,17})"?', request.headers.get("If-Match", ""))
        key = request.headers.get("Idempotency-Key", "").strip()
        if not match or not key or len(key) > 256:
            raise api_error(428, "VERSION_PRECONDITION_REQUIRED", "版本与幂等键必填")
        version = int(match.group(1))
        actor = principal.user.user_id
        route = request.method + "|" + request.url.path + "|" + str(s.station_id)
        cmd = WriteCommand(
            actor_id=actor,
            route_key=route,
            request_hash=canonical_json_hash(
                {"body": body, "id": str(id), "station_id": s.station_id, "version": version}
            ),
            idempotency_key_hash=token_hash(key),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid4().hex),
                actor_hint=actor,
                action="real_case.write",
                target_hint=str(id),
                result="SUCCESS",
                reason_code="REAL_CASE_WRITE",
                occurred_at=clock(),
                organization_id=s.organization_id,
                station_id=s.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )
        return version, cmd

    @app.get(PREFIX)
    def read(request: Request, station_id: Annotated[UUID, Query()], principal=authenticated_dependency):
        s = scope(principal, station_id)
        return respond(
            request,
            lambda: {
                **current.profiles(s),
                "cases": current.cases(s),
                "can_configure": bool(principal.user.roles & MANAGERS),
                "can_note": bool(principal.user.roles & OPERATORS),
            },
        )

    @app.get(PREFIX + "/cases/{case_id}")
    def detail(
        request: Request,
        case_id: UUID,
        station_id: Annotated[UUID, Query()],
        principal=authenticated_dependency,
    ):
        s = scope(principal, station_id)
        return respond(request, lambda: current.cases(s, str(case_id)))

    @app.post(PREFIX + "/profiles/{profile_id}")
    def configure(
        request: Request,
        profile_id: UUID,
        body: PondBinding,
        station_id: Annotated[UUID, Query()],
        principal=write_dependency,
    ):
        s = scope(principal, station_id)
        if not principal.user.roles & MANAGERS:
            raise api_error(403, "ROLE_FORBIDDEN", "仅基地管理人员可配置")
        payload = body.model_dump(mode="json")
        version, cmd = command(request, principal, s, payload, profile_id)
        return respond(request, lambda: current.configure(s, str(profile_id), version, payload, cmd))

    @app.post(PREFIX + "/profiles/{profile_id}/pause")
    def pause(
        request: Request, profile_id: UUID, station_id: Annotated[UUID, Query()], principal=write_dependency
    ):
        s = scope(principal, station_id)
        if not principal.user.roles & MANAGERS:
            raise api_error(403, "ROLE_FORBIDDEN", "仅基地管理人员可暂停")
        version, cmd = command(request, principal, s, {"enabled": False}, profile_id)
        return respond(request, lambda: current.pause(s, str(profile_id), version, cmd))

    @app.post(PREFIX + "/cases/{case_id}/notes")
    def note(
        request: Request,
        case_id: UUID,
        body: CaseNote,
        station_id: Annotated[UUID, Query()],
        principal=write_dependency,
    ):
        s = scope(principal, station_id)
        if not principal.user.roles & OPERATORS:
            raise api_error(403, "ROLE_FORBIDDEN", "无复核记录权限")
        payload = body.model_dump()
        version, cmd = command(request, principal, s, payload, case_id)
        return respond(request, lambda: current.note(s, str(case_id), version, payload, cmd))
