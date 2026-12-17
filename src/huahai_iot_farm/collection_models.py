"""采集归属登记固定契约；不接受设备凭据、独立探头塘或前端授权结论。"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from . import models as m
from .repository import fail

BASE_BOX_WEATHER_ONLY = "水质和土壤探头要装在塘或地块的盒子上"
MAX_VERSION = (1 << 63) - 1


class Expected(m.Input):
    kind: Literal["GATEWAY", "SENSOR"]
    id: UUID
    version: int = Field(strict=True, ge=0, le=MAX_VERSION)


class CollectionCommand(m.Command):
    reason: str = Field(min_length=1, max_length=2000)
    expected: list[Expected] = Field(min_length=1, max_length=8)

    @field_validator("expected")
    @classmethod
    def unique_resources(cls, values):
        if len({(v.kind, v.id) for v in values}) != len(values):
            raise ValueError("预期资源不能重复")
        return values


class Timed(CollectionCommand):
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("实际时间必须含时区")
        # 直接抛业务错误：抛 ValueError 会被统一包成“请求字段不符合契约”，页面分不出原因
        if value > datetime.now(UTC) + timedelta(minutes=5):
            fail("COLLECTION_FUTURE_TIME", "实际时间不能晚于现在", 422)
        return value


class DeploymentMove(Timed):
    """换到一口塘、一个地块，或直接装在基地上；两个目标只能给一个。"""

    target_unit_id: UUID | None = None
    target_station_id: UUID | None = None

    @model_validator(mode="after")
    def one_target(self):
        if (self.target_unit_id is None) == (self.target_station_id is None):
            raise ValueError("请选一个要装到的地方")
        return self


class GatewayRetirement(Timed):
    """盒子拆回 / 报废：拆回还是报废由路由决定，请求体只带实际时间、原因与版本。"""


class SensorRegistration(Timed):
    physical_asset_id: UUID | None = None
    gateway_id: UUID
    config_revision: int = Field(strict=True, ge=1, le=MAX_VERSION)
    technical_asset_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    name: str | None = Field(default=None, min_length=1, max_length=200)


class SensorTransfer(Timed):
    target_technical_asset_id: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
    )
    target_gateway_id: UUID
    target_bus_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    target_modbus_address: int = Field(strict=True, ge=1, le=247)
    source_config_revision: int = Field(strict=True, ge=1, le=MAX_VERSION)
    target_config_revision: int = Field(strict=True, ge=1, le=MAX_VERSION)


class SensorRemoval(CollectionCommand):
    """取下探头：时间用服务器当前时间，不收实际时间，免得倒填改动已有读数的归属。"""

    reason_code: Literal["BROKEN", "UNUSED"]


class SensorRelocation(CollectionCommand):
    """换到另一台盒子，一步做完：时间用服务器当前时间；不给哪一路、哪个地址就保持原地址，挑一路空着的。"""

    target_gateway_id: UUID
    target_bus_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    target_modbus_address: int | None = Field(default=None, strict=True, ge=1, le=247)


class ChangeCorrection(Timed):
    target_technical_asset_id: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
    )
    target_unit_id: UUID | None = None
    target_gateway_id: UUID | None = None
    target_bus_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    target_modbus_address: int | None = Field(default=None, strict=True, ge=1, le=247)
    source_config_revision: int | None = Field(default=None, strict=True, ge=1, le=MAX_VERSION)
    target_config_revision: int | None = Field(default=None, strict=True, ge=1, le=MAX_VERSION)


class ChangeVoid(CollectionCommand):
    pass


class ChangeReview(CollectionCommand):
    decision: Literal["VERIFIED", "NEEDS_CORRECTION"]


class ControlPause(CollectionCommand):
    pass


class ControlReconfirmation(CollectionCommand):
    generation: int = Field(strict=True, ge=1, le=MAX_VERSION)
    deployment_version: int = Field(strict=True, ge=1, le=MAX_VERSION)
    unit_id: UUID
    equipment_set_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def gateway_only(self):
        if any(e.kind != "GATEWAY" for e in self.expected):
            raise ValueError("控制确认仅指定该盒子版本")
        return self
