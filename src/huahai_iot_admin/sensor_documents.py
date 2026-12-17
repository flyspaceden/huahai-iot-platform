"""Bounded document upload and deferred template-extraction contracts.

Only metadata and explicitly bounded bytes cross this module's upload
boundary.  No file path supplied by a caller is opened, no archive is
expanded, no document is executed, and no model/provider is selected by an
attachment.  Extraction is an injected worker concern and always produces a
reviewable catalog draft rather than a published template.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
import unicodedata
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Protocol
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from huahai_billing.meter import billing_call
from huahai_iot.metric_catalog import MetricCatalogSnapshot, catalog_scope, legacy_snapshot
from huahai_iot.sensor_configuration import MAX_BIGINT, encoded

from .metadata_repository import MetadataRepositoryError
from .sensor_catalog import (
    UNKNOWN_MANUFACTURER,
    TemplateCatalogError,
    TemplateDraftInput,
    TemplateEvidence,
)

MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
MAX_FILENAME_BYTES = 255
MAX_PROVIDER_RESPONSE_BYTES = 1 * 1024 * 1024
MAX_PROVIDER_CANDIDATE_BYTES = 32 * 1024
MAX_PROVIDER_ISSUES = 64
MAX_PROVIDER_ISSUE_LENGTH = 512
MAX_PROVIDER_EXCERPT_LENGTH = 2048
MAX_ATTEMPTS = 5
MAX_IMAGE_DIMENSION = 16_384
MAX_IMAGE_PIXELS = 16 * 1024 * 1024
MIN_BATCH_ITEMS = 2
MAX_BATCH_ITEMS = 8

_FILENAME_RE = re.compile(r"^[^/\\\x00]+$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".pdf", ".docx"}
_ALLOWED_MEDIA_TYPES = {
    "image/png",
    "image/jpeg",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_FORBIDDEN_PROVIDER_KEYS = frozenset(
    re.sub(r"[^a-z0-9]", "", key.casefold())
    for key in {
        "eval",
        "exec",
        "expression",
        "python",
        "shell",
        "command",
        "dynamicimport",
        "import",
        "module",
        "filepath",
        "password",
        "secret",
        "token",
        "credential",
        "control_key",
        "private_key",
        "api_key",
    }
)

MODEL_EXCERPTS_UNVERIFIED = "MODEL_EXCERPTS_UNVERIFIED_REQUIRES_HUMAN_CONFIRMATION"


class SensorDocumentError(ValueError):
    """Stable, non-secret failure for document/worker operations."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


class DocumentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DocumentUploadRequest(DocumentModel):
    organization_id: UUID
    template_id: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
    hardware_revision: Annotated[StrictStr, Field(max_length=128)] | None = None
    filename: Annotated[StrictStr, Field(min_length=1, max_length=MAX_FILENAME_BYTES)]
    content_base64: Annotated[StrictStr, Field(min_length=8, max_length=12_000_000)]
    declared_media_type: Annotated[StrictStr, Field(max_length=128)] | None = None

    @field_validator("filename")
    @classmethod
    def filename_is_basename(cls, value: str) -> str:
        value = unicodedata.normalize("NFC", value)
        if not _FILENAME_RE.fullmatch(value) or value in {".", ".."}:
            raise ValueError("DOCUMENT_FILENAME_INVALID")
        if any(
            unicodedata.category(character).startswith("C")
            or character in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
            for character in value
        ):
            raise ValueError("DOCUMENT_FILENAME_INVALID")
        if len(value.encode("utf-8")) > MAX_FILENAME_BYTES:
            raise ValueError("DOCUMENT_FILENAME_TOO_LONG")
        suffix = Path(value).suffix.casefold()
        if suffix not in _ALLOWED_EXTENSIONS:
            raise ValueError("DOCUMENT_EXTENSION_UNSUPPORTED")
        return value

    @field_validator("declared_media_type")
    @classmethod
    def media_type_is_known(cls, value: str | None) -> str | None:
        if value is not None and value not in _ALLOWED_MEDIA_TYPES:
            raise ValueError("DOCUMENT_MEDIA_TYPE_UNSUPPORTED")
        return value

    @field_validator("content_base64")
    @classmethod
    def base64_is_strict_and_bounded(cls, value: str) -> str:
        if not value or any(character.isspace() for character in value):
            raise ValueError("DOCUMENT_BASE64_INVALID")
        try:
            decoded = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("DOCUMENT_BASE64_INVALID") from exc
        if not 1 <= len(decoded) <= MAX_DOCUMENT_BYTES:
            raise ValueError("DOCUMENT_SIZE_INVALID")
        return value


class DocumentBatchUploadRequest(DocumentModel):
    """An ordered group of already-uploaded source-page document IDs."""

    organization_id: UUID
    template_id: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
    hardware_revision: Annotated[StrictStr, Field(max_length=128)] | None = None
    document_ids: tuple[UUID, ...] = Field(min_length=MIN_BATCH_ITEMS, max_length=MAX_BATCH_ITEMS)

    @model_validator(mode="after")
    def bounded_document_ids(self) -> DocumentBatchUploadRequest:
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("DOCUMENT_BATCH_DOCUMENT_DUPLICATE")
        return self


class DocumentState(StrEnum):
    QUARANTINED = "QUARANTINED"
    READY = "READY"
    EXTRACTING = "EXTRACTING"
    UNSUPPORTED = "UNSUPPORTED"
    REJECTED = "REJECTED"


