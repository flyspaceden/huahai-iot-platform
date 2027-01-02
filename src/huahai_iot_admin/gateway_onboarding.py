"""Scoped onboarding routes. Long-lived secrets stay in the private delivery service."""

from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .pond_request_context import current_pond_request

ROLES = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR}


class Begin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gateway_id: UUID | None = None
    station_id: UUID | None = None
    unit_id: UUID | None = None
    place: Literal["UNIT", "STATION"] = "UNIT"  # STATION：直接装在基地上，不选塘和地块
    serial_no: str | None = Field(default=None, max_length=128)
    name: str = Field(min_length=1, max_length=120)
    install_position: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def target(self):
        if (self.gateway_id is None) == (self.station_id is None):
            raise ValueError("Choose exactly one target")
        if self.place == "STATION" and (self.station_id is None or self.unit_id is not None):
            raise ValueError("A box on the base takes station_id only")
        return self


class StationPlace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    station_id: UUID


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: StrictInt = Field(ge=1)


class Probe(Mutation):
    # 这里只挡格式；哪些型号和固件能装，由数据库的核对名单决定。
    hardware: str = Field(pattern=r"^[A-Z0-9][A-Z0-9-]{0,31}$")
    vendor_firmware: str = Field(max_length=32, pattern=r"^[0-9]+(\.[0-9]+){0,3}$")
    uname_machine: str | None = Field(default=None, max_length=128, pattern=r"^[\x20-\x7e]+$")
    uid: str = Field(pattern=r"^[0-9a-f]{12,64}$")
    free_bytes: StrictInt = Field(ge=0, le=2**32)
    existing_identity: StrictBool
    previous_session_id: UUID | None = None


class Prepare(Mutation):
    bundle_id: UUID


class Delivery(Mutation):
    delivery_token: str = Field(pattern=r"^[A-Za-z0-9_-]{43,128}$")


class Report(Mutation):
    success: StrictBool


class Restart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=120)
    install_position: str = Field(default="", max_length=200)


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str = Field(pattern=r"^[0-9a-f]{12,64}$")
    model: str = Field(pattern=r"^[A-Z0-9][A-Z0-9-]{0,31}$")
    # 盒子上写着的接入会话；有旧身份但读不出是哪条会话时，只带 existing_identity。
    session_id: UUID | None = None
    existing_identity: StrictBool = False


# 认盒子等于一个“这个编号登记过没有”的查询口：每人 10 分钟 30 次，超过锁 10 分钟。
LOOKUP_LIMIT = {"window_seconds": 600, "threshold": 30, "lock_seconds": 600}


