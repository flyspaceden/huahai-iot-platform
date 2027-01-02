"""多样本机构资料的新契约；旧 LabSave 及旧命令摘要保持原样。"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from . import models as m
from .lab_document_evidence import EXTRACTOR_VERSION
from .quality_report_models import LabResult, LabSample

SAMPLE_FIELDS = tuple(LabSample.model_fields)
SAMPLE_PATHS = tuple("sample." + field for field in SAMPLE_FIELDS)
EDITABLE_PATHS = (*SAMPLE_PATHS, "results")
MAX_SAMPLES = 1000
MAX_RESULTS = 1000
MAX_SCOPE_STATIONS = 200
MAX_SCOPE_UNITS = 1000
# 分类/归属是后加字段：取默认值时不进入序列化结果，旧客户端请求与幂等重放的命令摘要逐字不变。
SCOPE_DEFAULTS = {
    "category": "LAB_REPORT",
    "scope_level": "UNIT",
    "station_ids": [],
    "unit_ids": [],
    "valid_until": None,
}


class LabSampleV2(m.Input):
    sample_id: UUID
    unit_id: UUID | None = None
    batch_id: UUID | None = None
    sample: LabSample
    results: list[LabResult] = Field(max_length=MAX_RESULTS)
    dirty_paths: list[str] = Field(default_factory=list, max_length=len(EDITABLE_PATHS))
    candidate_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"
    )

    @model_validator(mode="after")
    def fixed_snapshot(self):
        if bool(self.unit_id) == bool(self.batch_id):
            raise ValueError("每个样本须明确关联一口塘、一个地块或一个批次")
        if self.sample.model_fields_set != set(SAMPLE_FIELDS):
            raise ValueError("样本字段快照未完整提交，不能把缺失字段当作清空")
        if len(set(self.dirty_paths)) != len(self.dirty_paths) or any(
            path not in EDITABLE_PATHS for path in self.dirty_paths
        ):
            raise ValueError("人工修改路径不在允许的样本字段范围")
        return self


class LabSaveV2(m.Command):
    schema_version: Literal[2]
    expected_version: int = Field(strict=True, ge=0)
    asset_id: UUID
    title: str = Field(min_length=1, max_length=300)
    filename: str | None = Field(max_length=300)
    status: Literal["ACTIVE", "INACTIVE"]
    samples: list[LabSampleV2] = Field(max_length=MAX_SAMPLES)
    reason: str = Field(min_length=1, max_length=2000)
    category: Literal["QUALIFICATION", "LAB_REPORT", "OTHER"] = "LAB_REPORT"
    scope_level: Literal["COMPANY", "STATION", "UNIT"] = "UNIT"
    station_ids: list[UUID] = Field(default_factory=list, max_length=MAX_SCOPE_STATIONS)
    unit_ids: list[UUID] = Field(default_factory=list, max_length=MAX_SCOPE_UNITS)
    valid_until: date | None = None

    @field_validator("station_ids", "unit_ids")
    @classmethod
    def distinct_ids(cls, value):
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def unique_samples(self):
        identities = [row.sample_id for row in self.samples]
        if len(identities) != len(set(identities)):
            raise ValueError("样本标识重复，不能按数组顺序替换其他样本")
        if sum(len(row.results) for row in self.samples) > MAX_RESULTS:
            raise ValueError("整份资料的检测项目超过允许数量")
        return self

    @model_validator(mode="after")
    def category_shape(self):
        if self.valid_until is not None and self.category != "QUALIFICATION":
            raise ValueError("只有资质证照可以填写有效期")
        if self.category == "LAB_REPORT":
            if not self.samples:
                raise ValueError("检测报告至少需要一个样本")
            if self.scope_level != "UNIT" or self.station_ids or self.unit_ids:
                raise ValueError("检测报告的归属由样本关联的塘或地块决定，不能另选公司、基地、塘或地块")
            return self
        if self.samples:
            raise ValueError("资质证照和其他资料不填写样本")
        if self.scope_level == "UNIT" and (not self.unit_ids or self.station_ids):
            raise ValueError("归属塘或地块时请至少选择一个，且不能同时选择基地")
        if self.scope_level == "STATION" and (not self.station_ids or self.unit_ids):
            raise ValueError("归属基地时请选择至少一个基地，且不能同时选择塘或地块")
        if self.scope_level == "COMPANY" and (self.station_ids or self.unit_ids):
            raise ValueError("归属公司时不能再选择基地、塘或地块")
        return self

    @model_serializer(mode="wrap")
    def legacy_compatible_dump(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo):
        data = handler(self)
        for field, default in SCOPE_DEFAULTS.items():
            if field in data and getattr(self, field) == default:
                data.pop(field)
        return data


class SourceEvidence(BaseModel):
    """由后端安全预检产生，通过函数参数传递；不是上传表单字段。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    asset_id: UUID
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    byte_size: int = Field(strict=True, gt=0, le=20_000_000)
    content_type: Literal["application/pdf", "image/png", "image/jpeg"]
    extractor_version: Literal[EXTRACTOR_VERSION]
    state: Literal["READY", "VISUAL_REQUIRED"]
    page_count: int = Field(strict=True, ge=1, le=50)
    reference: str = Field(min_length=1, max_length=2048)
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("reference")
    @classmethod
    def internal_reference(cls, value):
        if not value.strip() or "\x00" in value or "://" in value:
            raise ValueError("证据引用须为服务器生成的私有引用")
        return value

    @model_validator(mode="after")
    def image_evidence_shape(self):
        if self.content_type != "application/pdf" and (
            self.page_count != 1 or self.state != "VISUAL_REQUIRED"
        ):
            raise ValueError("图片原件只能保留一个真实图像页并标记需要视觉提取")
        return self


class EvidenceLocator(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    page_no: int = Field(strict=True, ge=1, le=50)
    quote: str = Field(min_length=1, max_length=5000)
    basis: Literal["PDF_TEXT_LAYER", "PDF_CELL", "VISUAL"]
    bbox: tuple[float, float, float, float] | None = None

    @field_validator("bbox", mode="before")
    @classmethod
    def proven_geometry(cls, value):
        if value is None:
            return None
        if (
            type(value) not in {list, tuple}
            or len(value) != 4
            or any(type(n) not in {int, float} or not math.isfinite(n) for n in value)
            or value[0] >= value[2]
            or value[1] >= value[3]
        ):
            raise ValueError("证据坐标须为可证实的有限矩形，未知坐标应为空")
        return tuple(value)


class ExtractionMatch(BaseModel):
    """内部已校验结果；仅指定稳定样本，不接受模型猜测塘或批次。"""

    model_config = ConfigDict(extra="forbid")

    sample_id: UUID
    fields: dict[str, Any]
    evidence: dict[str, list[EvidenceLocator]]

    @model_validator(mode="after")
    def proven_fields(self):
        if any(path not in EDITABLE_PATHS for path in self.fields):
            raise ValueError("自动提取包含不允许的业务字段")
        if set(self.evidence) != set(self.fields) or any(not refs for refs in self.evidence.values()):
            raise ValueError("每个可应用提取字段都须有原文依据")
        return self
