"""Protected-RPC repository for document metadata and extraction jobs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from psycopg.types.json import Jsonb

from huahai_iot.sensor_configuration import encoded

from .sensor_documents import (
    BatchExtractionRequest,
    DocumentBatchUploadRequest,
    DocumentUploadRequest,
    ExtractionRequest,
    SensorDocumentError,
    validate_upload,
)

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class SensorDocumentRepository:
    """Admin-facing repository; all database access is an allow-listed RPC."""

    def __init__(self, repository: Any):
        self.repository = repository

    @staticmethod
    def _uuid(value: UUID | str, *, reason_code: str) -> UUID:
        if isinstance(value, UUID):
            return value
        if type(value) is not str:
            raise SensorDocumentError(reason_code)
        try:
            return UUID(value)
        except ValueError as exc:
            raise SensorDocumentError(reason_code) from exc

    @staticmethod
    def _idempotency_key(value: str) -> str:
        if (
            type(value) is not str
            or not 1 <= len(value) <= 256
            or any(ord(character) < 33 or ord(character) > 126 for character in value)
        ):
            raise SensorDocumentError("IDEMPOTENCY_KEY_INVALID")
        return value

    @classmethod
    def _trace_id(cls, value: str | UUID | None) -> UUID:
        return uuid4() if value is None else cls._uuid(value, reason_code="TRACE_ID_INVALID")

    @staticmethod
    def _revision(value: int) -> int:
        if type(value) is not int or not 1 <= value <= (1 << 63) - 1:
            raise SensorDocumentError("REVISION_INVALID")
        return value

    def _call(
        self,
        action: str,
        statement: str,
        params: tuple[object, ...] = (),
        *,
        organization_id: UUID | str | None = None,
        write: bool = False,
    ) -> object:
        protected = getattr(self.repository, "_protected_rpc", None)
        if not callable(protected):
            raise SensorDocumentError("DOCUMENT_REPOSITORY_UNAVAILABLE")
        return protected(
            action,
            statement,
            params,
            organization_id=str(organization_id) if organization_id is not None else None,
            write=write,
        )

    @staticmethod
    def _unwrap_write(value: object) -> dict[str, object]:
        if not isinstance(value, Mapping) or not isinstance(value.get("value"), Mapping):
            raise SensorDocumentError("DOCUMENT_RESPONSE_INVALID")
        result = dict(value["value"])
        replayed = value.get("replayed", False)
        if type(replayed) is not bool:
            raise SensorDocumentError("DOCUMENT_RESPONSE_INVALID")
        result["replayed"] = replayed
        return result

    def upload_document(
        self,
        request: DocumentUploadRequest,
        *,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        if not isinstance(request, DocumentUploadRequest):
            try:
                request = DocumentUploadRequest.model_validate(request)
            except Exception as exc:
                raise SensorDocumentError("DOCUMENT_REQUEST_INVALID") from exc
        validated = validate_upload(request)
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        payload = {
            "organization_id": str(request.organization_id),
            "template_id": request.template_id,
            "hardware_revision": request.hardware_revision,
            "filename": request.filename,
            "media_type": validated.media_type,
            "size_bytes": len(validated.content),
            "sha256": validated.sha256,
            "state": validated.state,
            "quarantine_reason": validated.quarantine_reason,
            "validation_label": validated.validation_label,
        }
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            hashlib.sha256(validated.content).digest() + encoded(payload)
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_document_upload("
                "%s::jsonb,%s::bytea,%s::char(64),%s::char(64),%s::uuid)"
            ),
            (Jsonb(payload), validated.content, key_hash, request_hash, trace),
            organization_id=request.organization_id,
            write=True,
        )
        return self._unwrap_write(value)

    def get_document(self, document_id: UUID | str) -> object:
        identifier = self._uuid(document_id, reason_code="DOCUMENT_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_document_get(%s::uuid)",
            (identifier,),
        )

    def get_document_content(self, document_id: UUID | str) -> dict[str, object]:
        """Return authenticated bytes with server metadata for content delivery."""

        identifier = self._uuid(document_id, reason_code="DOCUMENT_ID_INVALID")
        metadata = self.get_document(identifier)
        if not isinstance(metadata, Mapping):
            raise SensorDocumentError("DOCUMENT_RESPONSE_INVALID")
        content = self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_document_content_get(%s::uuid)",
            (identifier,),
        )
        if type(content) is not bytes:
            raise SensorDocumentError("DOCUMENT_CONTENT_UNAVAILABLE")
        expected_size = metadata.get("size_bytes")
        expected_hash = metadata.get("sha256")
        if (
            type(expected_size) is not int
            or len(content) != expected_size
            or type(expected_hash) is not str
            or hashlib.sha256(content).hexdigest() != expected_hash
        ):
            raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
        media_type = metadata.get("media_type")
        if type(media_type) is not str:
            raise SensorDocumentError("DOCUMENT_RESPONSE_INVALID")
        return {"content": content, "media_type": media_type, "document_id": identifier}

    def parse_document(
        self, document_id, *, expected_document_revision, idempotency_key, trace_id=None, actor_id=None
    ):
        """Local text/table extraction only; deliberately independent of any AI provider."""
        from .local_manual_fields import extract_local_fields
        from .local_manual_isolation import parse_isolated
        from .local_template_mapper import map_local_template
        from .sensor_catalog import UNKNOWN_MANUFACTURER, TemplateDraftInput, TemplateEvidence
        from .sensor_catalog_repository import SensorTemplateCatalogRepository

        identifier = self._uuid(document_id, reason_code="DOCUMENT_ID_INVALID")
        revision = self._revision(expected_document_revision)
        key = self._idempotency_key(idempotency_key)
        metadata = self.get_document(identifier)
        if not isinstance(metadata, Mapping):
            raise SensorDocumentError("DOCUMENT_RESPONSE_INVALID")
        media = metadata.get("media_type")
        if media not in {
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }:
            raise SensorDocumentError("LOCAL_DOCUMENT_UNSUPPORTED")
        if metadata.get("revision") != revision:
            raise SensorDocumentError("VERSION_CONFLICT")
        if metadata.get("state") != "READY" and not (
            metadata.get("state") == "QUARANTINED"
            and metadata.get("quarantine_reason") == "PARSER_UNSUPPORTED"
        ):
            raise SensorDocumentError("DOCUMENT_STATE_INVALID")
        source = self.get_document_content(identifier)
        parsed = parse_isolated(source["content"], media)
        extracted = extract_local_fields(parsed)
        pages = parsed["pages"]
        if not 1 <= len(pages) <= 64:
            raise SensorDocumentError("LOCAL_DOCUMENT_PARSE_FAILED")
        ref = f"sensor-document:{identifier}"
        mapping = map_local_template(
            parsed, template_id=metadata["template_id"], source_ref=ref,
            document_sha256=hashlib.sha256(source["content"]).hexdigest(),
        )
        evidence = []
        budget = 18000
        table_count = 0
        truncated = bool(parsed.get("truncated"))
        for page in pages:
            text = page["text"]
            tables = page["tables"]
            table_count += len(tables)
            for table in tables:
                text += "\n[表格]\n" + "\n".join(" | ".join(row) for row in table)
            text = text.strip()
            if not text:
                continue
            if len(text) > budget:
                text = text[:budget]
                truncated = True
            budget -= len(text)
            locator = f"PDF page {page['number']}" if media == "application/pdf" else "Word document order"
            for offset in range(0, len(text), 1800):
                # Reserve one evidence slot for the administrator's review note.
                if len(evidence) >= 63:
                    truncated = True
                    break
                evidence.append(
                    TemplateEvidence(
                        evidence_id=uuid5(NAMESPACE_URL, f"{ref}:local:{page['number']}:{offset}"),
                        kind="PDF" if media == "application/pdf" else "DOCX",
                        source_ref=ref,
                        sha256=metadata["sha256"],
                        locator=locator,
                        excerpt="[LOCAL_TEXT_UNVERIFIED] " + text[offset : offset + 1800],
                    )
                )
        if not evidence:
            raise SensorDocumentError("LOCAL_DOCUMENT_NO_TEXT")
        issues = [
            "本地已预填候选读取规则，未调用模型；发布前须核对原文并用现场回复验证。"
            if mapping["candidate"]
            else "本地提取文字和表格，不调用模型；寄存器、单位及倍率需人工核对。"
        ]
        issues.extend(
            item for item in extracted["issues"]
            if not mapping["candidate"] or "尚未自动确定完整采集规则" not in item
        )
        issues.extend(mapping["issues"])
        issues.extend(mapping["policy_notes"])
        unreadable = parsed.get("unreadable_pages", [])
        if unreadable:
            issues.append("部分页面没有可提取文字，未自动OCR或调用模型；请核对原文。")
        if truncated:
            issues.append("提取结果达到长度限制，草稿仅含部分内容；完整原文仍保留。")
        if parsed.get("needs_review") and not unreadable and not truncated:
            issues.append("本地解析器无法确认全部版面或表格结构，请对照原文人工核对。")
        filename = metadata.get("original_filename")
        filename_stem = filename.rsplit(".", 1)[0].strip() if isinstance(filename, str) else ""
        if filename_stem and len(filename_stem) <= 128:
            model_name = filename_stem
            issues.append("型号名称按上传文件名预填，须核对传感器实物铭牌。")
        else:
            model_name = metadata["template_id"]
        latest = self.get_document(identifier)
        if not isinstance(latest, Mapping) or any(
            latest.get(field) != metadata.get(field)
            for field in (
                "revision",
                "sha256",
                "state",
                "quarantine_reason",
                "organization_id",
                "template_id",
            )
        ):
            raise SensorDocumentError("VERSION_CONFLICT")
        draft = TemplateDraftInput(
            organization_id=metadata["organization_id"],
            template_id=metadata["template_id"],
            manufacturer=UNKNOWN_MANUFACTURER,
            model_name=model_name,
            source_ref=ref,
            candidate=mapping["candidate"]
            or ({"review_fields": extracted["review_fields"]} if extracted["review_fields"] else None),
            evidence=tuple(evidence),
            # Multiple source tables may report the same missing field. Keep
            # every distinct issue in source order without invalidating drafts.
            unresolved_issues=tuple(dict.fromkeys(issues)),
            description="本地解析说明书草稿：未调用模型，未自动编译设备配置。",
        )
        saved = SensorTemplateCatalogRepository(self.repository).create_draft(
            draft,
            idempotency_key="local-parse:"
            + hashlib.sha256(f"{identifier}:{revision}:{key}".encode()).hexdigest(),
            trace_id=trace_id,
            actor_id=actor_id,
        )
        return {
            "draft_id": saved["draft_id"],
            "revision": saved["revision"],
            "processing_mode": "LOCAL_TEXT",
            "parse_summary": {
                "page_count": len(pages),
                "table_count": table_count,
                "unreadable_pages": unreadable,
                "truncated": truncated,
                "source_kind": "PDF" if media == "application/pdf" else "DOCX",
                "recognized_field_count": len(extracted["review_fields"]),
                "mapped_output_count": len(mapping["candidate"]["outputs"]) if mapping["candidate"] else 0,
            },
        }

    def upload_batch(
        self,
        request: DocumentBatchUploadRequest,
        *,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        if not isinstance(request, DocumentBatchUploadRequest):
            try:
                request = DocumentBatchUploadRequest.model_validate(request)
            except Exception as exc:
                raise SensorDocumentError("DOCUMENT_BATCH_REQUEST_INVALID") from exc
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        payload = {
            "organization_id": str(request.organization_id),
            "template_id": request.template_id,
            "hardware_revision": request.hardware_revision,
            "document_ids": [str(document_id) for document_id in request.document_ids],
        }
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(encoded(payload)).hexdigest()
        value = self._call(
            "sensor.update",
            ("SELECT admin_rpc.sensor_document_batch_create(%s::jsonb,%s::char(64),%s::char(64),%s::uuid)"),
            (Jsonb(payload), key_hash, request_hash, trace),
            organization_id=request.organization_id,
            write=True,
        )
        return self._unwrap_write(value)

    def get_batch(self, batch_id: UUID | str) -> object:
        identifier = self._uuid(batch_id, reason_code="DOCUMENT_BATCH_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_document_batch_get(%s::uuid)",
            (identifier,),
        )

    def list_batches(self, organization_id: UUID | str | None = None) -> object:
        if organization_id is None:
            return self._call("sensor.read", "SELECT admin_rpc.sensor_document_batch_list()")
        org = self._uuid(organization_id, reason_code="ORGANIZATION_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_document_batch_list(%s::uuid)",
            (org,),
            organization_id=org,
        )

    def enqueue_batch_extraction(
        self,
        request: BatchExtractionRequest,
        *,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        if not isinstance(request, BatchExtractionRequest):
            try:
                request = BatchExtractionRequest.model_validate(request)
            except Exception as exc:
                raise SensorDocumentError("DOCUMENT_BATCH_EXTRACTION_REQUEST_INVALID") from exc
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        batch = self.get_batch(request.batch_id)
        if not isinstance(batch, Mapping) or batch.get("organization_id") is None:
            raise SensorDocumentError("DOCUMENT_BATCH_RESPONSE_INVALID")
        organization = self._uuid(batch["organization_id"], reason_code="ORGANIZATION_ID_INVALID")
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            encoded(
                {
                    "batch_id": str(request.batch_id),
                    "expected_batch_revision": request.expected_batch_revision,
                }
            )
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_document_batch_extraction_enqueue("
                "%s::uuid,%s::bigint,%s::char(64),%s::char(64),%s::uuid)"
            ),
            (
                request.batch_id,
                request.expected_batch_revision,
                key_hash,
                request_hash,
                trace,
            ),
            organization_id=organization,
            write=True,
        )
        return self._unwrap_write(value)

    def list_documents(self, organization_id: UUID | str | None = None) -> object:
        if organization_id is None:
            return self._call("sensor.read", "SELECT admin_rpc.sensor_document_list()")
        org = self._uuid(organization_id, reason_code="ORGANIZATION_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_document_list(%s::uuid)",
            (org,),
            organization_id=org,
        )

    def enqueue_extraction(
        self,
        request: ExtractionRequest,
        *,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
        processing_profile: str | None = None,
        provider_code: str | None = None,
        provider_model: str | None = None,
    ) -> dict[str, object]:
        if not isinstance(request, ExtractionRequest):
            try:
                request = ExtractionRequest.model_validate(request)
            except Exception as exc:
                raise SensorDocumentError("EXTRACTION_REQUEST_INVALID") from exc
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        profile_values = (
            {}
            if processing_profile is None
            else {
                "processing_profile": processing_profile,
                "provider_code": provider_code,
                "provider_model": provider_model,
            }
        )
        if processing_profile is not None and (
            type(processing_profile) is not str
            or len(processing_profile) != 64
            or any(c not in "0123456789abcdef" for c in processing_profile)
            or not provider_code
            or not provider_model
        ):
            raise SensorDocumentError("EXTRACTION_REQUEST_INVALID")
        request_hash = hashlib.sha256(
            encoded(
                {
                    "document_id": str(request.document_id),
                    "expected_document_revision": request.expected_document_revision,
                    **profile_values,
                }
            )
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_extraction_enqueue("
                "%s::uuid,%s::bigint,%s::char(64),%s::char(64),%s::uuid)"
                if processing_profile is None
                else "SELECT admin_rpc.sensor_extraction_enqueue_profiled("
                "%s::uuid,%s::bigint,%s::text,%s::text,%s::uuid,%s::text,%s::text,%s::text)"
            ),
            (
                request.document_id,
                request.expected_document_revision,
                key_hash,
                request_hash,
                trace,
            )
            + (() if processing_profile is None else (processing_profile, provider_code, provider_model)),
            write=True,
        )
        return self._unwrap_write(value)

    def get_extraction_job(self, job_id: UUID | str) -> object:
        identifier = self._uuid(job_id, reason_code="EXTRACTION_JOB_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_extraction_get(%s::uuid)",
            (identifier,),
        )


__all__ = ["SensorDocumentRepository"]
