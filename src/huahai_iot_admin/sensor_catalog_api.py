"""Opt-in FastAPI routes for organization-scoped sensor template catalog work."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from huahai_iot.sensor_configuration import Template

from .metadata_repository import MetadataRepositoryError
from .sensor_catalog import (
    MANUFACTURER_REQUIRED_TEXT,
    SampleFrame,
    TemplateCatalogError,
    TemplateDraftInput,
    TemplatePublishRequest,
    validate_sample_frame,
)

API_PREFIX = "/api/iot/admin/v1"
TEMPLATE_CATALOG_PATH = API_PREFIX + "/sensor-model-templates"

_SENSITIVE_KEY_PARTS = frozenset(
    {
        "password",
        "password_hash",
        "secret",
        "token",
        "credential",
        "credentials",
        "control_key",
        "private_key",
        "api_key",
    }
)


class TemplateDraftRequest(TemplateDraftInput):
    """HTTP alias retaining the direct draft shape for future UI forms."""


class TemplateDraftUpdateRequest(TemplateDraftInput):
    """Full draft replacement with an optimistic revision precondition."""

    expected_revision: StrictInt = Field(ge=1)


class TemplatePublishRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: StrictInt = Field(ge=1)
    confirmed: StrictBool


class TemplateDiscardRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: StrictInt = Field(ge=1)
    confirmed: StrictBool


def _safe_message(reason_code: str) -> str:
    return {
        "DRAFT_INVALID": "模板草稿内容无效。",
        "DRAFT_STORED_INVALID": "模板草稿存储内容无效。",
        "DRAFT_UNRESOLVED_ISSUES": "模板仍有未解决问题，不能发布。",
        "DRAFT_MANUFACTURER_REQUIRED": MANUFACTURER_REQUIRED_TEXT,
        "DRAFT_EVIDENCE_REQUIRED": "模板发布必须保留来源证据。",
        "DRAFT_SAMPLE_REQUIRED": "模板发布必须提供原始Modbus样例帧。",
        "DRAFT_SAMPLE_BLOCK_MISSING": "每个读取块都必须有可验证的样例帧。",
        "SAMPLE_FRAME_CRC_INVALID": "样例帧CRC校验失败。",
        "SAMPLE_FRAME_HEADER_INVALID": "样例帧功能码或地址无效。",
        "SAMPLE_FRAME_DECODE_INVALID": "样例帧无法按模板解码。",
        "TEMPLATE_INVALID": "模板结构不符合受支持的读取契约。",
        "TEMPLATE_ID_MISMATCH": "模板编号与草稿不一致。",
        "TEMPLATE_SOURCE_MISMATCH": "模板来源与草稿不一致。",
        "TEMPLATE_DRAFT_NOT_PUBLISHABLE": "当前草稿状态不能发布。",
        "TEMPLATE_PUBLISH_SAME_USER_REQUIRED": "只有创建草稿的同一用户可以确认发布。",
        "PUBLISH_CONFIRMATION_REQUIRED": "必须明确确认发布模板。",
        "PUBLISH_REQUEST_INVALID": "模板发布请求无效。",
        "DISCARD_CONFIRMATION_REQUIRED": "必须明确确认丢弃模板草稿。",
        "DRAFT_DISCARD_REQUEST_INVALID": "模板草稿丢弃请求无效。",
        "TEMPLATE_DRAFT_NOT_DISCARDABLE": "当前草稿状态不能丢弃。",
        "TEMPLATE_VERSION_CONFLICT": "模板版本已经存在。",
        "DRAFT_CONTENT_CHANGED": "草稿内容已变化，请重新读取。",
        "TEMPLATE_DRAFT_NOT_EDITABLE": "已发布草稿不可编辑。",
        "DRAFT_IDENTITY_IMMUTABLE": "草稿组织和模板编号不可修改。",
        "DRAFT_EVIDENCE_REMOVAL_FORBIDDEN": "已有来源证据不可删除。",
        "DRAFT_EVIDENCE_MUTATED": "已有来源证据不可修改，请新增证据。",
        "VERSION_CONFLICT": "草稿版本已变化，请刷新后重试。",
        "IDEMPOTENCY_KEY_REQUIRED": "请提供幂等请求编号。",
        "IDEMPOTENCY_KEY_INVALID": "幂等请求编号格式无效。",
        "IDEMPOTENCY_CONFLICT": "幂等请求与已有请求不一致。",
        "ROLE_FORBIDDEN": "探头型号由平台统一发布，请联系平台。",
        "RESOURCE_NOT_FOUND": "资源不存在。",
        "SCOPE_FORBIDDEN": "资源不在当前权限范围内。",
        "ORGANIZATION_ID_INVALID": "组织编号无效。",
    }.get(reason_code, "模板请求无法完成。")


def _redact(value: object) -> object:
    if isinstance(value, Mapping):
        result: dict[object, object] = {}
        for key, item in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if normalized in _SENSITIVE_KEY_PARTS or any(
                part in normalized for part in ("password", "secret", "token", "credential", "private_key")
            ):
                continue
            result[key] = _redact(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _trace_id(request: Request) -> str:
    supplied = getattr(request.state, "trace_id", None)
    try:
        return str(uuid.UUID(str(supplied)))
    except (AttributeError, TypeError, ValueError):
        return str(uuid.uuid4())


def install_sensor_catalog_routes(
    app: FastAPI,
    *,
    repository: Any,
    authenticated_dependency: Any,
    write_dependency: Any,
    api_error: Callable[[int, str, str], Exception],
    success: Callable[..., Any] | None = None,
) -> None:
    """Install catalog routes without changing the main admin app factory."""

    def result(request: Request, value: object, status_code: int = 200) -> Any:
        safe = _redact(value)
        if isinstance(safe, dict) and "candidate" in safe and "sample_frames" in safe:
            preview = []
            try:
                template = Template.model_validate(safe["candidate"])
                for raw_sample in safe["sample_frames"]:
                    sample = SampleFrame.model_validate(raw_sample)
                    try:
                        values = validate_sample_frame(template, sample)
                        preview.append({"sample_id": sample.sample_id, "values": values, "status": "DECODED"})
                    except TemplateCatalogError as error:
                        preview.append(
                            {
                                "sample_id": sample.sample_id,
                                "status": "INVALID",
                                "reason_code": error.reason_code,
                            }
                        )
            except Exception:
                preview = [{"status": "INCOMPLETE", "reason_code": "TEMPLATE_OR_SAMPLE_INCOMPLETE"}]
            safe = {**safe, "sample_preview": preview}
        if success is None:
            return safe
        return success(request, safe, status_code=status_code)

    def fail_domain(error: MetadataRepositoryError) -> None:
        raise api_error(error.status_code, error.reason_code, _safe_message(error.reason_code)) from error

    def fail_catalog(error: TemplateCatalogError) -> None:
        conflict_reasons = {
            "VERSION_CONFLICT",
            "IDEMPOTENCY_CONFLICT",
            "TEMPLATE_VERSION_CONFLICT",
            "TEMPLATE_DRAFT_NOT_PUBLISHABLE",
            "TEMPLATE_PUBLISH_SAME_USER_REQUIRED",
            "TEMPLATE_DRAFT_NOT_DISCARDABLE",
        }
        status_code = 409 if error.reason_code in conflict_reasons else 422
        raise api_error(status_code, error.reason_code, _safe_message(error.reason_code)) from error

    async def invoke(method: Callable[..., Any], *args: object, **kwargs: object) -> object:
        try:
            value = await asyncio.to_thread(method, *args, **kwargs)
            if inspect.isawaitable(value):
                return await value
            return value
        except MetadataRepositoryError as error:
            fail_domain(error)
        except TemplateCatalogError as error:
            fail_catalog(error)
        except ValueError as error:
            raise api_error(422, "TEMPLATE_REQUEST_INVALID", "模板请求无效。") from error
        except Exception as error:
            raise api_error(500, "INTERNAL_ERROR", "模板请求无法完成。") from error
        raise AssertionError("unreachable")

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key")
        if value is None or not value.strip():
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", _safe_message("IDEMPOTENCY_KEY_REQUIRED"))
        value = value.strip()
        if len(value) > 256 or any(ord(character) < 33 or ord(character) > 126 for character in value):
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", _safe_message("IDEMPOTENCY_KEY_INVALID"))
        return value

    def actor_id(principal: object) -> str | None:
        user = getattr(principal, "user", None)
        value = getattr(user, "user_id", None)
        return str(value) if value is not None else None

    @app.get(TEMPLATE_CATALOG_PATH)
    async def list_templates(
        request: Request,
        organization_id: UUID | None = None,
        summary: bool = False,
        principal=authenticated_dependency,
    ):
        del principal
        if summary:
            if organization_id is None:
                raise api_error(422, "ORGANIZATION_ID_INVALID", "请选择要查看型号的公司。")
            value = await invoke(repository.list_summary, organization_id)
        else:
            value = await invoke(
                repository.list_templates,
                str(organization_id) if organization_id is not None else None,
            )
        return result(request, value)

    @app.get(TEMPLATE_CATALOG_PATH + "/drafts/{draft_id}")
    async def get_draft(
        draft_id: UUID,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(repository.get_draft, str(draft_id))
        return result(request, value)

    @app.patch(TEMPLATE_CATALOG_PATH + "/drafts/{draft_id}")
    async def update_draft(
        draft_id: UUID,
        payload: TemplateDraftUpdateRequest,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.update_draft,
            str(draft_id),
            payload,
            expected_revision=payload.expected_revision,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value)

    @app.get(TEMPLATE_CATALOG_PATH + "/{template_id}/versions/{version}")
    async def get_template(
        template_id: str,
        version: int,
        request: Request,
        organization_id: UUID,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(
            repository.get_template,
            template_id,
            version,
            organization_id=str(organization_id),
        )
        return result(request, value)

    @app.post(TEMPLATE_CATALOG_PATH + "/drafts", status_code=201)
    async def create_draft(
        payload: TemplateDraftRequest,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.create_draft,
            payload,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value, status_code=201)

    @app.post(TEMPLATE_CATALOG_PATH + "/drafts/{draft_id}/publish")
    async def publish_draft(
        draft_id: UUID,
        payload: TemplatePublishRequestBody,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.publish_draft,
            str(draft_id),
            expected_revision=payload.expected_revision,
            confirmed=payload.confirmed,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value)

    @app.post(TEMPLATE_CATALOG_PATH + "/drafts/{draft_id}/discard")
    async def discard_draft(
        draft_id: UUID,
        payload: TemplateDiscardRequestBody,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.discard_draft,
            str(draft_id),
            expected_revision=payload.expected_revision,
            confirmed=payload.confirmed,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value)


__all__ = [
    "API_PREFIX",
    "TEMPLATE_CATALOG_PATH",
    "TemplateDraftRequest",
    "TemplateDraftUpdateRequest",
    "TemplatePublishRequest",
    "TemplatePublishRequestBody",
    "TemplateDiscardRequestBody",
    "install_sensor_catalog_routes",
]
