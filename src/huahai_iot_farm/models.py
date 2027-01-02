"""农户业务固定输入契约；数量不接受浮点 JSON。"""

from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticCustomError

ACTUAL_TIME_MESSAGE = "实际发生时间不能晚于当前时间，请核对后再提交"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Command(Input):
    client_command_id: UUID


class TimedCommand(Command):
    occurred_at: datetime
    note: str | None = Field(default=None, max_length=4000)

    @field_validator("occurred_at")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None:
            raise ValueError("发生时间必须含时区")
        if value > datetime.now(UTC):
            raise PydanticCustomError("actual_time_in_future", ACTUAL_TIME_MESSAGE)
        return value


Quantity = Annotated[str, Field(pattern=r"^(?:0|[1-9]\d{0,11})(?:\.\d{1,3})?$")]


def positive(value: str | None):
    if value is not None and Decimal(value) <= 0:
        raise ValueError("数量必须大于零")
    return value


class ProductionLine(Input):
    cycle_id: UUID | None = None
    unit_id: UUID | None = None
    count: Quantity | None = None
    weight_kg: Quantity | None = None
    measurement_basis: Literal["REPORTED", "ESTIMATED", "MEASURED"] = "REPORTED"

    @model_validator(mode="after")
    def valid_line(self):
        if not self.cycle_id and not self.unit_id:
            raise ValueError("必须指定塘期或新塘期的单元")
        positive(self.count)
        positive(self.weight_kg)
        return self


class FeedItem(Input):
    """现场快速投喂：只需饲料与公斤，批号/领料来源事后核销。"""

    product_id: UUID | None = None
    feed_name: str | None = Field(default=None, min_length=1, max_length=100)
    quantity_kg: Quantity

    @model_validator(mode="after")
    def named(self):
        positive(self.quantity_kg)
        if not self.product_id and not self.feed_name:
            raise ValueError("请选择或填写饲料名称")
        return self


class FeedUse(Input):
    issue_line_id: UUID
    source_binding_revision_id: UUID
    allocation_id: UUID | None = None
    allocation_revision_id: UUID | None = None
    lot_id: UUID
    quantity_kg: Quantity

    @field_validator("quantity_kg")
    @classmethod
    def check_quantity(cls, value):
        return positive(value)


class TemplateRef(Input):
    template_id: UUID
    version: int = Field(ge=1)


ReferenceNumber = Annotated[str, Field(pattern=r"^-?(?:0|[1-9]\d{0,17})(?:\.\d{1,12})?$", max_length=33)]


class CalculationCorrection(Input):
    field_key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    intake_id: UUID | None = None
    corrected_value: ReferenceNumber
    reason: str = Field(min_length=1, max_length=2000)


class ProductionEvent(TimedCommand):
    template_ref: TemplateRef | None = None
    record_id: UUID | None = None
    event_type: Literal[
        "STOCK", "SUPPLEMENT", "TRANSFER", "HARVEST", "MORTALITY", "FEED", "CLOSE_CYCLE", "OBSERVATION"
    ]
    cycle_id: UUID | None = None
    unit_id: UUID | None = None
    batch_id: UUID | None = None
    species_id: UUID | None = None
    alert_standard_id: UUID | None = None
    count: Quantity | None = None
    weight_kg: Quantity | None = None
    measurement_basis: Literal["REPORTED", "ESTIMATED", "MEASURED"] = "REPORTED"
    supplier_name: str | None = Field(default=None, max_length=300)
    source_reference: str | None = Field(default=None, max_length=500)
    source: ProductionLine | None = None
    destinations: list[ProductionLine] = Field(default_factory=list, max_length=20)
    feeds: list[FeedUse] = Field(default_factory=list, max_length=50)
    attachments: list[UUID] = Field(default_factory=list, max_length=20)
    extra_values: dict[str, str | int | bool | None] = Field(default_factory=dict)
    calculation_corrections: list[CalculationCorrection] = Field(default_factory=list, max_length=500)
    # 养殖重做：放苗遇未结束轮次须明确选择加入；期初建账；规格（尾/斤）。
    join_open_cycle: bool = False
    opening_balance: bool = False
    fish_per_jin: Quantity | None = None
    feed_items: list[FeedItem] = Field(default_factory=list, max_length=20)

    @model_serializer(mode="wrap")
    def preserve_legacy_command(self, handler):
        value = handler(self)
        # 新字段为默认值时不进入摘要，原离线命令重放结果不变。
        for key, default in (
            ("join_open_cycle", False), ("opening_balance", False), ("fish_per_jin", None), ("feed_items", []),
        ):
            if value.get(key, default) == default:
                value.pop(key, None)
        return value

    @model_validator(mode="after")
    def event_shape(self):
        positive(self.count)
        positive(self.weight_kg)
        positive(self.fish_per_jin)
        if (self.join_open_cycle or self.opening_balance) and self.event_type != "STOCK":
            raise ValueError("只有放苗可选择加入本轮或期初建账")
        if self.fish_per_jin is not None and self.event_type not in {"STOCK", "SUPPLEMENT", "HARVEST", "MORTALITY"}:
            raise ValueError("只有放苗、补苗、捕捞和死亡可填写规格")
        if self.event_type == "TRANSFER":
            if not self.source or not self.source.cycle_id or not self.destinations:
                raise ValueError("转塘必须指定来源塘期及目标")
            for line in [self.source, *self.destinations]:
                if line.count is None and line.weight_kg is None:
                    raise ValueError("流转行至少提供数量或重量")
        elif not self.cycle_id and not self.unit_id:
            raise ValueError("必须指定单元或塘期")
        if (
            self.event_type in {"STOCK", "SUPPLEMENT", "HARVEST", "MORTALITY"}
            and self.count is None
            and self.weight_kg is None
        ):
            raise ValueError("至少提供数量或重量")
        if self.event_type == "STOCK" and not self.species_id:
            raise ValueError("首次放养必须指定物种")
        if self.alert_standard_id and self.event_type not in {"STOCK", "SUPPLEMENT"}:
            raise ValueError("只有放养和补苗可选择鱼种阶段标准")
        if self.event_type == "SUPPLEMENT" and not self.batch_id:
            raise ValueError("补苗必须指定原批次")
        if self.event_type == "FEED" and not self.feeds and not self.feed_items:
            raise ValueError("投喂至少填写一种饲料和公斤数")
        if self.feeds and self.feed_items:
            raise ValueError("同一笔投喂不能同时含已核销和未核销饲料，请分开记录")
        if self.event_type != "FEED" and self.feed_items:
            raise ValueError("该类型不接受投喂明细")
        if self.event_type != "TRANSFER" and (self.source or self.destinations):
            raise ValueError("该类型不接受流转明细")
        if self.event_type != "FEED" and self.feeds:
            raise ValueError("该类型不接受投喂明细")
        return self


