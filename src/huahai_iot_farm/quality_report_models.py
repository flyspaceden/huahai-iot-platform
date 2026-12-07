"""报告、机构资料与标准的输入契约；不接受客户端结论或审批策略。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from . import models as m


class ReportComparison(m.Input):
    mode: Literal["PREVIOUS_EQUAL_DAYS", "CUSTOM"]
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def selection_shape(self):
        if self.mode == "CUSTOM":
            if not self.date_from or not self.date_to or self.date_from > self.date_to:
                raise ValueError("请完整选择对比期的起止日期，开始日期不能晚于结束日期")
        elif self.date_from or self.date_to:
            raise ValueError("上一等长时段由本期计算，手动日期请使用自选时段")
        return self


class ReportCreate(m.Command):
    report_type: Literal["POND_PERIOD", "BATCH"] = "POND_PERIOD"
    unit_id: UUID | None = None
    batch_id: UUID | None = None
    date_from: date | None = None
    date_to: date | None = None
    expected_timezone_version: int | None = Field(default=None, strict=True, ge=1)
    comparison: ReportComparison | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_command(self, handler):
        value = handler(self)
        if self.comparison is None:
            # 旧离线命令的正文摘要不能因新增可选功能而变化。
            value.pop("comparison", None)
        return value

    @model_validator(mode="after")
    def scope_shape(self):
        if self.report_type == "POND_PERIOD":
            if not self.unit_id or self.batch_id or not self.date_from or not self.date_to:
                raise ValueError("请选择塘口及起止日期")
            if self.date_from > self.date_to:
                raise ValueError("起始日期不能晚于结束日期")
        elif not self.batch_id or self.unit_id or self.date_from or self.date_to or self.comparison:
            raise ValueError("批次报告只接受明确的批次，本期时段对比仅支持同一口塘")
        return self


class LabSample(m.Input):
    institution: str | None = Field(default=None, max_length=300)
    report_number: str | None = Field(default=None, max_length=200)
    sample_number: str | None = Field(default=None, max_length=200)
    sample_matrix: str | None = Field(default=None, max_length=200)
    species_name: str | None = Field(default=None, max_length=200)
    sampled_at: datetime | None = None
    sample_date: date | None = None
    report_date: date | None = None
    sampling_location: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def time_precision(self):
        if self.sampled_at and (self.sampled_at.tzinfo is None or self.sample_date):
            raise ValueError("准确采样时间须带时区，不能同时填写仅日期")
        return self


class LabResult(m.Input):
    name: str = Field(min_length=1, max_length=200)
    raw_result: str = Field(default="", max_length=2000)
    qualifier: Literal["VALUE", "LT", "LE", "GT", "GE", "NOT_DETECTED", "UNREADABLE", "MISSING"] = "MISSING"
    value: m.ReferenceNumber | None = None
    unit: str | None = Field(default=None, max_length=100)
    method: str | None = Field(default=None, max_length=500)
    lod: m.ReferenceNumber | None = None
    loq: m.ReferenceNumber | None = None
    page: int | None = Field(default=None, strict=True, ge=1, le=100000)
    analyte_form: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def result_precision(self):
        if self.qualifier in {"VALUE", "LT", "LE", "GT", "GE"} and self.value is None:
            raise ValueError("数值结果须填写原数值；无法识别时请保留未识别状态")
        if self.qualifier == "NOT_DETECTED" and self.value is not None:
            raise ValueError("未检出不能填成零或其他数值")
        if any(value is not None and Decimal(value) < 0 for value in (self.lod, self.loq)):
            raise ValueError("检出限和定量限不能为负数")
        return self


class LabSave(m.Command):
    expected_version: int = Field(default=0, strict=True, ge=0)
    unit_id: UUID | None = None
    batch_id: UUID | None = None
    asset_id: UUID
    title: str = Field(min_length=1, max_length=300)
    filename: str | None = Field(default=None, max_length=300)
    sample: LabSample = Field(default_factory=LabSample)
    results: list[LabResult] = Field(default_factory=list, max_length=1000)
    status: Literal["ACTIVE", "INACTIVE"] = "ACTIVE"
    reason: str = Field(default="上传机构检测资料", min_length=1, max_length=2000)

    @model_validator(mode="after")
    def one_subject(self):
        if bool(self.unit_id) == bool(self.batch_id):
            raise ValueError("请明确选择一口塘、一个地块或一个批次")
        return self


class StandardClause(m.Input):
    name: str = Field(min_length=1, max_length=200)
    metric_code: int | None = Field(default=None, strict=True, ge=10000, le=99999)
    matrix: str | None = Field(default=None, max_length=200)
    species_name: str | None = Field(default=None, max_length=200)
    analyte_form: str | None = Field(default=None, max_length=300)
    unit: str = Field(min_length=1, max_length=100)
    method: str | None = Field(default=None, max_length=500)
    lower: m.ReferenceNumber | None = None
    upper: m.ReferenceNumber | None = None
    page: int | None = Field(default=None, strict=True, ge=1, le=100000)
    verified: bool = False

    @model_validator(mode="after")
    def executable_bounds(self):
        if self.lower is not None and self.upper is not None and Decimal(self.lower) > Decimal(self.upper):
            raise ValueError("标准下限不能高于上限")
        if self.verified and self.lower is None and self.upper is None:
            raise ValueError("已核验条款须有明确界限；无界限只能保留待核条款")
        return self


class StandardSave(m.Command):
    expected_version: int = Field(default=0, strict=True, ge=0)
    title: str = Field(min_length=1, max_length=300)
    number: str = Field(min_length=1, max_length=100)
    version_label: str = Field(min_length=1, max_length=100)
    category: Literal["WATER", "PRODUCT", "COMPANY"]
    official_url: str | None = Field(default=None, max_length=2000)
    asset_id: UUID | None = None
    effective_from: date | None = None
    effective_until: date | None = None
    status: Literal["DRAFT", "VERIFIED"] = "DRAFT"
    clauses: list[StandardClause] = Field(default_factory=list, max_length=1000)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def valid_reference(self):
        if self.official_url and not self.official_url.startswith("https://"):
            raise ValueError("标准来源须为完整的HTTPS地址")
        if self.effective_from and self.effective_until and self.effective_from > self.effective_until:
            raise ValueError("标准实施区间无效")
        return self
