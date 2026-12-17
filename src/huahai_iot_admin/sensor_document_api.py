"""Opt-in FastAPI boundary for bounded source documents and queued extraction."""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .metadata_repository import MetadataRepositoryError
from .sensor_documents import (
    BatchExtractionRequest,
    DocumentBatchUploadRequest,
    DocumentExtractionProvider,
    DocumentUploadRequest,
    ExtractionRequest,
    SensorDocumentError,
)

API_PREFIX = "/api/iot/admin/v1"
DOCUMENTS_PATH = API_PREFIX + "/sensor-documents"
BATCHES_PATH = API_PREFIX + "/sensor-document-batches"
EXTRACTIONS_PATH = API_PREFIX + "/sensor-document-extractions"


class DocumentUploadBody(DocumentUploadRequest):
    """Direct upload body; raw bytes remain base64 only at the HTTP boundary."""


class DocumentBatchUploadBody(DocumentBatchUploadRequest):
    """Direct bounded multi-page image upload body."""


class ExtractionRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_document_revision: StrictInt = Field(ge=1)


class BatchExtractionRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_batch_revision: StrictInt = Field(ge=1)


def _safe_message(reason_code: str) -> str:
    return {
        "DOCUMENT_REQUEST_INVALID": "文档上传请求无效。",
        "DOCUMENT_BASE64_INVALID": "文档编码无效。",
        "DOCUMENT_SIZE_INVALID": "文档大小超过8MiB限制。",
        "DOCUMENT_SIGNATURE_INVALID": "文档内容签名与声明不一致。",
        "DOCUMENT_EXTENSION_SIGNATURE_MISMATCH": "文件扩展名与内容签名不一致。",
        "DOCUMENT_MEDIA_TYPE_SIGNATURE_MISMATCH": "文档类型与内容签名不一致。",
        "DOCUMENT_STATE_INVALID": "文档状态不符合当前安全边界。",
        "DOCUMENT_PARSER_UNSUPPORTED": "当前文档格式暂未配置安全解析器。",
        "LOCAL_PARSER_UNAVAILABLE": "服务器尚未安装本地PDF解析组件；不需要API Key。",
        "LOCAL_DOCUMENT_NO_TEXT": "未提取到文字，可能是扫描版文档；未调用OCR或模型。",
        "LOCAL_PARSER_TIMEOUT": "本地解析超时，未调用模型；请缩小文件或分段上传。",
        "LOCAL_PARSER_BUSY": "本地解析任务繁忙，请稍后重试。",
        "LOCAL_DOCUMENT_UNSUPPORTED": "本地解析仅支持PDF和DOCX；图片请使用模型识别。",
        "LOCAL_DOCUMENT_PARSE_FAILED": "本地解析未完成，请核对文件是否损坏或过于复杂。",
        "LOCAL_DOCUMENT_LIMIT": "页码超出允许范围；单次最多预览第1至64页。",
        "EXTRACTION_REQUEST_INVALID": "抽取请求无效。",
        "AI_NOT_CONFIGURED": "尚未配置受控文档抽取服务；可继续手工建立模板草稿。",
        "DOCUMENT_ID_INVALID": "文档编号无效。",
        "EXTRACTION_JOB_ID_INVALID": "抽取任务编号无效。",
        "EXTRACTION_JOB_STATE_CONFLICT": "抽取任务状态已变化，请刷新后重试。",
        "EXTRACTION_DRAFT_INVALID": "抽取结果未形成可审核草稿。",
        "EXTRACTION_DRAFT_PROVENANCE_INVALID": "抽取草稿缺少服务器文档证据。",
        "EXTRACTION_PROVIDER_FAILED": "文档抽取失败，任务将按策略重试。",
        "AI_PROVIDER_RESULT_UNCERTAIN": "抽取结果不确定，为避免重复计费未自动重试；请人工确认后重新发起。",
        "AI_PROVIDER_REQUEST_FAILED": "抽取服务请求未完成，任务未自动重试；请人工确认后重新发起。",
        "AI_PROVIDER_RESPONSE_INVALID": "抽取服务返回内容无效。",
        "AI_PROVIDER_RESPONSE_INCOMPLETE": "抽取服务未完成响应，任务未自动重试；请人工确认后重新发起。",
        "AI_PROVIDER_RESPONSE_TOO_LARGE": "抽取服务返回内容超过限制。",
        "EXTRACTION_CANDIDATE_OR_ISSUE_REQUIRED": "抽取结果为空且未说明待核对项。",
        "EXTRACTION_PROVIDER_CONTEXT_INVALID": "抽取服务标识无效。",
        "EXTRACTION_PROVIDER_CONTEXT_CONFLICT": "抽取服务边界记录已存在冲突，请人工检查任务后重新发起。",
        "EXTRACTION_PROVIDER_MODEL_INVALID": "抽取模型标识无效。",
        "MODEL_EXCERPTS_UNVERIFIED_REQUIRES_HUMAN_CONFIRMATION": "模型摘录未经人工核实，确认原文前不可发布。",
        "DOCUMENT_CONTENT_INTEGRITY_FAILED": "文档内容完整性校验失败。",
        "DOCUMENT_CONTENT_UNAVAILABLE": "文档内容暂不可用。",
        "DOCUMENT_BATCH_REQUEST_INVALID": "多页资料上传请求无效。",
        "DOCUMENT_BATCH_COUNT_INVALID": "多页资料需要2至8张图片。",
        "DOCUMENT_BATCH_DOCUMENT_DUPLICATE": "多页资料不能重复引用同一文档。",
        "DOCUMENT_BATCH_ITEM_INVALID": "多页资料包含无效的图片文档。",
        "DOCUMENT_BATCH_SIZE_INVALID": "多页资料解码后总大小不能超过8MiB。",
        "DOCUMENT_BATCH_IMAGES_ONLY": "多页资料只支持PNG/JPEG图片。",
        "DOCUMENT_BATCH_SCOPE_INVALID": "多页资料必须属于同一组织、型号和硬件版本。",
        "DOCUMENT_BATCH_ID_INVALID": "多页资料批次编号无效。",
        "DOCUMENT_BATCH_RESPONSE_INVALID": "多页资料服务返回无效结果。",
        "DOCUMENT_BATCH_EXTRACTION_REQUEST_INVALID": "多页资料抽取请求无效。",
        "DOCUMENT_BATCH_PROVIDER_UNSUPPORTED": "当前抽取服务不支持多页资料。",
        "DOCUMENT_BATCH_CONTENT_INVALID": "多页资料内容完整性校验失败。",
        "DOCUMENT_REPOSITORY_UNAVAILABLE": "文档存储服务不可用。",
        "WORKER_ID_INVALID": "抽取工作进程编号无效。",
        "EXTRACTION_RESULT_INVALID": "抽取服务返回了无法审核的结果。",
        "AI_PROVIDER_TOKEN_UNAVAILABLE": "抽取服务凭据不可用。",
        "IDEMPOTENCY_KEY_REQUIRED": "请提供幂等请求编号。",
        "IDEMPOTENCY_KEY_INVALID": "幂等请求编号格式无效。",
        "IDEMPOTENCY_CONFLICT": "幂等请求与已有请求不一致。",
        "ROLE_FORBIDDEN": "探头型号由平台统一发布，请联系平台。",
        "RESOURCE_NOT_FOUND": "资源不存在。",
        "SCOPE_FORBIDDEN": "资源不在当前权限范围内。",
        "VERSION_CONFLICT": "文档版本已变化，请刷新后重试。",
    }.get(reason_code, "文档请求无法完成。")