class InventoryLine(Input):
    line_id: UUID | None = None
    lot_id: UUID
    quantity_kg: Quantity
    from_warehouse_id: UUID | None = None
    to_warehouse_id: UUID | None = None
    recipient_group_id: UUID | None = None
    recipient_unit_id: UUID | None = None
    return_issue_line_id: UUID | None = None
    return_issue_revision_id: UUID | None = None
    return_allocation_id: UUID | None = None
    return_allocation_revision_id: UUID | None = None

    @field_validator("quantity_kg")
    @classmethod
    def check_quantity(cls, value):
        return positive(value)


class InventoryDocument(TimedCommand):
    record_id: UUID | None = None
    document_type: Literal["PURCHASE", "TRANSFER", "ISSUE", "RETURN"]
    lines: list[InventoryLine] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def document_shape(self):
        for line in self.lines:
            if self.document_type == "PURCHASE":
                valid = line.to_warehouse_id and not line.from_warehouse_id
            elif self.document_type == "TRANSFER":
                valid = (
                    line.from_warehouse_id
                    and line.to_warehouse_id
                    and line.from_warehouse_id != line.to_warehouse_id
                )
            elif self.document_type == "ISSUE":
                valid = (
                    line.from_warehouse_id
                    and not line.to_warehouse_id
                    and bool(line.recipient_group_id) != bool(line.recipient_unit_id)
                )
            else:
                valid = (
                    line.to_warehouse_id
                    and not line.from_warehouse_id
                    and line.return_issue_line_id
                    and line.return_issue_revision_id
                )
            if not valid:
                raise ValueError("仓库单据方向或来源不完整")
            if self.document_type != "ISSUE" and (line.recipient_group_id or line.recipient_unit_id):
                raise ValueError("只有领料指定接收组或塘")
            if self.document_type != "RETURN" and line.return_issue_line_id:
                raise ValueError("只有退料引用原领料")
        return self


class AllocationLine(Input):
    unit_id: UUID
    quantity_kg: Quantity

    @field_validator("quantity_kg")
    @classmethod
    def check_quantity(cls, value):
        return positive(value)


class MaterialAllocation(TimedCommand):
    issue_line_id: UUID
    source_binding_revision_id: UUID
    allocations: list[AllocationLine] = Field(min_length=1, max_length=50)


class AllocationCorrection(MaterialAllocation):
    allocations: list[AllocationLine] = Field(min_length=1, max_length=1)


class Void(Command):
    expected_version: int = Field(strict=True, ge=1)
    reason: str = Field(min_length=1, max_length=2000)


class Correction(Void):
    mode: Literal["REPLACE", "ATTACHMENTS_ONLY"] = "REPLACE"
    production: ProductionEvent | None = None
    inventory: InventoryDocument | None = None
    allocation: AllocationCorrection | None = None
    append_asset_ids: list[UUID] = Field(default_factory=list, max_length=20)

    @model_serializer(mode="wrap")
    def preserve_legacy_command(self, handler):
        value = handler(self)
        if self.allocation is None:
            # 新增更正类型不能改变原离线命令的摘要。
            value.pop("allocation", None)
        return value


class ConfirmDay(Command):
    """按塘×天批量确认：只确认用户看到的那些修订；期间被改动的记录不会被顺带确认。"""

    revision_ids: list[UUID] = Field(min_length=1, max_length=500)
    note: str | None = Field(default=None, max_length=2000)


class Review(Command):
    revision: int = Field(strict=True, ge=1)
    decision: Literal["VERIFIED", "NEEDS_CORRECTION"]
    note: str | None = Field(default=None, max_length=2000)


class GroupCreate(Command):
    station_id: UUID
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, max_length=64)


def _no_float(value):
    # 与其它数量字段一致：不接受浮点 JSON，按文本（如 "32.5"）提交
    if isinstance(value, float):
        raise ValueError("田间持水量请按文本提交")
    return value


SoilTexture = Literal["SAND", "LOAM", "CLAY"]
CapacityPct = Annotated[
    Decimal, BeforeValidator(_no_float), Field(gt=0, le=100, max_digits=5, decimal_places=2)
]


class UnitCreate(Command):
    group_id: UUID | None = None
    station_id: UUID | None = None
    name: str = Field(min_length=1, max_length=200)
    unit_type: Literal["POND", "COOP", "FIELD", "OTHER"] = "POND"
    code: str | None = Field(default=None, max_length=64)
    area_value: Quantity | None = None
    area_unit: str | None = Field(default=None, max_length=20)
    crop_code: str | None = Field(default=None, min_length=1, max_length=40)
    soil_texture: SoilTexture | None = None
    field_capacity_pct: CapacityPct | None = None

    @model_validator(mode="after")
    def place_and_profile(self):
        if self.group_id is None and self.station_id is None:
            raise ValueError("请选择基地或分组")
        soil = self.soil_texture is not None or self.field_capacity_pct is not None
        if self.unit_type != "FIELD" and (self.crop_code is not None or soil):
            raise ValueError("只有地块才能填作物和土壤资料")
        if soil and self.crop_code is None:
            raise ValueError("填土壤资料须先选作物")
        return self


