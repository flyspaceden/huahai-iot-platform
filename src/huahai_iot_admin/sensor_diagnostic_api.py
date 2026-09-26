"""Authenticated, scoped HTTP entry for one bounded read-only field probe."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from huahai_iot.sensor_configuration import Template

from .metadata_repository import MetadataRepositoryError
from .sensor_catalog import SampleFrame, validate_sample_frame


class DiagnosticCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    bus_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    address: StrictInt = Field(ge=1, le=247)
    function: StrictInt = Field(ge=3, le=4)
    start: StrictInt = Field(ge=0, le=65535)
    count: StrictInt = Field(ge=1, le=16)


class DiagnosticPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    candidate: dict[str, object]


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

    @app.post(path + "/{request_id}/preview")
    async def preview(
        request: Request, gateway_id: UUID, request_id: UUID,
        body: DiagnosticPreview, principal=write_dependency,
    ):
        job = await call(repository.get, str(gateway_id), str(request_id))
        if job.get("status") != "OK" or not job.get("raw_frame_hex"):
            raise api_error(409, "DIAGNOSTIC_RESULT_NOT_READY", "现场报文尚未通过校验。")
        try:
            if len(json.dumps(body.candidate, ensure_ascii=True).encode("ascii")) > 32768:
                raise ValueError("candidate too large")
            template = Template.model_validate(body.candidate)
            block = next(item for item in template.blocks if item.block_id == body.block_id)
            if (block.function, block.start, block.count) != (
                job["function"], job["start"], job["count"]
            ):
                raise ValueError("candidate read does not match field probe")
            sample = SampleFrame(
                sample_id="live-preview", block_id=body.block_id,
                raw_hex=job["raw_frame_hex"], address=job["address"],
            )
            values = validate_sample_frame(template, sample)
        except (ValueError, StopIteration, TypeError, KeyError) as error:
            raise api_error(422, "DIAGNOSTIC_PREVIEW_INVALID", "请核对模板字段与本次试读参数。") from error
        return success(request, {
            "request_id": str(request_id), "values": values,
            "raw_frame_hex": job["raw_frame_hex"],
            "observed_at_ms": job["observed_at_ms"],
        })