class ExtractionState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNSUPPORTED = "UNSUPPORTED"
    CANCELLED = "CANCELLED"


class DocumentEvidence(DocumentModel):
    """Server-generated immutable evidence row for an uploaded document."""

    evidence_id: UUID
    source_ref: Annotated[StrictStr, Field(max_length=128)]
    sha256: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
    media_type: Annotated[StrictStr, Field(max_length=128)]
    size_bytes: StrictInt = Field(ge=1, le=MAX_DOCUMENT_BYTES)


class SensorDocument(DocumentModel):
    document_id: UUID
    organization_id: UUID
    template_id: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
    hardware_revision: Annotated[StrictStr, Field(max_length=128)] | None = None
    original_filename: Annotated[StrictStr, Field(min_length=1, max_length=MAX_FILENAME_BYTES)]
    media_type: Annotated[StrictStr, Field(max_length=128)]
    size_bytes: StrictInt = Field(ge=1, le=MAX_DOCUMENT_BYTES)
    sha256: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
    state: DocumentState
    quarantine_reason: Annotated[StrictStr, Field(max_length=128)] | None = None
    validation_label: Annotated[StrictStr, Field(max_length=128)] = "STRUCTURE_VALIDATED_NOT_SCANNED"
    revision: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)] = 1
    uploaded_by: UUID
    original_request_actor: UUID
    evidence: tuple[DocumentEvidence, ...] = ()
    # Latest queue identity is metadata only; the raw document remains
    # immutable and the job payload is fetched through its own scoped route.
    latest_job_id: UUID | None = None
    page_index: StrictInt | None = Field(ge=1, le=MAX_BATCH_ITEMS, default=None)
    created_at: datetime
    updated_at: datetime


class SensorDocumentBatch(DocumentModel):
    """Immutable ordered source-page group; bytes remain on child documents."""

    batch_id: UUID
    organization_id: UUID
    template_id: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
    hardware_revision: Annotated[StrictStr, Field(max_length=128)] | None = None
    item_count: StrictInt = Field(ge=MIN_BATCH_ITEMS, le=MAX_BATCH_ITEMS)
    total_bytes: StrictInt = Field(ge=1, le=MAX_DOCUMENT_BYTES)
    revision: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)] = 1
    latest_job_id: UUID | None = None
    created_by: UUID
    original_request_actor: UUID
    documents: tuple[SensorDocument, ...] = ()
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_documents(self) -> SensorDocumentBatch:
        if not self.documents:
            return self
        if (
            len(self.documents) != self.item_count
            or len({document.document_id for document in self.documents}) != self.item_count
        ):
            raise ValueError("DOCUMENT_BATCH_CONTENT_INVALID")
        page_indexes = [document.page_index for document in self.documents]
        if any(page_index is not None for page_index in page_indexes) and page_indexes != list(
            range(1, self.item_count + 1)
        ):
            raise ValueError("DOCUMENT_BATCH_CONTENT_INVALID")
        if sum(document.size_bytes for document in self.documents) != self.total_bytes:
            raise ValueError("DOCUMENT_BATCH_SIZE_INVALID")
        if any(
            document.organization_id != self.organization_id
            or document.template_id != self.template_id
            or document.hardware_revision != self.hardware_revision
            or document.media_type not in {"image/png", "image/jpeg"}
            or document.state != DocumentState.READY
            for document in self.documents
        ):
            raise ValueError("DOCUMENT_BATCH_SCOPE_INVALID")
        return self


class ExtractionJob(DocumentModel):
    job_id: UUID
    document_id: UUID
    batch_id: UUID | None = None
    organization_id: UUID
    expected_document_revision: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
    requested_by: UUID
    status: ExtractionState
    attempts: StrictInt = Field(ge=0, le=MAX_ATTEMPTS)
    max_attempts: StrictInt = Field(ge=1, le=MAX_ATTEMPTS)
    lease_until: datetime | None = None
    lease_token: UUID | None = None
    worker_id: Annotated[StrictStr, Field(max_length=128)] | None = None
    provider_code: Annotated[StrictStr, Field(max_length=64)] | None = None
    provider_model: Annotated[StrictStr, Field(max_length=128)] | None = None
    processing_profile: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    # Set by the dedicated service RPC immediately before crossing the
    # provider boundary.  It is deliberately separate from ``provider_code``:
    # a worker may have a configured provider but must not be retried after a
    # crash once an external request could have been accepted.
    provider_attempt_started_at: datetime | None = None
    provider_attempt_started: StrictBool = False
    error_code: Annotated[StrictStr, Field(max_length=128)] | None = None
    draft_payload: dict[str, object] | None = None
    draft_id: UUID | None = None
    revision: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)] = 1
    created_at: datetime
    updated_at: datetime


class ExtractionRequest(DocumentModel):
    document_id: UUID
    expected_document_revision: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]


class BatchExtractionRequest(DocumentModel):
    batch_id: UUID
    expected_batch_revision: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]