class MetadataPatch(Command):
    expected_version: int = Field(strict=True, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["ACTIVE", "INACTIVE"] | None = None


class WarehouseCreate(Command):
    name: str = Field(min_length=1, max_length=200)
    warehouse_type: Literal["COMPANY", "BASE"]
    station_id: UUID | None = None

    @model_validator(mode="after")
    def warehouse_shape(self):
        if (self.warehouse_type == "BASE") != bool(self.station_id):
            raise ValueError("公司仓无基地，基地仓必须有基地")
        return self


class FeedProductCreate(Command):
    name: str = Field(min_length=1, max_length=200)
    brand: str = Field(min_length=1, max_length=200)
    specification: str | None = None


class FeedLotCreate(Command):
    product_id: UUID
    lot_number: str = Field(min_length=1, max_length=200)
    supplier_name: str | None = None
    manufactured_on: date | None = None
    expires_on: date | None = None

    @model_validator(mode="after")
    def dates(self):
        if self.manufactured_on and self.expires_on and self.expires_on < self.manufactured_on:
            raise ValueError("有效期不能早于生产日期")
        return self


class SpeciesCreate(Command):
    category: Literal["AQUACULTURE", "LIVESTOCK", "POULTRY", "CROP"]
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=64)
    quantity_unit: str = Field(min_length=1, max_length=20)


class GeometryCreate(Command):
    expected_version: int = Field(strict=True, ge=1)
    coordinate_system: Literal["WGS84", "GCJ02"]
    # 多边形仅接受已获授权维护的实测范围；同坐标系和精度包络内唯一匹配才归档。
    polygon: list[tuple[float, float]] = Field(min_length=4, max_length=200)
    source: str = Field(min_length=1, max_length=200)
    valid_from: datetime
    accuracy_m: Quantity | None = None

    @model_validator(mode="after")
    def geometry(self):
        if self.valid_from.tzinfo is None or self.polygon[0] != self.polygon[-1]:
            raise ValueError("范围必须闭合，生效时间含时区")
        if any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in self.polygon):
            raise ValueError("经纬度超范围")
        return self


class WechatIdentity(Input):
    appid: str = Field(min_length=1, max_length=200)
    openid: str = Field(min_length=1, max_length=200)
    unionid: str | None = Field(default=None, max_length=200)


POND_MAP_MAX_BYTES = 8 * 1024 * 1024


class UploadTicket(Input):
    client_asset_id: UUID
    content_type: Literal["image/jpeg", "image/png", "application/pdf", "video/mp4"]
    byte_size: int = Field(gt=0, le=20_000_000)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    purpose: Literal[
        "PHOTO", "ATTACHMENT", "DOCUMENT", "POND_MAP", "ALERT_RULE_IMPORT", "LAB_REPORT",
        "REPORT_STANDARD_SOURCE", "KB_RECOGNITION", "SAMPLE_TREE_PHOTO",
    ] = "PHOTO"

    @model_validator(mode="after")
    def pond_map_image(self):
        if self.purpose == "LAB_REPORT" and not self.sha256:
            raise ValueError("检测原件须提供文件摘要用于核对和恢复上传")
        if self.purpose == "REPORT_STANDARD_SOURCE" and (
            self.content_type != "application/pdf" or not self.sha256
        ):
            raise ValueError("标准原件仅接受 PDF，须提供文件摘要用于核对")
        if self.purpose == "ALERT_RULE_IMPORT" and self.content_type != "application/pdf":
            raise ValueError("预警资料仅接受PDF")
        if self.purpose == "POND_MAP" and (
            self.content_type not in {"image/jpeg", "image/png"} or self.byte_size > POND_MAP_MAX_BYTES
        ):
            raise ValueError("塘图仅接受JPEG/PNG，最多8MiB")
        if self.purpose == "KB_RECOGNITION" and (
            self.content_type not in {"image/jpeg", "image/png"} or not self.sha256
        ):
            raise ValueError("识别照片仅接受JPEG/PNG，须提供文件摘要用于核对")
        if self.purpose == "SAMPLE_TREE_PHOTO" and self.content_type not in {"image/jpeg", "image/png"}:
            raise ValueError("样本树照片仅接受JPEG/PNG")
        return self


class MediaComplete(Command):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PhotoCreate(Command):
    asset_id: UUID
    capture_kind: Literal["CAMERA", "ALBUM"]
    capture_at: datetime | None = None
    time_source: Literal["DEVICE", "EXIF", "USER_REPORTED", "UNKNOWN"] = "UNKNOWN"
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    coordinate_system: Literal["WGS84", "GCJ02"] | None = None
    accuracy_m: Quantity | None = None
    category_code: Literal["NORMAL", "ABNORMAL", "FEED", "MORTALITY", "OTHER"] = "NORMAL"
    note: str | None = Field(default=None, max_length=4000)
    # 养殖重做：在塘卡片上拍照时直接带上这口塘；定位只做核对，不再决定归属。
    unit_id: UUID | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_command(self, handler):
        value = handler(self)
        if value.get("unit_id") is None:
            value.pop("unit_id", None)
        return value

    @model_validator(mode="after")
    def capture_time(self):
        if self.capture_at and self.capture_at.tzinfo is None:
            raise ValueError("拍摄时间必须含时区")
        if bool(self.latitude is not None) != bool(self.longitude is not None):
            raise ValueError("经纬度必须同时提供")
        return self


