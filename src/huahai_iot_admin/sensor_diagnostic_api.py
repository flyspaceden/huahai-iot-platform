"""Authenticated, scoped HTTP entry for one bounded read-only field probe."""

from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .metadata_repository import MetadataRepositoryError


class DiagnosticCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    bus_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    address: StrictInt = Field(ge=1, le=247)
    function: StrictInt = Field(ge=3, le=4)
    start: StrictInt = Field(ge=0, le=65535)
    count: StrictInt = Field(ge=1, le=16)


def install_sensor_diagnostic_routes(
    app, *, repository, authenticated_dependency, write_dependency, api_error, success
):
    path = "/api/iot/admin/v1/gateways/{gateway_id}/diagnostic-reads"

    async def call(method, *args):
        try:
            return await asyncio.to_thread(method, *args)
        except MetadataRepositoryError as error:
            raise api_error(
                error.status_code, error.reason_code, "试读未完成，请核对盒子状态或权限。"
            ) from error

    @app.post(path)
    async def create(request: Request, gateway_id: UUID, body: DiagnosticCreate, principal=write_dependency):
        if body.function not in (3, 4) or body.start + body.count > 65536:
            raise api_error(422, "DIAGNOSTIC_REQUEST_INVALID", "试读参数无效。")
        return success(request, await call(
            repository.create, str(gateway_id), str(body.request_id), body.bus_id,
            body.address, body.function, body.start, body.count,
        ))

    @app.get(path + "/{request_id}")
    async def get(request: Request, gateway_id: UUID, request_id: UUID, principal=authenticated_dependency):
        return success(request, await call(repository.get, str(gateway_id), str(request_id)))
