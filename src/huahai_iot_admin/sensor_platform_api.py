"""探头型号的平台名单和“请平台加上”登记（迁移 139）。

- GET|POST /device-platform/sensor-models                        平台名单；把某公司已发布的一版放进来
- PATCH    /device-platform/sensor-models/{template_id}/{version} 改五项：显示名、用在哪、出厂地址、
                                                                 改地址型号、是否列出
- GET      /device-platform/sensor-model-requests?status=         全部公司的登记
- PATCH    /device-platform/sensor-model-requests/{request_id}    处理登记
- GET|POST /sensor-model-requests                                 公司看自己的登记、提登记

/device-platform 下只平台超管能用：这里先判一次，数据库函数再判一次。公司范围由数据库函数判。
写接口要求 CSRF + Idempotency-Key。
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Path, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from starlette.concurrency import run_in_threadpool

from huahai_iot.sensor_configuration import MAX_BIGINT

from .insurer_admin import platform_write_helpers
from .metadata_repository import MetadataRepositoryError
from .sensor_catalog import MANUFACTURER_REQUIRED_TEXT, manufacturer_missing

PREFIX = "/api/iot/admin/v1"
MODELS = PREFIX + "/device-platform/sensor-models"
PLATFORM_REQUESTS = PREFIX + "/device-platform/sensor-model-requests"
COMPANY_REQUESTS = PREFIX + "/sensor-model-requests"
PLATFORM_ACTION = "surface.backend.access"

TemplateId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
Version = Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
DisplayName = Annotated[str, Field(min_length=1, max_length=64)]
UseKind = Literal["WATER", "SOIL", "WEATHER"]
FactoryAddress = Annotated[StrictInt, Field(ge=1, le=247)]
AddressProfile = Literal["LD758C_ID_0064_V1", "LD764C_ID_0064_V2", "SOIL5_ID_07D0_V1", "HK_TH_ID_000A_V1"]

_MESSAGES = {
    "ROLE_FORBIDDEN": "只有平台人员能管理探头型号。",
    "VALIDATION_FAILED": "填写的内容不对，请核对后重试。",
    "RESOURCE_NOT_FOUND": "没有找到，或当前无权查看。",
    "TEMPLATE_PLATFORM_CONFLICT": "平台名单里已有编号相同、内容不同的型号。",
    "TEMPLATE_VERSION_CONFLICT": "这个型号已经在平台名单里。",
    "VERSION_CONFLICT": "内容已被别人修改，请刷新后再试。",
    "STATE_TRANSITION_INVALID": "这条登记已经处理过了，请刷新。",
    "IDEMPOTENCY_KEY_REUSED": "请求已失效，请刷新后重试。",
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": "上一次提交仍在处理，请稍后重试。",
    "SERIALIZATION_CONFLICT": "同时有其他修改，请稍后重试。",
}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PlatformModelPut(_Body):
    organization_id: UUID
    template_id: TemplateId
    version: Version
    display_name: DisplayName
    use_kind: UseKind
    factory_address: FactoryAddress | None = None
    address_profile: AddressProfile | None = None
    # 这版发布时没填厂家的才用得上
    manufacturer: str = Field(default="", max_length=128)


class PlatformModelEdit(_Body):
    """只带要改的项；出厂地址、改地址型号带 null 就是清空。"""

    version_lock: Version
    display_name: DisplayName | None = None
    use_kind: UseKind | None = None
    factory_address: FactoryAddress | None = None
    address_profile: AddressProfile | None = None
    status: Literal["LISTED", "HIDDEN"] | None = None

    @model_validator(mode="after")
    def check_patch(self):
        sent = self.model_fields_set - {"version_lock"}
        required = sent & {"display_name", "use_kind", "status"}
        if not sent or any(getattr(self, key) is None for key in required):
            raise ValueError("没有要改的内容，或必填项是空的")
        return self


class ModelRequestCreate(_Body):
    organization_id: UUID
    manufacturer: str = Field(default="", max_length=128)
    model_name: str = Field(min_length=1, max_length=128)
    note: str = Field(default="", max_length=500)


class ModelRequestHandle(_Body):
    status: Literal["DONE", "REJECTED"]
    template_id: TemplateId | None = None
    template_version: Version | None = None

    @model_validator(mode="after")
    def check_template(self):
        given = (self.template_id is not None, self.template_version is not None)
        if given != ((self.status == "DONE"),) * 2:
            raise ValueError("处理完要带对应的型号，拒绝时不带")
        return self


def install_sensor_platform_routes(
    app,
    *,
    repository,
    clock,
    authenticated_dependency,
    write_dependency,
    platform_write_dependency,
    success,
    api_error,
    record_event,
) -> None:
    require_platform, _, command_value = platform_write_helpers(
        clock=clock, api_error=api_error, record_event=record_event
    )

    async def rpc(action, statement, params=(), *, organization_id=None, write=False):
        try:
            return await run_in_threadpool(
                repository._protected_rpc,
                action,
                statement,
                params,
                organization_id=organization_id,
                write=write,
            )
        except MetadataRepositoryError as error:
            message = _MESSAGES.get(error.reason_code, "请求未完成，请刷新后重试。")
            raise api_error(error.status_code, error.reason_code, message) from error

    @app.get(MODELS)
    async def list_platform_models(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "sensor.model.platform.list")
        return success(
            request, await rpc(PLATFORM_ACTION, "SELECT admin_rpc.sensor_template_platform_list()")
        )

    @app.post(MODELS, status_code=201)
    async def put_platform_model(
        request: Request, body: PlatformModelPut, principal=platform_write_dependency
    ):
        target = f"{body.template_id}:{body.version}"
        command = command_value(request, principal, "sensor.model.platform.put", target)
        # 在用的旧版厂家没填：当场填进名单，公司已发布的那版不动
        source = await rpc(
            "sensor.read",
            "SELECT admin_rpc.sensor_template_version_get(%s::uuid,%s::text,%s::bigint)",
            (str(body.organization_id), body.template_id, body.version),
            organization_id=str(body.organization_id),
        )
        if manufacturer_missing(source["manufacturer"]) and manufacturer_missing(body.manufacturer):
            raise api_error(422, "MANUFACTURER_REQUIRED", MANUFACTURER_REQUIRED_TEXT)
        meta = body.model_dump(include={"display_name", "use_kind", "factory_address", "address_profile"})
        value = await rpc(
            PLATFORM_ACTION,
            "SELECT admin_rpc.sensor_template_platform_put(%s::uuid,%s,%s::bigint,%s,%s::jsonb,%s::jsonb)",
            (
                str(body.organization_id), body.template_id, body.version, body.manufacturer,
                Jsonb(meta), Jsonb(command),
            ),
            write=True,
        )
        return success(request, value, status_code=201)

    @app.patch(MODELS + "/{template_id}/{version}")
    async def edit_platform_model(
        request: Request,
        template_id: TemplateId,
        version: Annotated[int, Path(ge=1, le=MAX_BIGINT)],
        body: PlatformModelEdit,
        principal=platform_write_dependency,
    ):
        command = command_value(request, principal, "sensor.model.platform.edit", f"{template_id}:{version}")
        patch = body.model_dump(include=body.model_fields_set - {"version_lock"})
        value = await rpc(
            PLATFORM_ACTION,
            "SELECT admin_rpc.sensor_template_platform_edit(%s,%s::bigint,%s::jsonb,%s::bigint,%s::jsonb)",
            (template_id, version, Jsonb(patch), body.version_lock, Jsonb(command)),
            write=True,
        )
        return success(request, value)

    @app.get(PLATFORM_REQUESTS)
    async def list_model_requests(
        request: Request,
        status: Literal["OPEN", "DONE", "REJECTED"] | None = None,
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "sensor.model.request.list")
        value = await rpc(PLATFORM_ACTION, "SELECT admin_rpc.sensor_model_request_list(%s)", (status,))
        return success(request, value)

    @app.patch(PLATFORM_REQUESTS + "/{request_id}")
    async def handle_model_request(
        request: Request, request_id: UUID, body: ModelRequestHandle, principal=platform_write_dependency
    ):
        command = command_value(request, principal, "sensor.model.request.handle", str(request_id))
        value = await rpc(
            PLATFORM_ACTION,
            "SELECT admin_rpc.sensor_model_request_handle(%s::uuid,%s,%s,%s::bigint,%s::jsonb)",
            (str(request_id), body.status, body.template_id, body.template_version, Jsonb(command)),
            write=True,
        )
        return success(request, value)

    @app.get(COMPANY_REQUESTS)
    async def list_company_model_requests(
        request: Request, organization_id: UUID, principal=authenticated_dependency
    ):
        del principal
        org = str(organization_id)
        value = await rpc(
            "sensor.read",
            "SELECT admin_rpc.sensor_model_request_list_company(%s::uuid)",
            (org,),
            organization_id=org,
        )
        return success(request, value)

    @app.post(COMPANY_REQUESTS, status_code=201)
    async def create_model_request(request: Request, body: ModelRequestCreate, principal=write_dependency):
        org = str(body.organization_id)
        command = command_value(request, principal, "sensor.model.request.create", org)
        value = await rpc(
            "sensor.create",
            "SELECT admin_rpc.sensor_model_request_create(%s::uuid,%s,%s,%s,%s::jsonb)",
            (org, body.manufacturer, body.model_name, body.note, Jsonb(command)),
            organization_id=org,
            write=True,
        )
        return success(request, value, status_code=201)