class PhotoCorrection(Void):
    category_code: Literal["NORMAL", "ABNORMAL", "FEED", "MORTALITY", "OTHER"] | None = None
    note: str | None = Field(default=None, max_length=4000)
    expected_assignment_version: int | None = Field(default=None, ge=1)
    unit_id: UUID | None = None
    cycle_id: UUID | None = None
    clear_assignment: bool = False
    capture_at: datetime | None = None
    time_source: Literal["DEVICE", "EXIF", "USER_REPORTED", "UNKNOWN"] | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    coordinate_system: Literal["WGS84", "GCJ02"] | None = None
    accuracy_m: Quantity | None = None

    @model_validator(mode="after")
    def capture_metadata(self):
        if self.capture_at and self.capture_at.tzinfo is None:
            raise ValueError("拍摄时间必须含时区")
        if "capture_at" in self.model_fields_set and not self.time_source:
            raise ValueError("更正拍摄时间必须说明时间依据")
        if ("latitude" in self.model_fields_set) != ("longitude" in self.model_fields_set) or (
            self.latitude is None
        ) != (self.longitude is None):
            raise ValueError("经纬度更正必须同时提供")
        return self


class DocumentJob(Input):
    client_job_id: UUID
    name: str = Field(min_length=1, max_length=200)
    asset_ids: list[UUID] = Field(min_length=1, max_length=100)


class CountingJob(Input):
    client_job_id: UUID
    asset_id: UUID


class ProfilePatch(Command):
    expected_version: int = Field(strict=True, ge=1)
    display_name: str = Field(min_length=1, max_length=200)


class JoinRequest(Command):
    note: str | None = Field(default=None, max_length=2000)
    applicant_name: str | None = None
    contact_phone: str | None = None
    # 申请加入的基地（第四期）；旧版小程序不带，申请只到公司超级管理员
    station_id: UUID | None = None


class JoinRequestPatch(Command):
    expected_version: int = Field(strict=True, ge=1)
    applicant_name: str
    contact_phone: str | None = None




# 8 个职责（与 permission_items.ROLE_CODES 一致）；PHOTO_MANAGER 已并入养殖员，不再可选。
RoleCode = Literal[
    "COMPANY_ADMIN", "MANAGER", "TECHNICIAN", "FARMER", "WAREHOUSE", "EQUIPMENT", "OBSERVER", "SCREEN_VIEWER"
]
# 个人调整按码存（农事码 + 后台码），全部项展开后两百多个码，上限放宽到 300。
MAX_PERMISSION_GRANTS = 300


class MemberPatch(Command):
    expected_version: int = Field(strict=True, ge=1)
    role_code: RoleCode | None = None
    status: Literal["ACTIVE", "SUSPENDED", "LEFT"] | None = None
    scope_mode: Literal["SCOPED", "ALL_COMPANY"] | None = None
    # 恢复时原手机号已让给新的人：同时填一个新号（第四期 F7）
    phone: str | None = Field(default=None, min_length=11, max_length=20)


class ScopeInput(Input):
    """新接口的范围（第四期）：全公司 / 整个基地 / 指定的塘。"""

    mode: Literal["ALL_COMPANY", "STATIONS", "UNITS"]
    station_ids: list[UUID] | None = Field(default=None, max_length=50)
    unit_ids: list[UUID] | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def shape(self):
        stations, units = self.station_ids or [], self.unit_ids or []
        if self.mode == "ALL_COMPANY" and (stations or units):
            raise ValueError("全公司范围不再选基地、塘或地块")
        if self.mode == "STATIONS" and (not stations or units):
            raise ValueError("请至少选择一个基地")
        if self.mode == "UNITS" and (not units or stations):
            raise ValueError("请至少选择一个塘或地块")
        if len(set(stations)) != len(stations) or len(set(units)) != len(units):
            raise ValueError("基地、塘或地块不可重复")
        return self


class MemberAdd(Command):
    display_name: str = Field(min_length=1, max_length=40)
    phone: str = Field(min_length=11, max_length=20)
    role_code: RoleCode
    scope: ScopeInput | None = None
    if_stopped: Literal["RESTORE", "NEW_PERSON"] | None = None


class PhoneCheck(Input):
    phone: str = Field(min_length=11, max_length=20)


class Assignment(Command):
    expected_version: int = Field(strict=True, ge=1)
    role_code: RoleCode
    scope: ScopeInput


class WechatUnbind(Command):
    expected_version: int = Field(strict=True, ge=1)


class MemberProfile(Command):
    """管理员改成员姓名 / 改没登录过的人的手机号（027）。至少改一项。"""

    expected_version: int = Field(strict=True, ge=1)
    display_name: str | None = Field(default=None, min_length=1, max_length=40)
    phone: str | None = Field(default=None, min_length=11, max_length=20)

    @model_validator(mode="after")
    def something(self):
        if self.display_name is None and self.phone is None:
            raise ValueError("请填写要修改的姓名或手机号")
        return self


class Scope(Input):
    valid_from: datetime | None = None
    station_id: UUID | None = None
    group_id: UUID | None = None
    unit_id: UUID | None = None
    warehouse_id: UUID | None = None
    valid_until: datetime | None = None

    @model_validator(mode="after")
    def one_resource(self):
        if sum(v is not None for v in [self.station_id, self.group_id, self.unit_id, self.warehouse_id]) != 1:
            raise ValueError("每个授权恰好指定一种资源")
        if self.valid_from and self.valid_from.tzinfo is None:
            raise ValueError("生效时间必须含时区")
        if self.valid_until and self.valid_until.tzinfo is None:
            raise ValueError("时间必须含时区")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("授权结束时间必须晚于生效时间")
        return self


class ScopesSet(Command):
    expected_version: int = Field(strict=True, ge=1)
    scopes: list[Scope] = Field(max_length=200)


class ReviewersSet(Command):
    user_ids: list[UUID] = Field(max_length=100)


class DirectoryPatch(Command):
    expected_version: int = Field(strict=True, ge=1)
    public_join_enabled: bool
    public_summary: str | None = Field(default=None, max_length=2000)


