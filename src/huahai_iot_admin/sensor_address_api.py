"""Fixed-profile, auditable admin endpoint for physically isolated probes."""

from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from huahai_iot.sensor_address_maintenance import PROFILES
from huahai_iot.sensor_configuration import ConfigurationError

from .box_change_repository import BoxChangeRepository
from .metadata_repository import MetadataRepositoryError

_CHANGED = "盒子现在的设置和改地址时对不上，请重新改地址。"
APPLY_TEXT = {
    "RESOURCE_NOT_FOUND": "没有找到这只探头或这次改地址的记录。",
    "ADDRESS_CHANGE_NOT_VERIFIED": "还没核实探头地址已经改好，不能存设置。",
    "ADDRESS_DEVICE_CHANGED": _CHANGED,
    "ADDRESS_CHANGE_SUPERSEDED": "后来又改过这两个地址，请重新改地址。",
    "ADDRESS_CONFIRM_REQUIRED": "盒子的设置后来变过，请先在新地址试读，读到后再存。",
    "MODBUS_ADDRESS_CONFLICT": "这一路上已经有这个地址的探头。",
    **dict.fromkeys(
        ("ROLE_FORBIDDEN", "FUNCTION_FORBIDDEN", "SCOPE_FORBIDDEN"), "没有权限存盒子设置，请联系公司负责人。"
    ),
    **dict.fromkeys(
        ("CONFIG_VERSION_CONFLICT", "SERIALIZATION_CONFLICT", "BOX_CHANGE_MISMATCH"), "盒子正忙，请再存一次。"
    ),
}


class AddressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    bus_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    profile_id: str
    old_address: StrictInt = Field(ge=1, le=247)
    new_address: StrictInt = Field(ge=1, le=247)
    isolation_confirmed: StrictBool


class AddressApply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    physical_asset_id: UUID
    confirmed: StrictBool


class AddressReconcile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    old_probe_id: UUID
    new_probe_id: UUID
    isolation_confirmed: StrictBool


def install_sensor_address_routes(
    app, *, repository, authenticated_dependency, write_dependency, api_error, success
):
    path = "/api/iot/admin/v1/gateways/{gateway_id}/address-changes"

    async def call(method, *args):
        try:
            return await asyncio.to_thread(method, *args)
        except MetadataRepositoryError as error:
            raise api_error(
                error.status_code, error.reason_code, "改址未完成，请核对独立接线及盒子状态。"
            ) from error

    @app.post(path)
    async def create(request: Request, gateway_id: UUID, body: AddressCreate, principal=write_dependency):
        if (
            body.profile_id not in PROFILES
            or body.old_address == body.new_address
            or body.isolation_confirmed is not True
        ):
            raise api_error(422, "ADDRESS_REQUEST_INVALID", "请选择受支持型号，并确认只接入目标探头。")
        return success(
            request,
            await call(
                repository.create,
                str(gateway_id),
                str(body.request_id),
                body.bus_id,
                body.profile_id,
                body.old_address,
                body.new_address,
                True,
            ),
        )

    @app.get(path + "/{request_id}")
    async def get(request: Request, gateway_id: UUID, request_id: UUID, principal=authenticated_dependency):
        return success(request, await call(repository.get, str(gateway_id), str(request_id)))

    @app.get(path)
    async def latest(request: Request, gateway_id: UUID, principal=authenticated_dependency):
        return success(request, await call(repository.latest, str(gateway_id)))

    @app.post(path + "/{request_id}/reconcile")
    async def reconcile(
        request: Request, gateway_id: UUID, request_id: UUID,
        body: AddressReconcile, principal=write_dependency,
    ):
        if body.old_probe_id == body.new_probe_id or body.isolation_confirmed is not True:
            raise api_error(422, "ADDRESS_RECONCILE_INVALID", "请先在独立接线下完成旧、新地址两次只读核对。")
        return success(request, await call(
            repository.reconcile, str(gateway_id), str(request_id),
            str(body.old_probe_id), str(body.new_probe_id), True,
        ))

    # 改地址写成以后把新地址存进设置；路径参数沿用 request_id，塘口核对按这条记录认盒子
    @app.post(path + "/{request_id}/apply")
    async def apply(
        request: Request, gateway_id: UUID, request_id: UUID, unit_id: UUID,
        body: AddressApply, principal=write_dependency,
    ):
        boxes = BoxChangeRepository(repository.repository)
        for last in (False, False, True):
            try:
                return success(request, await asyncio.to_thread(
                    boxes.apply_address, gateway_id, unit_id, request_id, body.physical_asset_id, body.confirmed,
                ))
            except (MetadataRepositoryError, ConfigurationError) as error:
                code = error.reason_code
                if not last and code in {"CONFIG_VERSION_CONFLICT", "SERIALIZATION_CONFLICT"}:
                    continue
                raise api_error(
                    getattr(error, "status_code", 409), code, APPLY_TEXT.get(code, "盒子设置没存上，请再存一次。")
                ) from error
