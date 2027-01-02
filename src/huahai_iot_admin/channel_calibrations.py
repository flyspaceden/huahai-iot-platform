"""当前通道的校准登记。有功能权限和塘范围即可生效，原记录追加保留。"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import Request, Response
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .metadata_repository import MetadataRepositoryError
from .pond_request_context import current_pond_request
from .security import canonical_json_hash
from .sensor_documents import DocumentUploadRequest, validate_upload

PREFIX = "/api/iot/admin/v1/gateways/{gateway_id}/channel-calibrations/{channel_id}"


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=8, max_length=12_000_000)


class Calibration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_version: int = Field(ge=0, strict=True)
    binding_revision: int = Field(ge=1, strict=True)
    binding: dict
    source_type: Literal["FACTORY", "FIELD", "LAB"]
    outcome: Literal["PASS", "FAIL"]
    performed_by: str = Field(min_length=1, max_length=256)
    performed_at: AwareDatetime
    due_at: AwareDatetime | None = None
    notes: str = Field(min_length=1, max_length=2000)
    evidence_file: Evidence | None = None

    @model_validator(mode="after")
    def actual_dates(self):
        if self.performed_at > datetime.now(UTC):
            raise ValueError("校准时间不能晚于当前时间")
        if self.due_at is not None and self.due_at <= self.performed_at:
            raise ValueError("有效期须晚于校准时间")
        return self


def install_channel_calibration_routes(app, *, repo, authenticated_dependency, write_dependency, success, api_error):
    def call(action, statement, values, *, write=False):
        try:
            return repo._protected_rpc(action, statement, values, write=write)
        except MetadataRepositoryError as error:
            message = {
                "CALIBRATION_BINDING_CHANGED": "探头归属或采集配置已变化，请重新读取。",
                "VERSION_CONFLICT": "校准记录已有更新，请核对最新记录后再保存。",
                "IDEMPOTENCY_KEY_REUSED": "本次保存的内容已变化，请核对原结果。",
                "RESOURCE_NOT_FOUND": "当前塘口或地块无法访问这只探头。",
            }.get(error.reason_code, "暂时无法处理校准资料，请重新读取后核对。")
            raise api_error(error.status_code, error.reason_code, message) from error

    def scope():
        pond = current_pond_request.get()
        if pond is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
        return pond

    @app.get("/api/iot/admin/v1/gateways/{gateway_id}/channel-calibrations")
    def summary(gateway_id: UUID, request: Request, _principal=authenticated_dependency):
        pond = scope()
        return success(request, call("sensor.read", "SELECT admin_rpc.channel_calibration_list(%s,%s)",
                                     (gateway_id, pond.unit_id)))

    @app.get(PREFIX)
    def get(gateway_id: UUID, channel_id: str, request: Request, editing: bool = False, _principal=authenticated_dependency):
        pond = scope()
        return success(request, call(
            "sensor.channel.calibrate" if editing else "sensor.read",
            "SELECT admin_rpc.channel_calibration_get(%s,%s,%s,%s)",
            (gateway_id, pond.unit_id, channel_id, editing),
        ))

    @app.post(PREFIX)
    def save(gateway_id: UUID, channel_id: str, request: Request, body: Calibration, _principal=write_dependency):
        pond = scope()
        key = request.headers.get("Idempotency-Key", "")
        if not 1 <= len(key) <= 256 or not key.isascii() or not key.isprintable():
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "请求已失效，请刷新后重试。")
        context = call("sensor.channel.calibrate", "SELECT admin_rpc.channel_calibration_get(%s,%s,%s,true)",
                       (gateway_id, pond.unit_id, channel_id))
        evidence = None
        if body.evidence_file is not None:
            try:
                evidence = validate_upload(DocumentUploadRequest(
                    organization_id=context["organization_id"], template_id="calibration",
                    **body.evidence_file.model_dump(),
                ))
                if evidence.media_type not in {"image/png", "image/jpeg", "application/pdf"}:
                    raise ValueError("unsupported original")
            except ValueError as error:
                raise api_error(422, "CALIBRATION_EVIDENCE_INVALID", "请提供不超过8兆字节的 PDF、PNG 或 JPG 原件。") from error
        payload = body.model_dump(mode="json", exclude={"evidence_file"})
        identity = {**payload, "gateway_id": str(gateway_id), "unit_id": pond.unit_id, "channel_id": channel_id,
                    "evidence_hash": evidence.sha256 if evidence else None,
                    "filename": evidence.request.filename if evidence else None}
        value = call("sensor.channel.calibrate", "SELECT admin_rpc.channel_calibration_save(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (gateway_id, pond.unit_id, channel_id, Jsonb(payload), hashlib.sha256(key.encode()).hexdigest(),
             canonical_json_hash(identity), uuid4(), evidence.request.filename if evidence else None,
             evidence.media_type if evidence else None, evidence.content if evidence else None), write=True)
        return success(request, value, status_code=201)

    @app.get(PREFIX + "/{calibration_id}/evidence")
    def original(gateway_id: UUID, channel_id: str, calibration_id: UUID, editing: bool = False, _principal=authenticated_dependency):
        pond = scope()
        value = call("sensor.channel.calibrate" if editing else "sensor.read", "SELECT admin_rpc.channel_calibration_evidence(%s,%s,%s,%s,%s)",
                     (gateway_id, pond.unit_id, channel_id, calibration_id, editing))
        return Response(base64.b64decode(value["content_base64"]), media_type=value["media_type"],
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Content-Disposition": "attachment; filename*=UTF-8''" + quote(value["filename"])})
