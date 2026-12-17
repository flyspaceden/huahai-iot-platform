"""Typed sensor-template drafts, evidence and publication validation.

This module is deliberately persistence- and transport-neutral.  It accepts
structured draft data produced by a person or a future extraction service;
there is no OCR provider, network fetch, code execution, or device access
here.  A draft is not executable until publication validates the reviewed
``Template`` model and every supplied Modbus sample frame.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from huahai_iot.sensor_configuration import MAX_BIGINT, ConfigurationError, Template, decode_block, encoded

CatalogIdentifier = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
Digest = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
Revision = Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]

_HEX_RE = re.compile(r"^[0-9a-fA-F]+(?:[\s:][0-9a-fA-F]+)*$")
_FORBIDDEN_JSON_KEYS = frozenset(
    {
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
        "file_path",
        "password",
        "secret",
        "token",
        "credential",
        "control_key",
        "private_key",
        "api_key",
    }
)


class TemplateCatalogError(ValueError):
    """Stable, non-secret domain failure for draft/publication operations."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _safe_json(value: object, *, depth: int = 0) -> object:
    """Copy bounded JSON data and reject executable/secret-shaped fields."""

    if depth > 12:
        raise ValueError("DRAFT_JSON_TOO_DEEP")
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if not -(1 << 63) <= value <= (1 << 63) - 1:
            raise ValueError("DRAFT_INTEGER_OUT_OF_RANGE")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("DRAFT_NUMBER_NOT_FINITE")
        return value
    if isinstance(value, Mapping):
        copied: dict[str, object] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("DRAFT_JSON_KEY_INVALID")
            normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
            if normalized in {re.sub(r"[^a-z0-9]", "", field) for field in _FORBIDDEN_JSON_KEYS}:
                raise ValueError("DRAFT_UNSAFE_FIELD")
            copied[key] = _safe_json(item, depth=depth + 1)
        return copied
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return [_safe_json(item, depth=depth + 1) for item in value]
    raise ValueError("DRAFT_JSON_VALUE_INVALID")