class PointBinding(Command):
    point_id: UUID
    valid_from: datetime

    @field_validator("valid_from")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None:
            raise ValueError("时间必须含时区")
        return value


class FormulaInput(Input):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    source: Literal["EXTRA_VALUE", "SOURCE_AGE_DAYS", "SOURCE_INITIAL_COUNT", "SOURCE_INITIAL_WEIGHT_KG"]
    field_key: str | None = Field(default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")

    @model_validator(mode="after")
    def source_field(self):
        if (self.source == "EXTRA_VALUE") != (self.field_key is not None):
            raise ValueError("仅EXTRA_VALUE输入须指定field_key")
        return self


class FormulaCompute(Input):
    expression: str = Field(min_length=1, max_length=1024)
    scope: Literal["RECORD", "SOURCE_INTAKE"]
    inputs: list[FormulaInput] = Field(default_factory=list, max_length=32)
    precision: int = Field(default=3, strict=True, ge=0, le=6)


class TemplateField(Input):
    key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=200)
    value_type: Literal["STRING", "NUMBER", "BOOLEAN", "DATE"]
    unit: str | None = Field(default=None, max_length=30)
    required: bool = False
    section: str | None = Field(default=None, min_length=1, max_length=100)
    event_types: list[
        Literal[
            "STOCK", "SUPPLEMENT", "TRANSFER", "HARVEST", "MORTALITY", "FEED", "CLOSE_CYCLE", "OBSERVATION"
        ]
    ] = Field(default_factory=list)
    compute: FormulaCompute | None = None

    @model_validator(mode="after")
    def computed_number(self):
        if self.compute and self.value_type != "NUMBER":
            raise ValueError("参考计算字段必须是NUMBER类型")
        return self


class TemplateCreate(Command):
    name: str = Field(min_length=1, max_length=200)
    category: Literal["AQUACULTURE", "LIVESTOCK", "POULTRY", "CROP"]
    species_id: UUID | None = None


class TemplateVersion(Command):
    expected_version: int = Field(strict=True, ge=0)
    fields: list[TemplateField] = Field(max_length=100)
    required_attachments: int = Field(default=0, ge=0, le=20)
    sections: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def unique_fields(self):
        if len({f.key for f in self.fields}) != len(self.fields):
            raise ValueError("字段key不可重复")
        if any(not name.strip() or len(name) > 100 for name in self.sections) or len(set(self.sections)) != len(
            self.sections
        ):
            raise ValueError("字段分组名称须唯一且为1至100字符")
        if any(field.section and field.section not in self.sections for field in self.fields):
            raise ValueError("字段所属分组不存在")
        from .formulas import definition_errors

        errors = definition_errors([f.model_dump() for f in self.fields])
        if errors:
            raise ValueError(errors[0]["field_key"] + ": " + errors[0]["message"])
        return self


class TemplateValidate(Input):
    fields: list[TemplateField] = Field(max_length=100)
    sample_inputs: dict[
        str, dict[str, ReferenceNumber | Annotated[int, Field(strict=True, ge=-(10**18), le=10**18)] | None]
    ] = Field(default_factory=dict)


class FormulaCalculate(Input):
    record_id: UUID | None = None
    version: int = Field(strict=True, ge=1)
    event_type: Literal[
        "STOCK", "SUPPLEMENT", "TRANSFER", "HARVEST", "MORTALITY", "FEED", "CLOSE_CYCLE", "OBSERVATION"
    ]
    occurred_at: datetime
    unit_id: UUID | None = None
    cycle_id: UUID | None = None
    batch_id: UUID | None = None
    count: Quantity | None = None
    weight_kg: Quantity | None = None
    extra_values: dict[str, str | int | bool | None] = Field(default_factory=dict)
    calculation_corrections: list[CalculationCorrection] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def context(self):
        if self.occurred_at.tzinfo is None:
            raise ValueError("发生时间必须含时区")
        if not self.unit_id and not self.cycle_id:
            raise ValueError("须指定单元或塘期")
        if self.event_type == "SUPPLEMENT" and not self.batch_id:
            raise ValueError("补苗须明确原来源批次")
        return self


class PermissionGrant(Input):
    permission_code: str
    allowed: bool

    @field_validator("permission_code")
    @classmethod
    def known_code(cls, value):
        # 只收清单里各项对应的码（与“个人调整”同一范围）：人员管理 / 公司名录 / 仅超管 / 平台专属码一律拒绝
        from .permission_items import ADJUSTABLE_BACKEND_CODES, ADJUSTABLE_FARM_CODES

        if value not in ADJUSTABLE_FARM_CODES and value not in ADJUSTABLE_BACKEND_CODES:
            raise ValueError("只能设置权限清单里的功能")
        return value


class PermissionsSet(Command):
    expected_version: int = Field(strict=True, ge=1)
    grants: list[PermissionGrant] = Field(max_length=MAX_PERMISSION_GRANTS)

    @model_validator(mode="after")
    def unique(self):
        if len({g.permission_code for g in self.grants}) != len(self.grants):
            raise ValueError("功能权限不可重复")
        return self