class ProviderExtractionResult(DocumentModel):
    """Strict untrusted provider response; provenance is server-generated."""

    candidate: dict[str, object] | None = None
    # Not accepted from provider JSON and never serialized to a request.
    _local_only: bool = PrivateAttr(default=False)
    unresolved_issues: tuple[
        Annotated[StrictStr, Field(min_length=1, max_length=MAX_PROVIDER_ISSUE_LENGTH)], ...
    ] = ()
    excerpts: tuple[Annotated[StrictStr, Field(max_length=MAX_PROVIDER_EXCERPT_LENGTH)], ...] = ()

    @field_validator("candidate", mode="before")
    @classmethod
    def candidate_is_bounded_json(cls, value: object) -> dict[str, object] | None:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError("EXTRACTION_CANDIDATE_INVALID")
        try:
            copied = _safe_json(value)
            encoded_candidate = encoded(copied)
        except (TypeError, ValueError) as exc:
            raise ValueError("EXTRACTION_CANDIDATE_INVALID") from exc
        if not isinstance(copied, dict) or len(encoded_candidate) > MAX_PROVIDER_CANDIDATE_BYTES:
            raise ValueError("EXTRACTION_CANDIDATE_INVALID")
        return copied

    @field_validator("unresolved_issues")
    @classmethod
    def issues_are_unique_and_bounded(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_PROVIDER_ISSUES or len(set(value)) != len(value):
            raise ValueError("EXTRACTION_ISSUES_INVALID")
        return value

    @field_validator("excerpts")
    @classmethod
    def excerpts_are_bounded(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_PROVIDER_ISSUES:
            raise ValueError("EXTRACTION_EVIDENCE_INVALID")
        return value

    @model_validator(mode="after")
    def candidate_or_unresolved_issue(self) -> ProviderExtractionResult:
        if self.candidate is None and not self.unresolved_issues:
            raise ValueError("EXTRACTION_CANDIDATE_OR_ISSUE_REQUIRED")
        return self


class DocumentExtractionProvider(Protocol):
    provider_code: str

    def extract(self, *, document: SensorDocument, content: bytes) -> ProviderExtractionResult: ...


class BatchDocumentExtractionProvider(Protocol):
    provider_code: str

    def extract_batch(
        self,
        *,
        documents: tuple[SensorDocument, ...],
        contents: tuple[bytes, ...],
    ) -> ProviderExtractionResult: ...


class VisionTransport(Protocol):
    """Injected HTTPS transport; this module never opens a socket itself."""

    def __call__(
        self,
        origin: str,
        token: str,
        request_body: bytes,
        timeout_seconds: float,
    ) -> bytes: ...


def _read_provider_token(path: Path) -> str:
    """Read a configured token without following a replaceable symlink."""

    if not path.is_absolute():
        raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
    descriptor: int | None = None
    try:
        descriptor = os.open(
            str(path),
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or not 1 <= info.st_size <= 4096
        ):
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        raw = os.read(descriptor, 4097)
        token = raw.decode("utf-8").strip()
        if not 1 <= len(token) <= 4096 or any(
            ord(character) < 33 or ord(character) > 126 for character in token
        ):
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        return token
    except SensorDocumentError:
        raise
    except (OSError, UnicodeError) as exc:
        raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


class FixedVisionProvider:
    """Optional fixed-origin provider adapter with no implicit network call."""

    provider_code = "FIXED_VISION_JSON_V1"

    def __init__(
        self,
        *,
        origin: str,
        allowlisted_origins: frozenset[str],
        token_file: Path,
        transport: VisionTransport,
        token_loader: Callable[[Path], str] | None = None,
        timeout_seconds: float = 10.0,
        model: str = "configured",
    ) -> None:
        if type(origin) is not str or not origin or origin not in allowlisted_origins:
            raise ValueError("VISION_ORIGIN_NOT_ALLOWLISTED")
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("VISION_ORIGIN_INVALID")
        if not isinstance(token_file, Path):
            raise ValueError("VISION_TOKEN_FILE_INVALID")
        if not callable(transport):
            raise ValueError("VISION_TRANSPORT_REQUIRED")
        if (
            type(model) is not str
            or not 1 <= len(model) <= 128
            or not re.fullmatch(r"[A-Za-z0-9_.:-]+", model)
        ):
            raise ValueError("VISION_MODEL_INVALID")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise ValueError("VISION_TIMEOUT_INVALID")
        if not 1 <= timeout_seconds <= 30:
            raise ValueError("VISION_TIMEOUT_INVALID")
        self.origin = origin.rstrip("/")
        self.token_file = token_file
        self.transport = transport
        self.token_loader = token_loader or _read_provider_token
        self.timeout_seconds = float(timeout_seconds)
        self.model = model

    def extract(self, *, document: SensorDocument, content: bytes) -> ProviderExtractionResult:
        if type(content) is not bytes or len(content) != document.size_bytes:
            raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
        if hashlib.sha256(content).hexdigest() != document.sha256:
            raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
        try:
            token = self.token_loader(self.token_file)
        except Exception as exc:
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE") from exc
        if type(token) is not str:
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        token = token.strip()
        if not 1 <= len(token) <= 4096 or any(
            ord(character) < 33 or ord(character) > 126 for character in token
        ):
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        request_body = encoded(
            {
                "schema": "HH-SENSOR-DOCUMENT-V1",
                "document_id": str(document.document_id),
                "sha256": document.sha256,
                "media_type": document.media_type,
                "model": self.model,
                "content_base64": base64.b64encode(content).decode("ascii"),
            }
        )
        try:
            response_body = self.transport(
                self.origin,
                token,
                request_body,
                self.timeout_seconds,
            )
        except SensorDocumentError:
            raise
        except Exception as exc:
            raise SensorDocumentError("AI_PROVIDER_REQUEST_FAILED") from exc
        if type(response_body) is not bytes or len(response_body) > MAX_PROVIDER_RESPONSE_BYTES:
            raise SensorDocumentError("AI_PROVIDER_RESPONSE_TOO_LARGE")
        try:
            decoded = response_body.decode("utf-8")
            response = ProviderExtractionResult.model_validate(
                json.loads(decoded, object_pairs_hook=_reject_duplicate_json)
            )
        except Exception as exc:
            raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID") from exc
        return response

    def extract_batch(
        self,
        *,
        documents: tuple[SensorDocument, ...],
        contents: tuple[bytes, ...],
    ) -> ProviderExtractionResult:
        if (
            type(documents) is not tuple
            or type(contents) is not tuple
            or not MIN_BATCH_ITEMS <= len(documents) <= MAX_BATCH_ITEMS
            or len(documents) != len(contents)
        ):
            raise SensorDocumentError("DOCUMENT_BATCH_COUNT_INVALID")
        first_document = documents[0]
        if any(
            document.organization_id != first_document.organization_id
            or document.template_id != first_document.template_id
            or document.hardware_revision != first_document.hardware_revision
            for document in documents
        ):
            raise SensorDocumentError("DOCUMENT_BATCH_SCOPE_INVALID")
        batch_payload = []
        total = 0
        for document, content in zip(documents, contents, strict=True):
            if (
                type(content) is not bytes
                or len(content) != document.size_bytes
                or hashlib.sha256(content).hexdigest() != document.sha256
                or document.state != DocumentState.READY
                or not document.media_type.startswith("image/")
            ):
                raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
            total += len(content)
            if total > MAX_DOCUMENT_BYTES:
                raise SensorDocumentError("DOCUMENT_BATCH_SIZE_INVALID")
            batch_payload.append(
                {
                    "document_id": str(document.document_id),
                    "sha256": document.sha256,
                    "media_type": document.media_type,
                    "content_base64": base64.b64encode(content).decode("ascii"),
                }
            )
        try:
            token = self.token_loader(self.token_file)
        except Exception as exc:
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE") from exc
        if type(token) is not str:
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        token = token.strip()
        if not 1 <= len(token) <= 4096 or any(
            ord(character) < 33 or ord(character) > 126 for character in token
        ):
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE")
        request_body = encoded(
            {
                "schema": "HH-SENSOR-DOCUMENT-BATCH-V1",
                "template_id": first_document.template_id,
                "hardware_revision": first_document.hardware_revision,
                "documents": batch_payload,
            }
        )
        try:
            response_body = self.transport(
                self.origin,
                token,
                request_body,
                self.timeout_seconds,
            )
        except SensorDocumentError:
            raise
        except Exception as exc:
            raise SensorDocumentError("AI_PROVIDER_REQUEST_FAILED") from exc
        if type(response_body) is not bytes or len(response_body) > MAX_PROVIDER_RESPONSE_BYTES:
            raise SensorDocumentError("AI_PROVIDER_RESPONSE_TOO_LARGE")
        try:
            decoded = response_body.decode("utf-8")
            return ProviderExtractionResult.model_validate(
                json.loads(decoded, object_pairs_hook=_reject_duplicate_json)
            )
        except SensorDocumentError:
            raise
        except Exception as exc:
            raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID") from exc


@dataclass(frozen=True, slots=True)
class ValidatedUpload:
    request: DocumentUploadRequest
    content: bytes
    media_type: str
    sha256: str
    state: str
    quarantine_reason: str | None
    validation_label: str


def _safe_json(value: object, *, depth: int = 0) -> object:
    if depth > 12:
        raise ValueError("EXTRACTION_JSON_TOO_DEEP")
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if not -(1 << 63) <= value <= (1 << 63) - 1:
            raise ValueError("EXTRACTION_INTEGER_OUT_OF_RANGE")
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("EXTRACTION_NUMBER_NOT_FINITE")
        return value
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("EXTRACTION_JSON_KEY_INVALID")
            normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
            if normalized in _FORBIDDEN_PROVIDER_KEYS:
                raise ValueError("EXTRACTION_UNSAFE_FIELD")
            result[key] = _safe_json(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_safe_json(item, depth=depth + 1) for item in value]
    raise ValueError("EXTRACTION_JSON_VALUE_INVALID")


def _reject_duplicate_json(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, item in pairs:
        if key in result:
            raise ValueError("EXTRACTION_DUPLICATE_JSON_KEY")
        result[key] = item
    return result


def _decode_base64(value: str) -> bytes:
    if type(value) is not str or not value or any(character.isspace() for character in value):
        raise SensorDocumentError("DOCUMENT_BASE64_INVALID")
    try:
        content = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SensorDocumentError("DOCUMENT_BASE64_INVALID") from exc
    if not 1 <= len(content) <= MAX_DOCUMENT_BYTES:
        raise SensorDocumentError("DOCUMENT_SIZE_INVALID")
    return content


def _detect_media_type(content: bytes) -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"):
        return "image/jpeg"
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"PK\x03\x04"):
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    raise SensorDocumentError("DOCUMENT_SIGNATURE_INVALID")


def _validate_png_structure(content: bytes) -> None:
    if len(content) < 33 or not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
    position = 8
    saw_ihdr = False
    saw_idat = False
    saw_iend = False
    while position + 12 <= len(content):
        length = int.from_bytes(content[position : position + 4], "big")
        chunk_type = content[position + 4 : position + 8]
        end = position + 12 + length
        if length > len(content) or end > len(content):
            raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
        chunk = content[position + 8 : position + 8 + length]
        stored_crc = int.from_bytes(content[position + 8 + length : end], "big")
        if zlib.crc32(chunk_type + chunk) & 0xFFFFFFFF != stored_crc:
            raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
        if not saw_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
            width = int.from_bytes(chunk[0:4], "big")
            height = int.from_bytes(chunk[4:8], "big")
            if (
                not 1 <= width <= MAX_IMAGE_DIMENSION
                or not 1 <= height <= MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise SensorDocumentError("DOCUMENT_IMAGE_DIMENSIONS_INVALID")
            saw_ihdr = True
        if chunk_type == b"IDAT":
            saw_idat = True
        if chunk_type == b"IEND":
            if length != 0 or not saw_ihdr or not saw_idat or end != len(content):
                raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
            saw_iend = True
            break
        position = end
    if not saw_iend:
        raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")


def _validate_jpeg_structure(content: bytes) -> None:
    if len(content) < 4 or not content.startswith(b"\xff\xd8\xff") or not content.endswith(b"\xff\xd9"):
        raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
    position = 2
    while position < len(content) - 2:
        if content[position] != 0xFF:
            position += 1
            continue
        while position < len(content) and content[position] == 0xFF:
            position += 1
        if position >= len(content):
            break
        marker = content[position]
        position += 1
        if marker in (0xD8, 0xD9):
            continue
        if marker == 0xDA:
            # Entropy-coded data may contain arbitrary marker-like bytes; the
            # bounded end marker and an earlier SOF are sufficient here.
            break
        if marker == 0x00 or position + 2 > len(content):
            raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
        length = int.from_bytes(content[position : position + 2], "big")
        if length < 2 or position + length > len(content):
            raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
        if marker in {
            *range(0xC0, 0xC4),
            *range(0xC5, 0xC8),
            *range(0xC9, 0xCC),
            *range(0xCD, 0xD0),
        }:
            if length < 7:
                raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")
            height = int.from_bytes(content[position + 3 : position + 5], "big")
            width = int.from_bytes(content[position + 5 : position + 7], "big")
            if (
                not 1 <= width <= MAX_IMAGE_DIMENSION
                or not 1 <= height <= MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise SensorDocumentError("DOCUMENT_IMAGE_DIMENSIONS_INVALID")
            return
        # ``length`` includes its two-byte length field; ``position`` points
        # at that field, so advancing by ``length`` reaches the next marker.
        position += length
    raise SensorDocumentError("DOCUMENT_IMAGE_STRUCTURE_INVALID")


def _validate_image_structure(content: bytes, media_type: str) -> None:
    if media_type == "image/png":
        _validate_png_structure(content)
    elif media_type == "image/jpeg":
        _validate_jpeg_structure(content)


def validate_upload(request: DocumentUploadRequest) -> ValidatedUpload:
    content = _decode_base64(request.content_base64)
    media_type = _detect_media_type(content)
    if media_type.startswith("image/"):
        _validate_image_structure(content, media_type)
    suffix = Path(request.filename).suffix.casefold()
    expected_suffixes = {
        "image/png": {".png"},
        "image/jpeg": {".jpg", ".jpeg"},
        "application/pdf": {".pdf"},
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {".docx"},
    }
    if suffix not in expected_suffixes[media_type]:
        raise SensorDocumentError("DOCUMENT_EXTENSION_SIGNATURE_MISMATCH")
    if request.declared_media_type is not None and request.declared_media_type != media_type:
        raise SensorDocumentError("DOCUMENT_MEDIA_TYPE_SIGNATURE_MISMATCH")
    state = "READY" if media_type in {"image/png", "image/jpeg"} else "QUARANTINED"
    reason = None if state == "READY" else "PARSER_UNSUPPORTED"
    validation_label = (
        "STRUCTURE_VALIDATED_NOT_SCANNED" if state == "READY" else "QUARANTINED_PARSER_UNSUPPORTED"
    )
    return ValidatedUpload(
        request=request,
        content=content,
        media_type=media_type,
        sha256=hashlib.sha256(content).hexdigest(),
        state=state,
        quarantine_reason=reason,
        validation_label=validation_label,
    )


def build_reviewable_draft(
    *,
    document: SensorDocument,
    result: ProviderExtractionResult,
    requested_by: UUID,
) -> TemplateDraftInput:
    """Bind provider output to server-held document evidence and draft-only state."""

    source_ref = f"sensor-document:{document.document_id}"
    evidence = TemplateEvidence(
        evidence_id=uuid5(NAMESPACE_URL, source_ref),
        kind="IMAGE" if document.media_type.startswith("image/") else "DATASHEET",
        source_ref=source_ref,
        sha256=document.sha256,
        locator="local-rule-extraction-unverified"
        if result._local_only
        else "provider-extraction-unverified",
        excerpt="\n".join(
            f"[{'LOCAL_RULES_UNVERIFIED' if result._local_only else 'MODEL_UNVERIFIED'}] {item}"
            for item in result.excerpts
        ),
    )
    unresolved_issues = tuple(result.unresolved_issues)
    review_issue = (
        "本地规则整理结果须对照原文审核，尚未完成现场验证。"
        if result._local_only
        else MODEL_EXCERPTS_UNVERIFIED
    )
    if result.excerpts and review_issue not in unresolved_issues:
        unresolved_issues += (review_issue,)
    try:
        return TemplateDraftInput.from_extraction(
            organization_id=document.organization_id,
            template_id=document.template_id,
            manufacturer=UNKNOWN_MANUFACTURER,
            model_name=document.template_id,
            hardware_revision=document.hardware_revision,
            protocol="MODBUS_RTU",
            source_ref=source_ref,
            candidate=result.candidate,
            evidence=(evidence,),
            unresolved_issues=unresolved_issues,
            sample_frames=(),
            description=f"说明书抽取草稿；原始文档由服务器保存，申请人 {requested_by}。",
        )
    except (ValueError, TemplateCatalogError) as exc:
        raise SensorDocumentError("EXTRACTION_DRAFT_INVALID") from exc


def build_reviewable_batch_draft(
    *,
    batch: SensorDocumentBatch,
    result: ProviderExtractionResult,
    requested_by: UUID,
) -> TemplateDraftInput:
    """Bind one batch result to every server-held page hash, draft-only."""

    if (
        not MIN_BATCH_ITEMS <= len(batch.documents) <= MAX_BATCH_ITEMS
        or len(batch.documents) != batch.item_count
        or batch.documents[0].organization_id != batch.organization_id
        or any(
            document.organization_id != batch.organization_id
            or document.template_id != batch.template_id
            or document.hardware_revision != batch.hardware_revision
            or document.state != DocumentState.READY
            for document in batch.documents
        )
    ):
        raise SensorDocumentError("DOCUMENT_BATCH_SCOPE_INVALID")
    source_ref = f"sensor-document-batch:{batch.batch_id}"
    evidence = tuple(
        TemplateEvidence(
            evidence_id=uuid5(NAMESPACE_URL, f"sensor-document:{document.document_id}"),
            kind="IMAGE",
            source_ref=f"sensor-document:{document.document_id}",
            sha256=document.sha256,
            locator=f"provider-extraction-unverified-page-{index}",
            excerpt="\n".join(f"[MODEL_UNVERIFIED][PAGE {index}] {item}" for item in result.excerpts),
        )
        for index, document in enumerate(batch.documents, start=1)
    )
    unresolved_issues = tuple(result.unresolved_issues)
    if result.excerpts and MODEL_EXCERPTS_UNVERIFIED not in unresolved_issues:
        unresolved_issues += (MODEL_EXCERPTS_UNVERIFIED,)
    try:
        return TemplateDraftInput.from_extraction(
            organization_id=batch.organization_id,
            template_id=batch.template_id,
            manufacturer=UNKNOWN_MANUFACTURER,
            model_name=batch.template_id,
            hardware_revision=batch.hardware_revision,
            protocol="MODBUS_RTU",
            source_ref=source_ref,
            candidate=result.candidate,
            evidence=evidence,
            unresolved_issues=unresolved_issues,
            sample_frames=(),
            description=f"多页说明书抽取草稿；原始文档由服务器保存，申请人 {requested_by}。",
        )
    except (ValueError, TemplateCatalogError) as exc:
        raise SensorDocumentError("EXTRACTION_DRAFT_INVALID") from exc


class ExtractionWorker:
    """Claim/retry worker coordinator; it never waits in an HTTP request."""

    def __init__(
        self,
        repository,
        *,
        provider: DocumentExtractionProvider | None = None,
        content_reader: Callable[[UUID], bytes] | None = None,
        draft_sink: Callable[[TemplateDraftInput, UUID], object] | None = None,
        worker_id: str = "sensor-document-worker",
        metric_catalog_loader: Callable[[], MetricCatalogSnapshot] | None = None,
    ) -> None:
        if metric_catalog_loader is None and getattr(repository, "requires_metric_catalog", False) is True:
            raise ValueError("METRIC_CATALOG_LOADER_REQUIRED")
        self.repository = repository
        self.provider = provider
        self.content_reader = content_reader
        self.draft_sink = draft_sink
        self.worker_id = worker_id
        self.metric_catalog_loader = metric_catalog_loader

    def _mark_provider_context(self, job: ExtractionJob) -> None:
        marker = getattr(self.repository, "mark_provider_context", None)
        provider_code = getattr(self.provider, "provider_code", None)
        if not callable(marker):
            return
        if type(provider_code) is not str:
            raise SensorDocumentError("EXTRACTION_PROVIDER_CODE_INVALID")
        provider_model = getattr(self.provider, "model", None)
        if provider_model is not None and type(provider_model) is not str:
            raise SensorDocumentError("EXTRACTION_PROVIDER_MODEL_INVALID")
        marker(
            job.job_id,
            job.attempts,
            job.lease_token,
            provider_code,
            provider_model,
        )

    def _run_batch(self, job: ExtractionJob) -> object:
        if self.provider is None:
            self.repository.fail_claimed_extraction(
                job.job_id,
                job.attempts,
                job.lease_token,
                "AI_NOT_CONFIGURED",
                retryable=False,
            )
            raise SensorDocumentError("AI_NOT_CONFIGURED")
        if (
            not callable(getattr(self.repository, "get_claimed_batch", None))
            or not callable(getattr(self.repository, "complete_claimed_batch", None))
            or not callable(getattr(self.provider, "extract_batch", None))
        ):
            self.repository.fail_claimed_extraction(
                job.job_id,
                job.attempts,
                job.lease_token,
                "DOCUMENT_BATCH_PROVIDER_UNSUPPORTED",
                retryable=False,
            )
            raise SensorDocumentError("DOCUMENT_BATCH_PROVIDER_UNSUPPORTED")
        try:
            raw_batch, contents = self.repository.get_claimed_batch(job.job_id, job.attempts, job.lease_token)
            batch = SensorDocumentBatch.model_validate(raw_batch)
            if type(contents) is not tuple or len(contents) != len(batch.documents):
                raise SensorDocumentError("DOCUMENT_BATCH_CONTENT_INVALID")
            if sum(len(content) for content in contents) != batch.total_bytes:
                raise SensorDocumentError("DOCUMENT_BATCH_CONTENT_INVALID")
            for document, content in zip(batch.documents, contents, strict=True):
                if (
                    document.state != DocumentState.READY
                    or not document.media_type.startswith("image/")
                    or type(content) is not bytes
                    or len(content) != document.size_bytes
                    or hashlib.sha256(content).hexdigest() != document.sha256
                ):
                    raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
            self._mark_provider_context(job)
            # 计量：模型回了但草稿建不出来记 REJECTED；本地解析不发请求就没有记录。
            with billing_call(
                "SENSOR_DOCUMENT",
                tenant_id=str(job.organization_id),
                source_id=str(job.job_id),
                attempt=job.attempts,
            ):
                result = self.provider.extract_batch(
                    documents=batch.documents,
                    contents=contents,
                )
                if not isinstance(result, ProviderExtractionResult):
                    result = ProviderExtractionResult.model_validate(result)
                draft = build_reviewable_batch_draft(
                    batch=batch,
                    result=result,
                    requested_by=job.requested_by,
                )
            return self.repository.complete_claimed_batch(
                job.job_id,
                job.attempts,
                job.lease_token,
                draft,
                provider_code=getattr(self.provider, "provider_code", None),
            )
        except SensorDocumentError as error:
            self.repository.fail_claimed_extraction(
                job.job_id, job.attempts, job.lease_token, error.reason_code, retryable=False
            )
            raise
        except MetadataRepositoryError:
            raise
        except ValidationError as error:
            self.repository.fail_claimed_extraction(
                job.job_id,
                job.attempts,
                job.lease_token,
                "EXTRACTION_RESULT_INVALID",
                retryable=False,
            )
            raise SensorDocumentError("EXTRACTION_RESULT_INVALID") from error
        except Exception as error:
            self.repository.fail_claimed_extraction(
                job.job_id,
                job.attempts,
                job.lease_token,
                "EXTRACTION_PROVIDER_FAILED",
                retryable=True,
            )
            raise SensorDocumentError("EXTRACTION_PROVIDER_FAILED") from error

    def run_once(self) -> object | None:
        claimed = self.repository.claim_extraction_job(self.worker_id)
        if claimed is None:
            return None
        job = ExtractionJob.model_validate(claimed)
        try:
            snapshot = self.metric_catalog_loader() if self.metric_catalog_loader else legacy_snapshot()
            if not isinstance(snapshot, MetricCatalogSnapshot):
                raise ValueError("METRIC_CATALOG_SNAPSHOT_REQUIRED")
        except Exception as error:
            # 目录不可读是可重试依赖故障；不调用provider，也不沿用旧HTTP快照。
            if hasattr(self.repository, "fail_claimed_extraction"):
                self.repository.fail_claimed_extraction(
                    job.job_id, job.attempts, job.lease_token, "METRIC_CATALOG_UNAVAILABLE", retryable=True
                )
            else:
                self.repository.fail_extraction_job(job.job_id, "METRIC_CATALOG_UNAVAILABLE", retryable=True)
            raise MetadataRepositoryError(
                503, "METRIC_CATALOG_UNAVAILABLE", "指标目录暂时不可用。"
            ) from error
        with catalog_scope(snapshot):
            return self._run_claimed(job)

    def _run_claimed(self, job: ExtractionJob) -> object:
        if job.batch_id is not None:
            return self._run_batch(job)
        if self.provider is None:
            if hasattr(self.repository, "fail_claimed_extraction"):
                self.repository.fail_claimed_extraction(
                    job.job_id,
                    job.attempts,
                    job.lease_token,
                    "AI_NOT_CONFIGURED",
                    retryable=False,
                )
            else:
                self.repository.fail_extraction_job(job.job_id, "AI_NOT_CONFIGURED", retryable=False)
            raise SensorDocumentError("AI_NOT_CONFIGURED")
        if self.content_reader is None and not hasattr(self.repository, "get_claimed_document"):
            if hasattr(self.repository, "fail_claimed_extraction"):
                self.repository.fail_claimed_extraction(
                    job.job_id,
                    job.attempts,
                    job.lease_token,
                    "DOCUMENT_CONTENT_READER_UNAVAILABLE",
                    retryable=False,
                )
            else:
                self.repository.fail_extraction_job(
                    job.job_id, "DOCUMENT_CONTENT_READER_UNAVAILABLE", retryable=False
                )
            raise SensorDocumentError("DOCUMENT_CONTENT_READER_UNAVAILABLE")
        try:
            if hasattr(self.repository, "get_claimed_document"):
                document, content = self.repository.get_claimed_document(
                    job.job_id, job.attempts, job.lease_token
                )
                document = SensorDocument.model_validate(document)
            else:
                raw_document = self.repository.get_document(str(job.document_id))
                document = SensorDocument.model_validate(raw_document)
                if document.state != "READY" and not (
                    document.state == "QUARANTINED"
                    and document.quarantine_reason == "PARSER_UNSUPPORTED"
                    and document.media_type
                    in {
                        "application/pdf",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    }
                ):
                    self.repository.fail_extraction_job(
                        job.job_id, "DOCUMENT_PARSER_UNSUPPORTED", retryable=False
                    )
                    raise SensorDocumentError("DOCUMENT_PARSER_UNSUPPORTED")
                content = self.content_reader(document.document_id)
            if document.state != "READY" and not (
                document.state == "QUARANTINED"
                and document.quarantine_reason == "PARSER_UNSUPPORTED"
                and document.media_type
                in {
                    "application/pdf",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                }
            ):
                raise SensorDocumentError("DOCUMENT_PARSER_UNSUPPORTED")
            if type(content) is not bytes or len(content) != document.size_bytes:
                raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
            if hashlib.sha256(content).hexdigest() != document.sha256:
                raise SensorDocumentError("DOCUMENT_CONTENT_INTEGRITY_FAILED")
            if job.processing_profile is not None and job.processing_profile != getattr(
                self.provider, "cache_profile", None
            ):
                raise SensorDocumentError("EXTRACTION_PROFILE_MISMATCH")
            self._mark_provider_context(job)
            # 计量：模型回了但草稿建不出来记 REJECTED；本地解析不发请求就没有记录。
            with billing_call(
                "SENSOR_DOCUMENT",
                tenant_id=str(job.organization_id),
                source_id=str(job.job_id),
                attempt=job.attempts,
            ):
                result = self.provider.extract(document=document, content=content)
                if not isinstance(result, ProviderExtractionResult):
                    result = ProviderExtractionResult.model_validate(result)
                draft = build_reviewable_draft(
                    document=document, result=result, requested_by=job.requested_by
                )
            # A service-RPC worker only persists the durable payload.  A
            # draft sink is retained for the older in-process/admin adapter
            # and test seam, where the caller explicitly owns draft creation.
            if self.draft_sink is not None and not hasattr(self.repository, "complete_claimed_extraction"):
                draft_result = self.draft_sink(draft, job.requested_by)
                draft_id = str(draft_result.get("draft_id")) if isinstance(draft_result, Mapping) else None
            else:
                draft_result = None
                draft_id = None
            if hasattr(self.repository, "complete_claimed_extraction"):
                return self.repository.complete_claimed_extraction(
                    job.job_id,
                    job.attempts,
                    job.lease_token,
                    draft,
                    draft_id=draft_id,
                    provider_code=getattr(self.provider, "provider_code", None),
                )
            return self.repository.complete_extraction_job(
                job.job_id,
                draft,
                draft_id=draft_id,
                provider_code=getattr(self.provider, "provider_code", None),
            )
        except SensorDocumentError as error:
            if hasattr(self.repository, "fail_claimed_extraction"):
                self.repository.fail_claimed_extraction(
                    job.job_id, job.attempts, job.lease_token, error.reason_code, retryable=False
                )
            else:
                self.repository.fail_extraction_job(job.job_id, error.reason_code, retryable=False)
            raise
        except MetadataRepositoryError:
            # A lost/expired lease or scoped RPC failure must not be converted
            # into a new failure write using the same stale lease.
            raise
        except ValidationError as error:
            if hasattr(self.repository, "fail_claimed_extraction"):
                self.repository.fail_claimed_extraction(
                    job.job_id,
                    job.attempts,
                    job.lease_token,
                    "EXTRACTION_RESULT_INVALID",
                    retryable=False,
                )
            else:
                self.repository.fail_extraction_job(job.job_id, "EXTRACTION_RESULT_INVALID", retryable=False)
            raise SensorDocumentError("EXTRACTION_RESULT_INVALID") from error
        except Exception as error:
            if hasattr(self.repository, "fail_claimed_extraction"):
                self.repository.fail_claimed_extraction(
                    job.job_id,
                    job.attempts,
                    job.lease_token,
                    "EXTRACTION_PROVIDER_FAILED",
                    retryable=True,
                )
            else:
                self.repository.fail_extraction_job(job.job_id, "EXTRACTION_PROVIDER_FAILED", retryable=True)
            raise SensorDocumentError("EXTRACTION_PROVIDER_FAILED") from error


__all__ = [
    "BatchDocumentExtractionProvider",
    "BatchExtractionRequest",
    "DocumentExtractionProvider",
    "DocumentBatchUploadRequest",
    "DocumentModel",
    "DocumentEvidence",
    "DocumentState",
    "DocumentUploadRequest",
    "ExtractionJob",
    "ExtractionRequest",
    "ExtractionState",
    "ExtractionWorker",
    "FixedVisionProvider",
    "MAX_BATCH_ITEMS",
    "MAX_DOCUMENT_BYTES",
    "MIN_BATCH_ITEMS",
    "MODEL_EXCERPTS_UNVERIFIED",
    "ProviderExtractionResult",
    "SensorDocument",
    "SensorDocumentBatch",
    "SensorDocumentError",
    "ValidatedUpload",
    "VisionTransport",
    "build_reviewable_draft",
    "build_reviewable_batch_draft",
    "validate_upload",
]