class OnboardingRepository:
    def __init__(self, repository: Any):
        self.repo = repository

    def call(self, action, function, params=(), *, write=False):
        for attempt in range(5):
            try:
                return self.repo._protected_rpc(action, "SELECT admin_rpc." + function, params, write=write)
            except MetadataRepositoryError as error:
                state = getattr(error.__cause__, "sqlstate", None)
                # These errors guarantee rollback. Replay the same version/body/key
                # in a fresh transaction; never retry business rejection or network IO.
                if write and state in {"40001", "40P01"} and attempt < 4:
                    time.sleep(0.01 * (2 ** attempt))
                    continue
                if state in {"42883", "42P01"}:
                    raise MetadataRepositoryError(
                        503, "ONBOARDING_NOT_CONFIGURED", "网关接入服务尚未配置。"
                    ) from error
                raise
        raise RuntimeError("ONBOARDING_RETRY_EXHAUSTED")

    def begin(self, gateway, name, position, key, trace):
        return self.call(
            "gateway.update",
            "gateway_onboarding_begin(%s::uuid,%s,%s,%s,%s::uuid)",
            (gateway, name, position, key, trace),
            write=True,
        )

    def create(self, station, name, position, serial, key, trace):
        return self.call(
            "gateway.create",
            "gateway_onboarding_create(%s::uuid,%s,%s,%s,%s,%s::uuid)",
            (station, name, position, serial, key, trace),
            write=True,
        )

    def create_for_pond(self, station, unit, name, position, serial, key, trace):
        return self.call(
            "gateway.create",
            "gateway_onboarding_create_for_pond(%s::uuid,%s::uuid,%s,%s,%s,%s,%s::uuid)",
            (station, unit, name, position, serial, key, trace), write=True,
        )

    def place_station(self, station):
        return self.call("gateway.create", "gateway_onboarding_place_station(%s::uuid)", (station,), write=True)

    def create_for_station(self, station, name, position, serial, key, trace):
        return self.call(
            "gateway.create",
            "gateway_onboarding_create_for_station(%s::uuid,%s,%s,%s,%s,%s::uuid)",
            (station, name, position, serial, key, trace), write=True,
        )

    def begin_for_pond(self, gateway, unit, name, position, key, trace):
        return self.call(
            "gateway.update",
            "gateway_onboarding_begin_for_pond(%s::uuid,%s::uuid,%s,%s,%s,%s::uuid)",
            (gateway, unit, name, position, key, trace), write=True,
        )

    def restart(self, session, unit, name, position, key, trace):
        value = self.call(
            "gateway.create",
            "gateway_onboarding_restart(%s::uuid,%s::uuid,%s,%s,%s,%s::uuid)",
            (session, unit, name, position, key, trace), write=True,
        )
        return self._pond_session(value, unit, initial=True)

    def list_others(self, station, unit):
        return self.call(
            "gateway.create", "gateway_initial_onboarding_others(%s::uuid,%s::uuid)", (station, unit)
        )

    def lookup_throttled(self, user_id):
        """先看锁没锁，再记这一次；借用登录限流的计数表。"""
        key, now = "gateway-lookup:" + user_id, datetime.now(UTC)
        if self.repo.is_login_throttled(key, now):
            return True
        self.repo.record_login_failure(key, now, **LOOKUP_LIMIT)
        return False

    def lookup(self, unit, uid, session, has_identity, trace):
        return self.call(
            "gateway.create",
            "gateway_hardware_lookup(%s::uuid,%s,%s::uuid,%s,%s::uuid)",
            (unit, hashlib.sha256(uid.encode()).hexdigest(), session, has_identity, trace), write=True,
        )

    @staticmethod
    def _pond_session(value, unit, *, initial=False):
        if (not isinstance(value, dict) or not unit
                or value.get("unit_id", unit if initial else None) != unit
                or (value.get("control_eligible") is not None and value["control_eligible"] is not False)
                or (initial and value.get("initial_access", True) is not True)
                or (initial and value.get("assignment_basis", "REGISTERED_PLAN") != "REGISTERED_PLAN")):
            raise MetadataRepositoryError(
                503, "ONBOARDING_RESPONSE_INVALID", "接入会话归属暂不可确认，请重新读取。"
            )
        # 受保护RPC已核验塘归属；首次接入RPC另核验本人登记的原计划。
        return {**value, "unit_id": unit, "control_eligible": False,
                **({"assignment_basis": "REGISTERED_PLAN", "initial_access": True} if initial else {})}

    def _initial_session(self, value):
        context = current_pond_request.get()
        if context is None:
            raise MetadataRepositoryError(422, "POND_REQUIRED", "请先选择塘口或地块。")
        return self._pond_session(value, context.unit_id, initial=True)

    def get(self, session, initial=False):
        value = self.call(
            "gateway.create" if initial else "gateway.read",
            "gateway_initial_onboarding_get(%s::uuid)" if initial else "gateway_onboarding_get(%s::uuid)",
            (session,),
        )
        return self._initial_session(value) if initial else value

    def list(self, station):
        return self.call("gateway.read", "gateway_onboarding_list(%s::uuid)", (station,))

    def list_for_pond(self, station, unit, initial=False):
        values = self.call("gateway.create" if initial else "gateway.read",
                           "gateway_initial_onboarding_list(%s::uuid,%s::uuid)" if initial else
                           "gateway_onboarding_list_for_pond(%s::uuid,%s::uuid)", (station, unit))
        if not isinstance(values, list):
            raise MetadataRepositoryError(
                503, "ONBOARDING_RESPONSE_INVALID", "接入会话列表暂不可确认，请重新读取。"
            )
        return [self._pond_session(value, unit, initial=initial) for value in values]

    def bundles(self, session=None):
        return (self.call("gateway.create", "gateway_initial_install_bundles(%s::uuid)", (session,)) if session
                else self.call("gateway.read", "gateway_install_bundles()"))

    def mutate(self, session, version, operation, body, key, trace, initial=False):
        value = self.call(
            "gateway.create" if initial else "gateway.update",
            "gateway_initial_onboarding_mutate(%s::uuid,%s,%s,%s::jsonb,%s,%s::uuid)" if initial else
            "gateway_onboarding_mutate(%s::uuid,%s,%s,%s::jsonb,%s,%s::uuid)",
            (session, version, operation, Jsonb(body), key, trace),
            write=True,
        )
        return self._initial_session(value) if initial else value