class JoinDecision(Void):
    expected_member_version: int | None = Field(default=None, strict=True, ge=1)
    decision: Literal["APPROVED", "REJECTED"]
    role_code: RoleCode = "FARMER"
    reason: str | None = Field(default=None, max_length=2000)
    scope_mode: Literal["SCOPED", "ALL_COMPANY"] | None = None
    scopes: list[Scope] | None = Field(default=None, max_length=200)
    grants: list[PermissionGrant] | None = Field(default=None, max_length=MAX_PERMISSION_GRANTS)
    # 新接口的范围（第四期 F13），与 scope_mode / scopes 互斥
    scope: ScopeInput | None = None

    @model_validator(mode="after")
    def approval_configuration(self):
        if self.scope is not None and ({"scope_mode", "scopes"} & self.model_fields_set):
            raise ValueError("scope 与 scope_mode / scopes 不能同时提供")
        if self.decision == "REJECTED" and self.scope is not None:
            raise ValueError("拒绝申请不能同时修改成员授权")
        fields = {"scope_mode", "scopes", "grants"} & self.model_fields_set
        if self.decision == "REJECTED":
            if not self.reason:
                raise ValueError("暂不通过请填写处理理由")
            if fields:
                raise ValueError("拒绝申请不能同时修改成员授权")
        if any(getattr(self, key) is None for key in fields):
            raise ValueError("开通配置不能为null；清空范围或权限请使用空数组")
        if self.decision == "APPROVED" and (self.grants is not None or self.scope_mode == "ALL_COMPANY") and not self.reason:
            raise ValueError("特殊功能授权或全公司范围请填写处理理由")
        if self.grants is not None and len({g.permission_code for g in self.grants}) != len(self.grants):
            raise ValueError("功能权限不可重复")
        return self


class SiteSettingsSet(Command):
    expected_version: int = Field(strict=True, ge=0)
    business_timezone: str = Field(min_length=1, max_length=100)

    @field_validator("business_timezone")
    @classmethod
    def timezone_valid(cls, value):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("必须使用有效IANA业务时区") from exc
        return value


class StructureGroup(Input):
    group_id: UUID
    station_id: UUID
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, max_length=64)


class StructureUnit(Input):
    unit_id: UUID
    group_id: UUID
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, max_length=64)
    unit_type: Literal["POND", "COOP", "FIELD", "OTHER"] = "POND"
    area_value: Quantity | None = None
    area_unit: str | None = Field(default=None, max_length=20)


class StructurePreview(Command):
    groups: list[StructureGroup] = Field(default_factory=list, max_length=100)
    units: list[StructureUnit] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def unique_ids(self):
        if not self.groups and not self.units:
            raise ValueError("至少一项明确新增对象")
        if len({g.group_id for g in self.groups}) != len(self.groups) or len(
            {u.unit_id for u in self.units}
        ) != len(self.units):
            raise ValueError("草稿对象ID不可重复")
        return self


class StructureApply(Command):
    preview_id: UUID
    expected_version: int = Field(strict=True, ge=1)


class WorkOrderCreate(Command):
    """报修：选设备、写一句哪里不对即可。"""

    device_kind: Literal["GATEWAY", "SENSOR"]
    device_id: UUID
    title: str = Field(min_length=1, max_length=100)
    detail: str | None = Field(default=None, max_length=2000)
    # 可选：现场照片（先按普通照片上传并归到设备所在塘，再把 photo_id 带过来）
    photo_ids: list[UUID] = Field(default_factory=list, max_length=6)


class WorkOrderUpdate(Command):
    expected_version: int = Field(strict=True, ge=1)
    action: Literal["START", "COMPLETE"]
    resolution: Literal["FIXED", "REPLACED", "RETIRED", "NO_FAULT"] | None = None
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def complete_needs_resolution(self):
        if self.action == "COMPLETE" and not self.resolution:
            raise ValueError("完成维修时请选择处理结果")
        if self.action == "START" and self.resolution:
            raise ValueError("开始维修时不需要处理结果")
        return self


class PhoneCodeRequest(Input):
    phone: str = Field(min_length=11, max_length=20)


class PhoneChange(Input):
    phone: str = Field(min_length=11, max_length=20)
    challenge_id: str = Field(min_length=32, max_length=128)
    code: str = Field(pattern=r"^\s*\d{6}\s*$")


class PhoneBind(Input):
    phone: str = Field(min_length=11, max_length=20)
    challenge_id: str = Field(min_length=32, max_length=128)
    code: str = Field(pattern=r"^\s*\d{6}\s*$")
    display_name: str = Field(min_length=1, max_length=40)

    @field_validator("display_name")
    @classmethod
    def real_name(cls, value):
        if value.strip() in {"新用户", "微信用户"}:
            raise ValueError("请填写姓名")
        return value.strip()


class AlertLevels(Input):
    """提醒线：预警线（warn）与更严重的严重线（crit）；严重线必须比预警线更“远”。"""

    warn_low: ReferenceNumber | None = None
    warn_high: ReferenceNumber | None = None
    crit_low: ReferenceNumber | None = None
    crit_high: ReferenceNumber | None = None

    @model_validator(mode="after")
    def levels_are_ordered(self):
        def num(value):
            return None if value is None else Decimal(value)

        wl, wh, cl, ch = (num(v) for v in (self.warn_low, self.warn_high, self.crit_low, self.crit_high))
        if wl is None and wh is None:
            raise ValueError("请至少设置一条预警线")
        if wl is not None and wh is not None and wl >= wh:
            raise ValueError("预警下限必须小于预警上限")
        if (cl is not None and wl is None) or (ch is not None and wh is None):
            raise ValueError("严重线要和同方向的预警线一起设置")
        if cl is not None and wl is not None and cl >= wl:
            raise ValueError("严重下限必须比预警下限更低")
        if ch is not None and wh is not None and ch <= wh:
            raise ValueError("严重上限必须比预警上限更高")
        if cl is not None and ch is not None and cl >= ch:
            raise ValueError("严重下限必须小于严重上限")
        return self


class AlertItemIn(AlertLevels):
    metric_code: int = Field(strict=True, ge=1)
    enabled: bool
    sustain_minutes: int = Field(strict=True, ge=1, le=240)


def _unique_metrics(items):
    codes = [item.metric_code for item in items]
    if len(set(codes)) != len(codes):
        raise ValueError("同一个指标只能设置一次")
    return items


class AlertDefaultItemIn(AlertItemIn):
    enabled: bool = True


