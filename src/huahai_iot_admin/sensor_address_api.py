"""Fixed-profile, auditable admin endpoint for physically isolated probes."""

from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from huahai_iot.sensor_address_maintenance import PROFILES

from .metadata_repository import MetadataRepositoryError


class AddressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    bus_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    profile_id: str
    old_address: StrictInt = Field(ge=1, le=247)
    new_address: StrictInt = Field(ge=1, le=247)
    isolation_confirmed: StrictBool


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