def _candidate_value(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("DRAFT_CANDIDATE_OBJECT_REQUIRED")
    copied = _safe_json(value)
    if not isinstance(copied, dict):  # pragma: no cover - guarded above
        raise ValueError("DRAFT_CANDIDATE_OBJECT_REQUIRED")
    if len(encoded(copied)) > 32768:
        raise ValueError("DRAFT_CANDIDATE_TOO_LARGE")
    return copied


class TemplateEvidence(CatalogModel):
    """A retained reference to source material, never the secret/file body."""

    # Stable client/job-generated identity is required for HTTP retry hashing.
    # Generating a new UUID while parsing the same request breaks idempotency.
    evidence_id: UUID
    kind: Literal["DATASHEET", "PDF", "DOCX", "IMAGE", "MANUAL", "RAW_FRAME", "OTHER"]
    source_ref: Annotated[StrictStr, Field(min_length=1, max_length=512)]
    sha256: Digest
    locator: Annotated[StrictStr, Field(max_length=256)] = ""
    excerpt: Annotated[StrictStr, Field(max_length=2048)] = ""


class SampleFrame(CatalogModel):
    """A full Modbus response frame retained for offline publication checks."""

    sample_id: CatalogIdentifier
    block_id: CatalogIdentifier
    raw_hex: Annotated[StrictStr, Field(min_length=10, max_length=512)]
    address: Annotated[StrictInt, Field(ge=1, le=247)] | None = None
    source_evidence_id: UUID | None = None

    @field_validator("raw_hex")
    @classmethod
    def normalize_hex(cls, value: str) -> str:
        if not value.isascii() or not _HEX_RE.fullmatch(value.strip()):
            raise ValueError("SAMPLE_FRAME_HEX_INVALID")
        try:
            raw = bytes.fromhex(value.replace(":", " "))
        except ValueError as exc:
            raise ValueError("SAMPLE_FRAME_HEX_INVALID") from exc
        if len(raw) < 5 or len(raw) > 255:
            raise ValueError("SAMPLE_FRAME_LENGTH_INVALID")
        return raw.hex()


# 库里厂家不能是空的，没识别出来先存这几个字；页面显示成空，发布和加到平台名单都不收
UNKNOWN_MANUFACTURER = "待人工确认"
MANUFACTURER_REQUIRED_TEXT = "请填厂家，没有标注就写未标注厂家"


def manufacturer_missing(value: object) -> bool:
    return str(value or "").strip() in {"", UNKNOWN_MANUFACTURER}


class TemplateDraftInput(CatalogModel):
    """Person/import supplied draft payload; it may remain incomplete."""

    organization_id: UUID
    template_id: CatalogIdentifier
    manufacturer: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    model_name: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    hardware_revision: Annotated[StrictStr, Field(max_length=128)] | None = None
    protocol: Literal["MODBUS_RTU"] = "MODBUS_RTU"
    source_ref: Annotated[StrictStr, Field(min_length=1, max_length=512)]
    description: Annotated[StrictStr, Field(max_length=2048)] = ""
    candidate: dict[str, object] | None = None
    evidence: Annotated[tuple[TemplateEvidence, ...], Field(max_length=64)] = ()
    unresolved_issues: Annotated[
        tuple[Annotated[StrictStr, Field(min_length=1, max_length=512)], ...],
        Field(max_length=64),
    ] = ()
    sample_frames: Annotated[tuple[SampleFrame, ...], Field(max_length=64)] = ()

    _validate_candidate = field_validator("candidate", mode="before")(_candidate_value)

    @field_validator("unresolved_issues")
    @classmethod
    def validate_issues(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("DUPLICATE_UNRESOLVED_ISSUE")
        return value

    @model_validator(mode="after")
    def validate_evidence_and_samples(self) -> TemplateDraftInput:
        evidence_ids = [item.evidence_id for item in self.evidence]
        sample_ids = [item.sample_id for item in self.sample_frames]
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("DUPLICATE_EVIDENCE_ID")
        if len(set(sample_ids)) != len(sample_ids):
            raise ValueError("DUPLICATE_SAMPLE_ID")
        return self

    @classmethod
    def from_extraction(
        cls,
        *,
        organization_id: UUID,
        template_id: str,
        manufacturer: str,
        model_name: str,
        source_ref: str,
        candidate: Mapping[str, object] | None = None,
        evidence: Sequence[TemplateEvidence] = (),
        unresolved_issues: Sequence[str] = (),
        sample_frames: Sequence[SampleFrame] = (),
        hardware_revision: str | None = None,
        protocol: Literal["MODBUS_RTU"] = "MODBUS_RTU",
        description: str = "",
    ) -> TemplateDraftInput:
        """Construct a draft from a future extractor without invoking it."""

        return cls(
            organization_id=organization_id,
            template_id=template_id,
            manufacturer=manufacturer,
            model_name=model_name,
            hardware_revision=hardware_revision,
            protocol=protocol,
            source_ref=source_ref,
            description=description,
            candidate=dict(candidate) if candidate is not None else None,
            evidence=tuple(evidence),
            unresolved_issues=tuple(unresolved_issues),
            sample_frames=tuple(sample_frames),
        )


class TemplateDraft(TemplateDraftInput):
    """Persisted draft record returned by the catalog repository."""

    draft_id: UUID
    created_by: UUID
    revision: Revision = 1
    status: Literal["DRAFT", "PUBLISHED", "REJECTED"] = "DRAFT"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    published_version: Revision | None = None
    published_at: datetime | None = None
    published_by: UUID | None = None


class TemplateDraftUpdate(TemplateDraftInput):
    """Complete editable draft body plus its optimistic revision precondition."""

    expected_revision: Revision


class TemplatePublishRequest(CatalogModel):
    draft_id: UUID
    expected_revision: Revision
    confirmed: StrictBool


class PublishedTemplate(CatalogModel):
    organization_id: UUID
    template_id: CatalogIdentifier
    version: Revision
    manufacturer: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    model_name: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    hardware_revision: Annotated[StrictStr, Field(max_length=128)] | None = None
    protocol: Literal["MODBUS_RTU"] = "MODBUS_RTU"
    template: Template
    template_hash: Digest
    evidence: Annotated[tuple[TemplateEvidence, ...], Field(max_length=64)] = ()
    source_draft_id: UUID
    published_by: UUID
    published_at: datetime


_DRAFT_INPUT_FIELDS = (
    "organization_id",
    "template_id",
    "manufacturer",
    "model_name",
    "hardware_revision",
    "protocol",
    "source_ref",
    "description",
    "candidate",
    "evidence",
    "unresolved_issues",
    "sample_frames",
)


def canonical_template(template: Template) -> dict[str, object]:
    """Canonical detached template content used by registry and config checks."""

    value = template.model_dump(mode="json")
    value["blocks"] = sorted(value["blocks"], key=lambda item: item["block_id"])
    value["outputs"] = sorted(value["outputs"], key=lambda item: item["channel_key"])
    return value


def canonical_template_bytes(template: Template) -> bytes:
    return encoded(canonical_template(template))


def template_sha256(template: Template) -> str:
    return hashlib.sha256(canonical_template_bytes(template)).hexdigest()


def modbus_crc16(data: bytes) -> bytes:
    """Return the Modbus RTU low-byte/high-byte CRC representation."""

    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0xA001 if value & 1 else value >> 1
    return bytes((value & 0xFF, value >> 8))


def validate_sample_frame(template: Template, sample: SampleFrame) -> dict[str, float]:
    """Verify CRC/header/length and decode one full response frame."""

    raw = bytes.fromhex(sample.raw_hex)
    if len(raw) < 5 or modbus_crc16(raw[:-2]) != raw[-2:]:
        raise TemplateCatalogError("SAMPLE_FRAME_CRC_INVALID")
    block = next((item for item in template.blocks if item.block_id == sample.block_id), None)
    if block is None:
        raise TemplateCatalogError("SAMPLE_FRAME_BLOCK_UNKNOWN")
    if sample.address is not None and raw[0] != sample.address:
        raise TemplateCatalogError("SAMPLE_FRAME_ADDRESS_MISMATCH")
    if not 1 <= raw[0] <= 247 or raw[1] != block.function:
        raise TemplateCatalogError("SAMPLE_FRAME_HEADER_INVALID")
    expected_length = 5 + block.count * 2
    if raw[2] != block.count * 2 or len(raw) != expected_length:
        raise TemplateCatalogError("SAMPLE_FRAME_LENGTH_INVALID")
    try:
        return decode_block(template, sample.block_id, raw[3:-2])
    except (ConfigurationError, ValueError, struct.error) as exc:
        raise TemplateCatalogError("SAMPLE_FRAME_DECODE_INVALID") from exc


def validate_draft_for_publish(draft: TemplateDraft | TemplateDraftInput) -> Template:
    """Fail closed unless a complete, evidence-backed, decodable template exists."""

    if isinstance(draft, TemplateDraft) and draft.status != "DRAFT":
        raise TemplateCatalogError("TEMPLATE_DRAFT_NOT_PUBLISHABLE")
    if draft.unresolved_issues:
        raise TemplateCatalogError("DRAFT_UNRESOLVED_ISSUES")
    if manufacturer_missing(draft.manufacturer):
        raise TemplateCatalogError("DRAFT_MANUFACTURER_REQUIRED")
    if not draft.evidence:
        raise TemplateCatalogError("DRAFT_EVIDENCE_REQUIRED")
    if draft.candidate is None:
        raise TemplateCatalogError("DRAFT_TEMPLATE_MISSING")
    try:
        template = Template.model_validate(draft.candidate)
    except Exception as exc:
        raise TemplateCatalogError("TEMPLATE_INVALID") from exc
    if template.template_id != draft.template_id:
        raise TemplateCatalogError("TEMPLATE_ID_MISMATCH")
    if template.source_ref != draft.source_ref:
        raise TemplateCatalogError("TEMPLATE_SOURCE_MISMATCH")
    if not draft.sample_frames:
        raise TemplateCatalogError("DRAFT_SAMPLE_REQUIRED")
    covered = set()
    for sample in draft.sample_frames:
        validate_sample_frame(template, sample)
        covered.add(sample.block_id)
    if {block.block_id for block in template.blocks} - covered:
        raise TemplateCatalogError("DRAFT_SAMPLE_BLOCK_MISSING")
    return template


def draft_payload(draft: TemplateDraftInput) -> dict[str, object]:
    """Return the JSON-safe payload persisted by the catalog RPC."""

    dumped = draft.model_dump(mode="json")
    # TemplateDraftUpdate/TemplateDraft are subclasses used at API/repository
    # boundaries.  Never let their optimistic or persisted bookkeeping fields
    # leak into the write RPC payload.
    value = {key: dumped[key] for key in _DRAFT_INPUT_FIELDS}
    value["unresolved_issues"] = [issue for issue in value["unresolved_issues"] if issue.strip() != "无"]
    # A valid candidate is stored canonically, so publication can compare the
    # exact bytes/hash without allowing list ordering to become mutable state.
    if draft.candidate is not None:
        try:
            value["candidate"] = canonical_template(Template.model_validate(draft.candidate))
        except Exception:
            # Incomplete drafts remain importable and retain their original
            # structured candidate for later human correction.
            value["candidate"] = draft.candidate
    return value


__all__ = [
    "MANUFACTURER_REQUIRED_TEXT",
    "UNKNOWN_MANUFACTURER",
    "CatalogIdentifier",
    "PublishedTemplate",
    "SampleFrame",
    "TemplateCatalogError",
    "TemplateDraft",
    "TemplateDraftInput",
    "TemplateDraftUpdate",
    "TemplateEvidence",
    "TemplatePublishRequest",
    "canonical_template",
    "canonical_template_bytes",
    "draft_payload",
    "manufacturer_missing",
    "modbus_crc16",
    "template_sha256",
    "validate_draft_for_publish",
    "validate_sample_frame",
]
