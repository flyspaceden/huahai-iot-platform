"""本人新探头首次配置的窄输入；身份、模板和原配置均不由客户端提供。"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

from huahai_iot.sensor_configuration import MAX_BIGINT

Identifier = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]


class SensorInitializationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    unit_id: UUID = Field(strict=False)
    gateway_id: UUID = Field(strict=False)
    point_id: UUID = Field(strict=False)
    name: str = Field(min_length=1, max_length=120)
    template_id: Identifier
    template_version: StrictInt = Field(ge=1, le=MAX_BIGINT)


class SensorInitializationConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    unit_id: UUID = Field(strict=False)
    expected_task_version: StrictInt = Field(ge=1, le=MAX_BIGINT)
    expected_revision: StrictInt = Field(ge=0, le=MAX_BIGINT - 1)
    bus_id: Identifier
    modbus_address: StrictInt = Field(ge=1, le=247)
    interval_seconds: StrictInt = Field(ge=1, le=86400)
    enabled_channel_keys: list[Identifier] = Field(min_length=1, max_length=64)

    @field_validator("enabled_channel_keys")
    @classmethod
    def distinct_channel_keys(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("重复指标")
        return values
