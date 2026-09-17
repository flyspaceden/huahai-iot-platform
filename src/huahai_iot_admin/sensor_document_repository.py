"""Protected-RPC repository for document metadata and extraction jobs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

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
            (
                "SELECT admin_rpc.sensor_document_batch_create("
                "%s::jsonb,%s::char(64),%s::char(64),%s::uuid)"
            ),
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
        request_hash = hashlib.sha256(
            encoded(
                {
                    "document_id": str(request.document_id),
                    "expected_document_revision": request.expected_document_revision,
                }
            )
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_extraction_enqueue("
                "%s::uuid,%s::bigint,%s::char(64),%s::char(64),%s::uuid)"
            ),
            (
                request.document_id,
                request.expected_document_revision,
                key_hash,
                request_hash,
                trace,
            ),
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