class AlertItemsSave(Command):
    """整塘保存：提交的列表就是这口塘的全部提醒项（未出现的指标会被删除）。"""

    expected_version: int = Field(strict=True, ge=0)
    items: list[AlertItemIn] = Field(min_length=1, max_length=12)

    @field_validator("items")
    @classmethod
    def unique_metrics(cls, value):
        return _unique_metrics(value)


class AlertDefaultsSave(Command):
    """公司默认值：按指标更新（不删除未出现的指标）；enabled 对默认值无意义，忽略。"""

    expected_version: int = Field(strict=True, ge=0)
    items: list[AlertDefaultItemIn] = Field(min_length=1, max_length=12)

    @field_validator("items")
    @classmethod
    def unique_metrics(cls, value):
        return _unique_metrics(value)


class AlertRecipientsSave(Command):
    """手动接收人名单（塘负责人自动加入，不用在这里列出）。"""

    expected_version: int = Field(strict=True, ge=0)
    user_ids: list[UUID] = Field(max_length=20)

    @field_validator("user_ids")
    @classmethod
    def no_duplicates(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("接收人不能重复")
        return value


AlertMeasure = Literal[
    "AERATOR_ON", "WATER_CHANGE", "STOP_FEED", "REDUCE_FEED", "MEDICATE", "DEVICE_REPAIR", "FALSE_ALARM",
    "OTHER",
    # 四期：地块土壤、基地天气预警的措施（各自能选哪些见 alert_cases.SOIL_MEASURES / WEATHER_MEASURES）
    "IRRIGATE", "DRAIN", "ADJUST_PH", "REINFORCE", "COLD_PROTECT", "HEAT_PROTECT",
]

# 处理措施的中文名：后台/小程序/质量报告/大屏共用同一份（前端 alerts/api.ts 的 measureOptions 与此一致）
MEASURE_LABELS = {
    "AERATOR_ON": "开增氧机",
    "WATER_CHANGE": "换水",
    "STOP_FEED": "停止投喂",
    "REDUCE_FEED": "减少投喂",
    "MEDICATE": "用药",
    "DEVICE_REPAIR": "设备检修",
    "FALSE_ALARM": "误报",
    "OTHER": "其他",
    "IRRIGATE": "灌溉",
    "DRAIN": "排水",
    "ADJUST_PH": "调节酸碱度",
    "REINFORCE": "加固设施",
    "COLD_PROTECT": "防寒保温",
    "HEAT_PROTECT": "遮阳降温",
}


def measure_labels(codes):
    return [MEASURE_LABELS.get(code, "其他") for code in codes or []]


class AlertClaim(Command):
    """“我来处理”：revision 是页面上看到的预警版本，别人先点了就会被拒绝。"""

    revision: int = Field(strict=True, ge=1)


class AlertHandle(Command):
    revision: int = Field(strict=True, ge=1)
    measures: list[AlertMeasure] = Field(min_length=1, max_length=8)
    note: str | None = Field(default=None, max_length=500)
    photo_ids: list[UUID] = Field(default_factory=list, max_length=6)
    create_work_order: bool = False


class AlertNote(Command):
    note: str = Field(min_length=1, max_length=500)


class AlertTestSend(Command):
    """“发送测试提醒”：只发给自己，各通道各一条。"""


# ---------------------------------------------------------------- 锦鲤通道：手工水质

KOI_MANUAL_CLOCK_SKEW = timedelta(minutes=5)  # 手机时钟略快时仍按“现在”收下
KOI_MANUAL_MAX_AGE = timedelta(days=30)  # 只补录 30 天内的读数


class KoiCommand(Input):
    """锦鲤接口的命令编号：契约字段名是 command_id（同时认农事通用的 client_command_id）。"""

    client_command_id: UUID = Field(validation_alias=AliasChoices("command_id", "client_command_id"))


class KoiManualReadingIn(KoiCommand):
    """一条手工水质读数；指标是否允许手工、数值是否在合理范围由 koi_manual 按指标目录核验。"""

    indicator: str = Field(min_length=1, max_length=32)
    value: float = Field(strict=True, allow_inf_nan=False)
    measured_at: datetime

    @field_validator("measured_at")
    @classmethod
    def measured_recently(cls, value):
        if value.tzinfo is None:
            raise ValueError("测量时间必须含时区")
        now = datetime.now(UTC)
        if value > now + KOI_MANUAL_CLOCK_SKEW:
            raise PydanticCustomError("actual_time_in_future", ACTUAL_TIME_MESSAGE)
        if value < now - KOI_MANUAL_MAX_AGE:
            raise ValueError("只能补录 30 天内测的读数")
        return value


class KoiManualVoid(KoiCommand):
    """作废一条手工读数（只作废不删除）。"""


# ---------------------------------------------------------------- 锦鲤通道：鱼档案

KoiFishSex = Literal["MALE", "FEMALE"]
KoiFishOrigin = Literal["SELF_BRED", "PURCHASED"]


class KoiFishCreate(KoiCommand):
    """建一条鱼档案；编号去首尾空白后 1–32 字、品种代码、出生年份上限（当前年份）由 koi_fish 核验。"""

    code: str = Field(max_length=200)
    variety: str = Field(max_length=32)
    unit_id: UUID
    birth_year: int | None = Field(default=None, strict=True)
    sex: KoiFishSex | None = None
    origin: KoiFishOrigin | None = None
    breeder: str | None = Field(default=None, max_length=60)
    note: str | None = Field(default=None, max_length=200)


class KoiFishProfile(KoiCommand):
    """改一条鱼的资料：整体替换（每个字段都要带，空值传 null），按 expected_version 防并发覆盖。"""

    expected_version: int = Field(ge=1, strict=True)
    code: str = Field(max_length=200)
    variety: str = Field(max_length=32)
    birth_year: int | None = Field(strict=True)
    sex: KoiFishSex | None
    origin: KoiFishOrigin | None
    breeder: str | None = Field(max_length=60)
    note: str | None = Field(max_length=200)


KoiFishStatusCode = Literal["KEEPING", "SOLD", "CULLED", "DEAD"]


class KoiFishMove(KoiCommand):
    """把鱼换到另一口鱼池；目标鱼池范围 / 是否在用、换池日期上限（鱼池所在基地的今天）由 koi_fish_records 核验。"""

    unit_id: UUID
    moved_on: date


class KoiFishStatusIn(KoiCommand):
    """改鱼的状态：在养（KEEPING）不带日期，已出售 / 已淘汰 / 已死亡必须带日期（由 koi_fish_records 核验）。"""

    status: KoiFishStatusCode
    status_date: date | None = None


class KoiFishShowIn(KoiCommand):
    """加一条参赛记录；文字去首尾空白后的长度、年份上限由 koi_fish_records 核验。"""

    show_name: str = Field(max_length=200)
    show_year: int = Field(strict=True)
    class_name: str | None = Field(default=None, max_length=200)
    placing: str = Field(max_length=200)


class KoiFishShowVoid(KoiCommand):
    """作废一条参赛记录（只作废不删除）。"""


class KoiFishDeletion(KoiCommand):
    """删除鱼档案（软删除）：confirm_code 须等于这条鱼的编号（忽略首尾空白和大小写）。"""

    confirm_code: str = Field(max_length=200)


KoiPhotoLength = Annotated[Decimal, Field(allow_inf_nan=False)]


KOI_VIDEO_SECONDS_MIN = Decimal("0.1")
KOI_VIDEO_SECONDS_MAX = Decimal("31.0")  # 小程序拦 30 秒，后端留 1 秒误差


class KoiFishPhotoIn(KoiCommand):
    """给鱼登记一张照片或一段短视频（离线队列发出）。

    - PHOTO（缺省）：attachments 正好 1 个已上传的素材，不带 duration_s；
    - VIDEO：attachments 正好 2 个（第 1 个 mp4、第 2 个 JPEG / PNG 封面），duration_s 必填，
      按四舍五入保留一位小数后须在 0.1–31.0 秒之间
      （小程序直接发 chooseMedia 的时长，可能有多位小数），不带体长。
    体长范围（1.0–150.0，最多一位小数）、附件个数与素材归属由 koi_fish_photos 核验。"""

    attachments: list[UUID] = Field(max_length=20)
    taken_at: datetime
    time_source: Literal["DEVICE", "USER_REPORTED"]
    length_cm: KoiPhotoLength | None = None
    media_kind: Literal["PHOTO", "VIDEO"] = "PHOTO"
    duration_s: KoiPhotoLength | None = None

    @model_validator(mode="after")
    def video_fields(self):
        if self.media_kind == "VIDEO":
            if self.duration_s is None:
                raise PydanticCustomError("koi_video_duration", "视频须带时长")
            if self.length_cm is not None:
                raise PydanticCustomError("koi_video_length", "视频不能填体长")
            seconds = self.duration_s.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            if not KOI_VIDEO_SECONDS_MIN <= seconds <= KOI_VIDEO_SECONDS_MAX:
                raise PydanticCustomError("koi_video_duration", "视频时长须在 0.1–31.0 秒之间")
            self.duration_s = seconds
        elif self.duration_s is not None:
            raise PydanticCustomError("koi_photo_duration", "照片不能带时长")
        return self

    @field_validator("taken_at")
    @classmethod
    def taken_not_in_future(cls, value):
        if value.tzinfo is None:
            raise ValueError("拍摄时间必须含时区")
        if value > datetime.now(UTC) + KOI_MANUAL_CLOCK_SKEW:
            raise PydanticCustomError("actual_time_in_future", "拍摄时间不能晚于当前时间，请核对后再提交")
        return value


class KoiFishPhotoVoid(KoiCommand):
    """作废一张鱼照片（只作废不删除）。"""


class KoiPhotoScoreIn(KoiCommand):
    """给一张鱼照片发起品相评分：只有命令编号；鱼、品种、体长都取照片此刻的值（koi_scores.request）。"""


class KoiFishPhotoLength(KoiCommand):
    """补填 / 改 / 清空照片上的体长（null = 清空）；范围由 koi_fish_photos 核验。"""

    length_cm: KoiPhotoLength | None


PLANTING_MATERIAL_TYPES = frozenset({"FERTILIZE", "SPRAY"})


class PlantingRecordCreate(Command):
    """地块种植记录（四期 Task 5）：类型、时间、说明、照片；施肥和打药另外选填“用了什么、用量”。
    时间范围（不晚于现在 + 5 分钟、不早于 30 天前）和照片归属在 planting_records.create 里查
    （同一命令编号重放时不再按当前时间判断）。空白文本按没填。"""

    record_type: Literal["FERTILIZE", "IRRIGATE", "SPRAY", "PRUNE", "HARVEST", "PATROL"]
    occurred_at: datetime
    note: str | None = Field(default=None, max_length=300)
    material_name: str | None = Field(default=None, max_length=30)
    material_amount: str | None = Field(default=None, max_length=20)
    photo_ids: list[UUID] = Field(default_factory=list, max_length=9)

    @field_validator("note", "material_name", "material_amount")
    @classmethod
    def blank_is_none(cls, value):
        return value or None

    @field_validator("occurred_at")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None:
            raise ValueError("发生时间必须含时区")
        return value

    @field_validator("photo_ids")
    @classmethod
    def unique_photos(cls, value):
        if len(set(value)) != len(value):
            raise PydanticCustomError("duplicate_photo", "照片不能重复")
        return value

    @model_validator(mode="after")
    def material_only_for_fertilize_or_spray(self):
        if self.record_type not in PLANTING_MATERIAL_TYPES and (self.material_name or self.material_amount):
            raise PydanticCustomError("planting_material", "只有施肥和打药可以填写用了什么、用量")
        return self
