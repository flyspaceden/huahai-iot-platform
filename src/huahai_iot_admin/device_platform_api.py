"""平台运维的“程序版本”和“接入排查”（迁移 141）。

- GET  /device-platform/gateway-versions                     每种型号谁没升级
- GET  /device-platform/gateways?q=&problem=&cursor=         查盒子；不填 q 时只列没装完的和离线的
- POST /device-platform/gateways/{gateway_id}/actions        八种操作，一律调用现有的数据库函数

只平台超管能用：这里先判一次，数据库函数再判一次。写接口要求 CSRF + Idempotency-Key。
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from starlette.concurrency import run_in_threadpool

from huahai_iot.sensor_configuration import MAX_BIGINT
from huahai_iot_farm.device_state import DELAYED_AFTER, OFFLINE_AFTER

from .insurer_admin import platform_write_helpers
from .metadata_repository import MetadataRepositoryError

PREFIX = "/api/iot/admin/v1/device-platform"
ROUTE_KEY = "device.platform.action"
HARDWARE_UID = re.compile(r"[0-9a-f]{12,64}")

# 每种操作用哪个已有权限；数据库函数按同一张表再判
CAPABILITIES = {
    "RESTART_INSTALL": "gateway.create",
    "REISSUE": "gateway.update",
    "REVOKE": "gateway.update",
    "CANCEL_REQUEST": "gateway.update",
    "QUARANTINE": "gateway.quarantine",
    "RELEASE": "gateway.activate",
    "APPROVE": "gateway.activate",
    "RETIRE_LEGACY": "sensor.transition",
}

_MESSAGES = {
    "ROLE_FORBIDDEN": "只有平台人员能用。",
    "VALIDATION_FAILED": "填写的内容不对，请核对后重试。",
    "CURSOR_INVALID": "名单已变化，请从第一页重新看。",
    "RESOURCE_NOT_FOUND": "没有找到，或当前无权查看。",
    "VERSION_CONFLICT": "内容已被别人修改，请刷新后再试。",
    "DEVICE_OFFLINE": "盒子离线，要到现场插电脑处理。",
    "STATE_TRANSITION_INVALID": "这台盒子现在不能做这个操作，请刷新。",
    "GATEWAY_ACTIVE_SENSORS_PRESENT": "请先停用旧登记，再停用这台盒子。",
    "ONBOARDING_ALREADY_STARTED": "这台盒子正在安装，或上一次还没收尾，请稍后再试。",
    "MQTT_REQUEST_PENDING": "这台盒子已有一条申请在处理，请先处理那条。",
    "MQTT_ACTION_UNAVAILABLE": "这条申请已经处理过了，请刷新。",
    "IDEMPOTENCY_KEY_REUSED": "请求已失效，请刷新后重试。",
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": "上一次提交仍在处理，请稍后重试。",
    "SERIALIZATION_CONFLICT": "同时有其他修改，请稍后重试。",
}


class GatewayAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal[
        "RESTART_INSTALL",
        "REISSUE",
        "QUARANTINE",
        "RELEASE",
        "REVOKE",
        "APPROVE",
        "CANCEL_REQUEST",
        "RETIRE_LEGACY",
    ]
    # 处理申请时是那条申请的 version，其余是盒子那一行的 version
    version: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
    reason: str = Field(min_length=1, max_length=500)
    request_id: UUID | None = None

    @model_validator(mode="after")
    def check_request(self):
        if (self.request_id is not None) != (self.action in {"APPROVE", "CANCEL_REQUEST"}):
            raise ValueError("审批和取消要带申请编号，其他操作不带")
        return self


def install_device_platform_routes(
    app,
    *,
    repository,
    clock,
    authenticated_dependency,
    write_dependency,
    success,
    api_error,
    record_event,
) -> None:
    require_platform, _, command_value = platform_write_helpers(
        clock=clock, api_error=api_error, record_event=record_event
    )

    def call(action, statement, params, write):
        for attempt in range(5):
            try:
                return repository._protected_rpc(action, statement, params, write=write)
            except MetadataRepositoryError as error:
                # 这两种错误整笔已回滚，用同一编号换新事务重做；业务拒绝不重试
                state = getattr(error.__cause__, "sqlstate", None)
                if not write or state not in {"40001", "40P01"} or attempt == 4:
                    raise
                time.sleep(0.01 * 2**attempt)

    async def rpc(action, statement, params=(), *, write=False):
        try:
            return await run_in_threadpool(call, action, statement, params, write)
        except MetadataRepositoryError as error:
            message = _MESSAGES.get(error.reason_code, "请求未完成，请刷新后重试。")
            raise api_error(error.status_code, error.reason_code, message) from error

    @app.get(PREFIX + "/gateway-versions")
    async def list_gateway_versions(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "device.platform.versions")
        return success(request, await rpc("gateway.read", "SELECT admin_rpc.platform_gateway_versions()"))

    @app.get(PREFIX + "/gateways")
    async def search_gateways(
        request: Request,
        q: Annotated[str, Query(max_length=200)] = "",
        problem: bool | None = None,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "device.platform.search")
        q = q.strip()
        uid = q.lower()
        # 整串硬件编号平台只存摘要，所以只能整串查
        digest = hashlib.sha256(uid.encode()).hexdigest() if HARDWARE_UID.fullmatch(uid) else None
        value = await rpc(
            "gateway.read",
            "SELECT admin_rpc.platform_gateway_search(%s,%s,%s,%s,%s,%s::uuid,%s)",
            (
                q or None,
                digest,
                not q if problem is None else problem,
                OFFLINE_AFTER,
                DELAYED_AFTER,
                cursor and str(cursor),
                limit,
            ),
        )
        return success(request, value)

    @app.post(PREFIX + "/gateways/{gateway_id}/actions")
    async def act_on_gateway(
        request: Request, gateway_id: UUID, body: GatewayAction, principal=write_dependency
    ):
        require_platform(request, principal, ROUTE_KEY)
        value = await rpc(
            CAPABILITIES[body.action],
            "SELECT admin_rpc.platform_gateway_action(%s::uuid,%s,%s::uuid,%s,%s,%s,%s,%s)",
            (
                str(gateway_id),
                body.action,
                body.request_id and str(body.request_id),
                body.reason,
                body.version,
                OFFLINE_AFTER,
                DELAYED_AFTER,
                Jsonb(command_value(request, principal, ROUTE_KEY, str(gateway_id))),
            ),
            write=True,
        )
        return success(request, value)