def _redact(value: object) -> object:
    if isinstance(value, Mapping):
        sensitive = {
            "password",
            "secret",
            "token",
            "credential",
            "control_key",
            "private_key",
            "content",
            "content_base64",
            "bytes",
        }
        return {
            key: _redact(item)
            for key, item in value.items()
            if str(key).casefold().replace("-", "_") not in sensitive
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _trace_id(request: Request) -> str:
    supplied = getattr(request.state, "trace_id", None)
    try:
        return str(uuid.UUID(str(supplied)))
    except (AttributeError, TypeError, ValueError):
        return str(uuid.uuid4())


def install_sensor_document_routes(
    app: FastAPI,
    *,
    repository: Any,
    authenticated_dependency: Any,
    write_dependency: Any,
    api_error: Callable[[int, str, str], Exception],
    extraction_provider: DocumentExtractionProvider | None = None,
    success: Callable[..., Any] | None = None,
) -> None:
    """Install upload/read/queue routes; extraction runs only in a worker."""

    def result(request: Request, value: object, status_code: int = 200) -> Any:
        safe = _redact(value)
        if success is None:
            return safe
        return success(request, safe, status_code=status_code)

    def fail_domain(error: MetadataRepositoryError) -> None:
        raise api_error(error.status_code, error.reason_code, _safe_message(error.reason_code)) from error

    def fail_document(error: SensorDocumentError) -> None:
        conflict = {"VERSION_CONFLICT", "IDEMPOTENCY_CONFLICT", "EXTRACTION_JOB_STATE_CONFLICT"}
        status_code = 409 if error.reason_code in conflict else 422
        if error.reason_code in {"AI_NOT_CONFIGURED", "LOCAL_PARSER_UNAVAILABLE", "LOCAL_PARSER_BUSY"}:
            status_code = 503
        raise api_error(status_code, error.reason_code, _safe_message(error.reason_code)) from error

    async def invoke(method: Callable[..., Any], *args: object, **kwargs: object) -> object:
        try:
            return await asyncio.to_thread(method, *args, **kwargs)
        except MetadataRepositoryError as error:
            fail_domain(error)
        except SensorDocumentError as error:
            fail_document(error)
        except ValueError as error:
            raise api_error(
                422,
                "DOCUMENT_REQUEST_INVALID",
                _safe_message("DOCUMENT_REQUEST_INVALID"),
            ) from error
        except Exception as error:
            raise api_error(500, "INTERNAL_ERROR", "文档请求无法完成。") from error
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
        return getattr(getattr(principal, "user", None), "user_id", None)

    @app.post(DOCUMENTS_PATH, status_code=201)
    async def upload_document(
        payload: DocumentUploadBody,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.upload_document,
            payload,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value, status_code=201)

    @app.post(BATCHES_PATH, status_code=201)
    async def upload_batch(
        payload: DocumentBatchUploadBody,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.upload_batch,
            payload,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value, status_code=201)

    @app.get(BATCHES_PATH + "/{batch_id}")
    async def get_batch(
        batch_id: UUID,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(repository.get_batch, str(batch_id))
        return result(request, value)

    @app.get(BATCHES_PATH)
    async def list_batches(
        request: Request,
        organization_id: UUID | None = None,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(
            repository.list_batches,
            str(organization_id) if organization_id is not None else None,
        )
        return result(request, value)

    @app.post(BATCHES_PATH + "/{batch_id}/extract", status_code=202)
    async def enqueue_batch_extraction(
        batch_id: UUID,
        payload: BatchExtractionRequestBody,
        request: Request,
        principal=write_dependency,
    ):
        if extraction_provider is None:
            raise api_error(503, "AI_NOT_CONFIGURED", _safe_message("AI_NOT_CONFIGURED"))
        value = await invoke(
            repository.enqueue_batch_extraction,
            BatchExtractionRequest(
                batch_id=batch_id,
                expected_batch_revision=payload.expected_batch_revision,
            ),
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value, status_code=202)

    @app.get(DOCUMENTS_PATH)
    async def list_documents(
        request: Request,
        organization_id: UUID | None = None,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(
            repository.list_documents,
            str(organization_id) if organization_id is not None else None,
        )
        return result(request, value)

    @app.get(DOCUMENTS_PATH + "/{document_id}")
    async def get_document(
        document_id: UUID,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(repository.get_document, str(document_id))
        return result(request, value)

    @app.get(DOCUMENTS_PATH + "/{document_id}/content")
    async def get_document_content(
        document_id: UUID,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(repository.get_document_content, str(document_id))
        if not isinstance(value, Mapping) or type(value.get("content")) is not bytes:
            raise api_error(
                500, "DOCUMENT_CONTENT_UNAVAILABLE", _safe_message("DOCUMENT_CONTENT_UNAVAILABLE")
            )
        media_type = value.get("media_type")
        if media_type not in {
            "image/png",
            "image/jpeg",
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }:
            raise api_error(
                500, "DOCUMENT_CONTENT_UNAVAILABLE", _safe_message("DOCUMENT_CONTENT_UNAVAILABLE")
            )
        suffix = {
            "image/png": "png",
            "image/jpeg": "jpg",
            "application/pdf": "pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
        }[media_type]
        disposition = "inline" if media_type.startswith("image/") else "attachment"
        return Response(
            content=value["content"],
            media_type=media_type,
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'{disposition}; filename="sensor-document-{document_id}.{suffix}"',
            },
        )

    @app.get(DOCUMENTS_PATH + "/{document_id}/preview-page/{page_number}")
    async def preview_pdf_page(
        document_id: UUID,
        page_number: int,
        request: Request,
        principal=authenticated_dependency,
    ):
        """Render a bounded PDF page as an inert image for source review."""
        del request, principal
        if not 1 <= page_number <= 64:
            raise api_error(422, "LOCAL_DOCUMENT_LIMIT", _safe_message("LOCAL_DOCUMENT_LIMIT"))
        source = await invoke(repository.get_document_content, str(document_id))
        if (
            not isinstance(source, Mapping)
            or source.get("media_type") != "application/pdf"
            or type(source.get("content")) is not bytes
        ):
            raise api_error(422, "LOCAL_DOCUMENT_UNSUPPORTED", _safe_message("LOCAL_DOCUMENT_UNSUPPORTED"))
        from .local_manual_isolation import parse_isolated

        parsed = await invoke(
            parse_isolated, source["content"], "application/pdf", render_pages=(page_number,)
        )
        if not isinstance(parsed, Mapping) or len(parsed.get("images", [])) != 1:
            raise api_error(422, "LOCAL_DOCUMENT_PARSE_FAILED", _safe_message("LOCAL_DOCUMENT_PARSE_FAILED"))
        image = parsed["images"][0]
        if image.get("number") != page_number or image.get("media_type") != "image/jpeg":
            raise api_error(422, "LOCAL_DOCUMENT_PARSE_FAILED", _safe_message("LOCAL_DOCUMENT_PARSE_FAILED"))
        try:
            content = base64.b64decode(image["data"], validate=True)
        except (KeyError, TypeError, ValueError) as error:
            raise api_error(
                422, "LOCAL_DOCUMENT_PARSE_FAILED", _safe_message("LOCAL_DOCUMENT_PARSE_FAILED")
            ) from error
        if not content.startswith(b"\xff\xd8") or len(content) > 6 * 1024 * 1024:
            raise api_error(422, "LOCAL_DOCUMENT_PARSE_FAILED", _safe_message("LOCAL_DOCUMENT_PARSE_FAILED"))
        return Response(
            content=content,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'",
            },
        )

    @app.post(DOCUMENTS_PATH + "/{document_id}/parse")
    async def parse_local_document(
        document_id: UUID,
        payload: ExtractionRequestBody,
        request: Request,
        principal=write_dependency,
    ):
        value = await invoke(
            repository.parse_document,
            str(document_id),
            expected_document_revision=payload.expected_document_revision,
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
        )
        return result(request, value)

    @app.post(DOCUMENTS_PATH + "/{document_id}/extract", status_code=202)
    async def enqueue_extraction(
        document_id: UUID,
        payload: ExtractionRequestBody,
        request: Request,
        principal=write_dependency,
    ):
        if extraction_provider is None:
            raise api_error(503, "AI_NOT_CONFIGURED", _safe_message("AI_NOT_CONFIGURED"))
        source = await invoke(repository.get_document, str(document_id))
        local_document = (
            isinstance(source, Mapping)
            and source.get("media_type")
            in {"application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
            and source.get("state") == "QUARANTINED"
            and source.get("quarantine_reason") == "PARSER_UNSUPPORTED"
        )
        if not isinstance(source, Mapping) or (
            source.get("media_type") not in {"image/png", "image/jpeg"} and not local_document
        ):
            raise api_error(422, "DOCUMENT_IMAGE_REQUIRED", "该资料不能进行补充识别，请先核对文件安全状态。")
        cache_options = {}
        if isinstance(getattr(extraction_provider, "cache_profile", None), str):
            cache_options = {
                "processing_profile": extraction_provider.cache_profile,
                "provider_code": extraction_provider.provider_code,
                "provider_model": extraction_provider.model,
            }
        value = await invoke(
            repository.enqueue_extraction,
            ExtractionRequest(
                document_id=document_id,
                expected_document_revision=payload.expected_document_revision,
            ),
            idempotency_key=idempotency_key(request),
            trace_id=_trace_id(request),
            actor_id=actor_id(principal),
            **cache_options,
        )
        return result(request, value, status_code=202)

    @app.get(EXTRACTIONS_PATH + "/{job_id}")
    async def get_extraction_job(
        job_id: UUID,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        value = await invoke(repository.get_extraction_job, str(job_id))
        return result(request, value)


__all__ = [
    "API_PREFIX",
    "BATCHES_PATH",
    "BatchExtractionRequestBody",
    "DocumentBatchUploadBody",
    "DOCUMENTS_PATH",
    "EXTRACTIONS_PATH",
    "DocumentUploadBody",
    "ExtractionRequestBody",
    "install_sensor_document_routes",
]