def install_onboarding_routes(
    app, *, repository, delivery_client, authenticated_dependency, write_dependency, api_error, success,
    require_pond_context=False,
):
    prefix = "/api/iot/admin/v1"

    async def invoke(method, *args):
        try:
            return await asyncio.to_thread(method, *args)
        except MetadataRepositoryError as error:
            raise api_error(
                error.status_code, error.reason_code, "网关接入请求未完成，请核对页面状态。"
            ) from error
        except Exception as error:
            raise api_error(503, "ONBOARDING_UNAVAILABLE", "网关接入服务暂不可用。") from error

    def require_role(request, principal):
        if not principal.user.roles & ROLES and not getattr(request.state, "function_permission_granted", False):
            raise api_error(403, "ROLE_FORBIDDEN", "当前账号不能接入网关。")

    def context(request, principal):
        require_role(request, principal)
        key = request.headers.get("Idempotency-Key", "")
        if not key or len(key) > 256 or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请使用有效请求编号重试。")
        return hashlib.sha256(key.encode()).hexdigest(), str(uuid4())

    @app.get(prefix + "/gateway-install-bundles")
    async def bundles(request: Request, session_id: UUID | None = None, principal=authenticated_dependency):
        if request.query_params.get("initial") == "true":
            if session_id is None:
                raise api_error(422, "ONBOARDING_SESSION_REQUIRED", "请先创建盒子的首次接入记录。")
            return success(request, await invoke(repository.bundles, str(session_id)))
        return success(request, await invoke(repository.bundles))

    @app.get(prefix + "/gateway-onboardings")
    async def listing(request: Request, station_id: UUID, unit_id: UUID | None = None, principal=authenticated_dependency):
        if require_pond_context and unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
        if request.query_params.get("initial") == "true":
            if unit_id is None:
                raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
            rows = await invoke(repository.list_for_pond, str(station_id), str(unit_id), True)
            # 旧接入页要求每一行都是本人的完整会话，所以别人的要明确要才给。
            if request.query_params.get("others") == "true":
                rows = rows + await invoke(repository.list_others, str(station_id), str(unit_id))
            return success(request, rows)
        return success(request, await invoke(repository.list_for_pond, str(station_id), str(unit_id))
                       if unit_id else await invoke(repository.list, str(station_id)))

    @app.get(prefix + "/gateway-onboardings/{session_id}")
    async def get(session_id: UUID, request: Request, principal=authenticated_dependency):
        return success(request, await invoke(repository.get, str(session_id), True)
                       if request.query_params.get("initial") == "true" else await invoke(repository.get, str(session_id)))

    @app.post(prefix + "/gateway-onboardings")
    async def begin(body: Begin, request: Request, principal=write_dependency):
        key, trace = context(request, principal)
        if body.place == "STATION":
            state = await invoke(repository.create_for_station, str(body.station_id), body.name,
                                 body.install_position, body.serial_no, key, trace)
            return success(request, state, status_code=201)
        if require_pond_context and body.unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
        if body.unit_id is not None:
            if body.station_id is not None:
                state = await invoke(repository.create_for_pond, str(body.station_id), str(body.unit_id),
                                     body.name, body.install_position, body.serial_no, key, trace)
            else:
                state = await invoke(repository.begin_for_pond, str(body.gateway_id), str(body.unit_id),
                                     body.name, body.install_position, key, trace)
            return success(request, state, status_code=201)
        if body.station_id is not None:
            state = await invoke(
                repository.create,
                str(body.station_id),
                body.name,
                body.install_position,
                body.serial_no,
                key,
                trace,
            )
        else:
            state = await invoke(
                repository.begin, str(body.gateway_id), body.name, body.install_position, key, trace
            )
        return success(request, state, status_code=201)

    @app.post(prefix + "/gateway-onboardings/station-place")
    async def station_place(body: StationPlace, request: Request, principal=write_dependency):
        """要把盒子直接装在这个基地上：返回装盒子用的单元编号，之后和装在塘里走同样的接口。重复调用是同一个。"""
        context(request, principal)
        return success(request, await invoke(repository.place_station, str(body.station_id)))

    @app.post(prefix + "/gateway-onboardings/lookup")
    async def lookup(body: Lookup, request: Request, unit_id: UUID, principal=write_dependency):
        require_role(request, principal)
        if await invoke(repository.lookup_throttled, str(principal.user.user_id)):
            raise api_error(429, "RATE_LIMITED", "查得太频繁了，请过几分钟再试。")
        return success(request, await invoke(
            repository.lookup, str(unit_id), body.uid, str(body.session_id) if body.session_id else None,
            body.existing_identity, str(uuid4())))

    @app.post(prefix + "/gateway-onboardings/{session_id}/restart")
    async def restart(
        session_id: UUID, body: Restart, request: Request, unit_id: UUID, principal=write_dependency,
    ):
        # 不带 initial=true 时入口按“网关与采集配置”判权限，这里只走“加盒子”。
        if request.query_params.get("initial") != "true":
            raise api_error(422, "REQUEST_INVALID", "请从加盒子页面重新开始安装。")
        key, trace = context(request, principal)
        return success(request, await invoke(
            repository.restart, str(session_id), str(unit_id), body.display_name, body.install_position,
            key, trace), status_code=201)

    async def mutation(session_id, body, operation, request, principal):
        key, trace = context(request, principal)
        if request.headers.get("If-Match", "").strip('"') != str(body.expected_version):
            raise api_error(409, "VERSION_CONFLICT", "接入版本不一致，请刷新。")
        value = body.model_dump(mode="json", exclude={"expected_version"})
        if value.get("uname_machine") is None:
            value.pop("uname_machine", None)  # 旧网页不带这一栏，提交内容保持原样
        arguments = (str(session_id), body.expected_version, operation, value, key, trace)
        return await invoke(repository.mutate, *arguments, True) if request.query_params.get("initial") == "true" else await invoke(repository.mutate, *arguments)

    @app.post(prefix + "/gateway-onboardings/{session_id}/probe")
    async def probe(session_id: UUID, body: Probe, request: Request, principal=write_dependency):
        return success(request, await mutation(session_id, body, "probe", request, principal))

    @app.post(prefix + "/gateway-onboardings/{session_id}/prepare")
    async def prepare(session_id: UUID, body: Prepare, request: Request, principal=write_dependency):
        return success(request, await mutation(session_id, body, "prepare", request, principal))

    @app.post(prefix + "/gateway-onboardings/{session_id}/installation-report")
    async def report(session_id: UUID, body: Report, request: Request, principal=write_dependency):
        return success(request, await mutation(session_id, body, "installation-report", request, principal))

    @app.post(prefix + "/gateway-onboardings/{session_id}/cancel")
    async def cancel(session_id: UUID, body: Mutation, request: Request, principal=write_dependency):
        return success(request, await mutation(session_id, body, "cancel", request, principal))

    @app.post(prefix + "/gateway-onboardings/{session_id}/delivery")
    async def delivery(session_id: UUID, body: Delivery, request: Request, principal=write_dependency):
        state = await mutation(session_id, body, "delivery", request, principal)
        if delivery_client is None:
            raise api_error(503, "ONBOARDING_DELIVERY_DISABLED", "私有安装服务尚未配置。")
        payload = await invoke(delivery_client.deliver, str(session_id), body.delivery_token)
        response = success(request, {"session": state, "installation": payload})
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        return response
