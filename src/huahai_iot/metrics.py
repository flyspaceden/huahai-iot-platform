"""Governed code registry derived from the v2.1 design baseline.

The first delivery registers every metric in Appendix A of
``华海农业物联网系统总体设计方案-v1.0`` plus the v2.1 main protocol's explicit
``40105`` online/heartbeat event.  New production codes must go through the
protocol change process; callers must not auto-register an unknown code after
receiving it from a device.

The 2026-10-11 weather extension is documented in
``docs/WEATHER_SENSOR_ONBOARDING_20261011.md``. Protocol registration does not
assert that an optional module is installed or that a device is calibrated.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class ValueType(StrEnum):
    """Wire value type expected for a metric."""

    NUMBER = "number"
    STRING = "string"
    BOOLEAN = "boolean"


class StorageTarget(StrEnum):
    """Authoritative store(s) selected by the system design."""

    TDENGINE = "tdengine"
    POSTGRESQL = "postgresql"
    OSS = "oss"


class MetricStatus(StrEnum):
    """Protocol-readiness status retained from Appendix A."""

    CONSISTENT = "consistent"
    NEEDS_CONFIRMATION = "needs_confirmation"
    COMPUTED = "computed"
    EVENT = "event"
    PROTOCOL_REVISION = "protocol_revision"
    INSPECTION = "inspection"


@dataclass(frozen=True, slots=True)
class MetricDefinition:
    """A single immutable metric registry entry.

    ``None`` for an interval means that the schedule is event based, fixed,
    one-off, not displayed, or not yet defined.  The corresponding schedule
    text preserves that distinction without inventing a sampling period.
    """

    code: int
    name: str
    unit: str
    value_type: ValueType
    display_schedule: str
    recommended_schedule: str
    display_interval_seconds: int | None
    recommended_interval_seconds: int | None
    storage: tuple[StorageTarget, ...]
    status: MetricStatus

    def __post_init__(self) -> None:
        if isinstance(self.code, bool) or not isinstance(self.code, int):
            raise TypeError("metric code must be an integer")
        if not 40_000 <= self.code <= 49_999:
            raise ValueError("metric code must be a five-digit 4xxxx uplink code")
        if not self.name.strip():
            raise ValueError("metric name must not be empty")
        if not self.storage:
            raise ValueError("metric must have at least one storage target")
        for interval in (
            self.display_interval_seconds,
            self.recommended_interval_seconds,
        ):
            if interval is not None and interval <= 0:
                raise ValueError("metric intervals must be positive")

    @property
    def is_numeric(self) -> bool:
        return self.value_type is ValueType.NUMBER


TD: Final = (StorageTarget.TDENGINE,)
PG: Final = (StorageTarget.POSTGRESQL,)
TD_PG: Final = (StorageTarget.TDENGINE, StorageTarget.POSTGRESQL)
PG_OSS: Final = (StorageTarget.POSTGRESQL, StorageTarget.OSS)


def _metric(
    code: int,
    name: str,
    unit: str,
    *,
    value_type: ValueType = ValueType.NUMBER,
    display: str,
    recommended: str,
    display_seconds: int | None,
    recommended_seconds: int | None,
    storage: tuple[StorageTarget, ...] = TD,
    status: MetricStatus = MetricStatus.CONSISTENT,
) -> MetricDefinition:
    return MetricDefinition(
        code=code,
        name=name,
        unit=unit,
        value_type=value_type,
        display_schedule=display,
        recommended_schedule=recommended,
        display_interval_seconds=display_seconds,
        recommended_interval_seconds=recommended_seconds,
        storage=storage,
        status=status,
    )


_METRICS: tuple[MetricDefinition, ...] = (
    # 401xx 设备状态（主协议明确定义，非数值遥测）
    _metric(
        40105,
        "在线状态",
        "bool",
        value_type=ValueType.BOOLEAN,
        display="心跳事件",
        recommended="心跳事件",
        display_seconds=None,
        recommended_seconds=None,
        storage=PG,
        status=MetricStatus.EVENT,
    ),
    # 411xx 空气环境
    _metric(
        41101, "空气温度", "℃", display="5m", recommended="5m", display_seconds=300, recommended_seconds=300
    ),
    _metric(
        41102, "相对湿度", "%", display="5m", recommended="5m", display_seconds=300, recommended_seconds=300
    ),
    _metric(
        41103,
        "大气压力",
        "hPa",
        display="30s",
        recommended="30m",
        display_seconds=30,
        recommended_seconds=1800,
    ),
    _metric(
        41104, "风速", "m/s", display="30s", recommended="10m", display_seconds=30, recommended_seconds=600
    ),
    _metric(
        41105, "光照强度", "lux", display="5m", recommended="5m", display_seconds=300, recommended_seconds=300
    ),
    _metric(
        41107, "二氧化碳", "ppm", display="5m", recommended="5m", display_seconds=300, recommended_seconds=300
    ),
    _metric(
        41108, "氨气", "ppm", display="10m", recommended="10m", display_seconds=600, recommended_seconds=600
    ),
    _metric(
        41111,
        "PM2.5",
        "μg/m³",
        display="30s",
        recommended="30m",
        display_seconds=30,
        recommended_seconds=1800,
    ),
    _metric(
        41112, "PM10", "μg/m³", display="30s", recommended="30m", display_seconds=30, recommended_seconds=1800
    ),
    # Explicit weather extension; 41106 remains PAR, not solar irradiance.
    _metric(41115, "风向", "°", display="30s", recommended="30s", display_seconds=30, recommended_seconds=30),
    _metric(
        41116, "风力等级", "级", display="30s", recommended="30s", display_seconds=30, recommended_seconds=30
    ),
    _metric(
        41117, "雨量", "mm", display="30s", recommended="30s", display_seconds=30, recommended_seconds=30
    ),
    _metric(
        41118, "噪声", "dB", display="30s", recommended="30s", display_seconds=30, recommended_seconds=30
    ),
    _metric(
        41119,
        "电子罗盘角度",
        "°",
        display="30s",
        recommended="30s",
        display_seconds=30,
        recommended_seconds=30,
    ),
    _metric(
        41120,
        "太阳总辐射",
        "W/m²",
        display="30s",
        recommended="30s",
        display_seconds=30,
        recommended_seconds=30,
    ),
    # 412xx 水体环境
    _metric(
        41201, "水温", "℃", display="10m", recommended="10m", display_seconds=600, recommended_seconds=600
    ),
    _metric(
        41202,
        "pH",
        "—",
        display="30m",
        recommended="15m",
        display_seconds=1800,
        recommended_seconds=900,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        41203, "浊度", "NTU", display="30m", recommended="30m", display_seconds=1800, recommended_seconds=1800
    ),
    _metric(
        41204,
        "电导率",
        "μS/cm",
        display="60m",
        recommended="30m",
        display_seconds=3600,
        recommended_seconds=1800,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        41206, "溶解氧", "mg/L", display="5m", recommended="5m", display_seconds=300, recommended_seconds=300
    ),
    _metric(
        41207, "氨氮", "mg/L", display="15m", recommended="15m", display_seconds=900, recommended_seconds=900
    ),
    _metric(
        41208,
        "亚硝酸盐",
        "mg/L",
        display="15m",
        recommended="15m",
        display_seconds=900,
        recommended_seconds=900,
    ),
    # 荧光法蓝绿藻浓度；单位口径独立，不表示毒素或人工计数结果。
    _metric(
        41209,
        "蓝绿藻浓度",
        "cells/mL",
        display="30s",
        recommended="30s",
        display_seconds=30,
        recommended_seconds=30,
    ),
    # Manufacturer-reported ppm, not seawater PSU/‰ or inferred from platform EC.
    _metric(
        41210, "水体盐度", "ppm", display="30s", recommended="30s", display_seconds=30, recommended_seconds=30
    ),
    _metric(
        41211,
        "总溶解固体（TDS）",
        "ppm",
        display="30s",
        recommended="30s",
        display_seconds=30,
        recommended_seconds=30,
    ),
    # 2026-11-26 锦鲤通道新增编码；不改任何已有编码。
    _metric(
        41212,
        "硝酸盐",
        "mg/L",
        display="15m",
        recommended="15m",
        display_seconds=900,
        recommended_seconds=900,
    ),
    _metric(
        41213,
        "氧化还原电位（ORP）",
        "mV",
        display="15m",
        recommended="15m",
        display_seconds=900,
        recommended_seconds=900,
    ),
    # 413xx 土壤环境
    _metric(
        41301,
        "土壤温度",
        "℃",
        display="30m",
        recommended="30m",
        display_seconds=1800,
        recommended_seconds=1800,
    ),
    _metric(
        41302,
        "土壤湿度",
        "%VWC",
        display="30m",
        recommended="30m",
        display_seconds=1800,
        recommended_seconds=1800,
    ),
    _metric(
        41303,
        "土壤电导率",
        "mS/cm",
        display="60m",
        recommended="60m",
        display_seconds=3600,
        recommended_seconds=3600,
    ),
    _metric(
        41304,
        "土壤pH",
        "—",
        display="120m",
        recommended="120m",
        display_seconds=7200,
        recommended_seconds=7200,
    ),
    _metric(
        41307,
        "速效氮",
        "mg/kg",
        display="24h",
        recommended="24h",
        display_seconds=86400,
        recommended_seconds=86400,
    ),
    _metric(
        41308,
        "速效磷",
        "mg/kg",
        display="24h",
        recommended="24h",
        display_seconds=86400,
        recommended_seconds=86400,
    ),
    _metric(
        41309,
        "速效钾",
        "mg/kg",
        display="24h",
        recommended="24h",
        display_seconds=86400,
        recommended_seconds=86400,
    ),
    _metric(
        41311,
        "底泥氨氮",
        "mg/kg",
        display="24h",
        recommended="24h",
        display_seconds=86400,
        recommended_seconds=86400,
    ),
    # 422xx 畜类
    _metric(
        42201,
        "个体重量",
        "kg",
        display="24h",
        recommended="7d",
        display_seconds=86400,
        recommended_seconds=604800,
        storage=TD_PG,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42202,
        "平均日龄",
        "d",
        display="24h",
        recommended="每日计算",
        display_seconds=86400,
        recommended_seconds=86400,
        storage=PG,
        status=MetricStatus.COMPUTED,
    ),
    _metric(
        42203,
        "存栏数量",
        "头",
        display="60m",
        recommended="30m",
        display_seconds=3600,
        recommended_seconds=1800,
        storage=TD_PG,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42204,
        "品种信息",
        "string",
        value_type=ValueType.STRING,
        display="固定",
        recommended="一次性",
        display_seconds=None,
        recommended_seconds=None,
        storage=PG,
        status=MetricStatus.EVENT,
    ),
    _metric(
        42208,
        "日采食量",
        "kg",
        display="4h",
        recommended="专项表缺行",
        display_seconds=14400,
        recommended_seconds=None,
        status=MetricStatus.PROTOCOL_REVISION,
    ),
    _metric(
        42211,
        "日饮水量",
        "L",
        display="4h",
        recommended="24h",
        display_seconds=14400,
        recommended_seconds=86400,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42215,
        "活动量指数",
        "—",
        display="15m",
        recommended="15m",
        display_seconds=900,
        recommended_seconds=900,
    ),
    _metric(
        42216, "体温", "℃", display="60m", recommended="60m", display_seconds=3600, recommended_seconds=3600
    ),
    # 423xx 禽类
    _metric(
        42301,
        "存栏数量",
        "只",
        display="60m",
        recommended="10m",
        display_seconds=3600,
        recommended_seconds=600,
        storage=TD_PG,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42302,
        "平均日龄",
        "d",
        display="24h",
        recommended="每日计算",
        display_seconds=86400,
        recommended_seconds=86400,
        storage=PG,
        status=MetricStatus.COMPUTED,
    ),
    _metric(
        42303,
        "品种信息",
        "string",
        value_type=ValueType.STRING,
        display="固定",
        recommended="一次性",
        display_seconds=None,
        recommended_seconds=None,
        storage=PG,
        status=MetricStatus.EVENT,
    ),
    _metric(
        42304,
        "平均体重",
        "kg",
        display="24h",
        recommended="7d",
        display_seconds=86400,
        recommended_seconds=604800,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42305,
        "日产蛋量",
        "枚",
        display="24h",
        recommended="24h",
        display_seconds=86400,
        recommended_seconds=86400,
    ),
    _metric(
        42306,
        "产蛋率",
        "%",
        display="24h",
        recommended="24h",
        display_seconds=86400,
        recommended_seconds=86400,
    ),
    _metric(
        42310,
        "采食活跃度",
        "%",
        display="30m",
        recommended="30m",
        display_seconds=1800,
        recommended_seconds=1800,
    ),
    _metric(
        42312,
        "活动量指数",
        "—",
        display="15m",
        recommended="15m",
        display_seconds=900,
        recommended_seconds=900,
    ),
    # 424xx 水产
    _metric(
        42401,
        "鱼群密度",
        "尾/m³",
        display="60m",
        recommended="5m",
        display_seconds=3600,
        recommended_seconds=300,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42402,
        "平均日龄",
        "d",
        display="24h",
        recommended="每日计算",
        display_seconds=86400,
        recommended_seconds=86400,
        storage=PG,
        status=MetricStatus.COMPUTED,
    ),
    _metric(
        42403,
        "存活数量",
        "尾",
        display="60m",
        recommended="24h",
        display_seconds=3600,
        recommended_seconds=86400,
        storage=TD_PG,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42404,
        "平均体重",
        "kg",
        display="24h",
        recommended="7d",
        display_seconds=86400,
        recommended_seconds=604800,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42405,
        "品种信息",
        "string",
        value_type=ValueType.STRING,
        display="固定",
        recommended="一次性",
        display_seconds=None,
        recommended_seconds=None,
        storage=PG,
        status=MetricStatus.EVENT,
    ),
    _metric(
        42406,
        "摄食活跃度",
        "%",
        display="30m",
        recommended="每次投喂后",
        display_seconds=1800,
        recommended_seconds=None,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42407,
        "游动速度",
        "cm/s",
        display="10m",
        recommended="10m",
        display_seconds=600,
        recommended_seconds=600,
    ),
    _metric(
        42410,
        "单次投喂量",
        "kg",
        display="事件",
        recommended="每次投喂",
        display_seconds=None,
        recommended_seconds=None,
        storage=TD_PG,
        status=MetricStatus.EVENT,
    ),
    _metric(
        42411,
        "日摄食量",
        "kg",
        display="4h",
        recommended="24h",
        display_seconds=14400,
        recommended_seconds=86400,
        status=MetricStatus.NEEDS_CONFIRMATION,
    ),
    _metric(
        42413,
        "生长阶段",
        "string",
        value_type=ValueType.STRING,
        display="未展示",
        recommended="7d",
        display_seconds=None,
        recommended_seconds=604800,
        storage=PG,
        status=MetricStatus.EVENT,
    ),
    _metric(
        42414,
        "DNA品种编码",
        "string",
        value_type=ValueType.STRING,
        display="按批次",
        recommended="一次性",
        display_seconds=None,
        recommended_seconds=None,
        storage=PG_OSS,
        status=MetricStatus.INSPECTION,
    ),
)


def _build_registry(
    metrics: tuple[MetricDefinition, ...],
) -> Mapping[int, MetricDefinition]:
    registry: dict[int, MetricDefinition] = {}
    for metric in metrics:
        if metric.code in registry:
            raise RuntimeError(f"duplicate metric code: {metric.code}")
        registry[metric.code] = metric
    return MappingProxyType(registry)


METRIC_REGISTRY: Final[Mapping[int, MetricDefinition]] = _build_registry(_METRICS)
"""Immutable mapping of approved first-phase metric codes to definitions."""

# Broad physical/sensor sanity limits, not agronomic alert thresholds. They
# deliberately allow a wide operating range while preventing impossible or
# overflow-scale facts from remaining GOOD. Actual purchased sensor ranges
# must replace/refine these values through the governed registry process.
PHYSICAL_SANITY_RANGES: Final[Mapping[int, tuple[float | None, float | None]]] = MappingProxyType(
    {
        41101: (-100.0, 200.0),
        41102: (0.0, 100.0),
        41103: (0.0, 2_000.0),
        41104: (0.0, 150.0),
        41105: (0.0, 1_000_000.0),
        41107: (0.0, 1_000_000.0),
        41108: (0.0, 100_000.0),
        41111: (0.0, 65_535.0),
        41112: (0.0, 65_535.0),
        41115: (0.0, 360.0),
        41116: (0.0, 18.0),
        41117: (0.0, 65_535.0),
        41118: (0.0, 200.0),
        41119: (0.0, 360.0),
        41120: (0.0, 5_000.0),
        41201: (-20.0, 100.0),
        41202: (0.0, 14.0),
        41203: (0.0, 1_000_000.0),
        41204: (0.0, 10_000_000.0),
        41206: (0.0, 1_000.0),
        41207: (0.0, 100_000.0),
        41208: (0.0, 100_000.0),
        41209: (0.0, 300_000.0),
        41210: (0.0, 65_535.0),
        41211: (0.0, 65_535.0),
        41212: (0.0, 100_000.0),
        41213: (-2000.0, 2000.0),
        41301: (-100.0, 200.0),
        41302: (0.0, 100.0),
        41303: (0.0, 100_000.0),
        41304: (0.0, 14.0),
        41307: (0.0, 10_000_000.0),
        41308: (0.0, 10_000_000.0),
        41309: (0.0, 10_000_000.0),
        41311: (0.0, 10_000_000.0),
        42201: (0.0, 100_000.0),
        42202: (0.0, 100_000.0),
        42203: (0.0, 1_000_000_000_000.0),
        42208: (0.0, 1_000_000_000.0),
        42211: (0.0, 1_000_000_000.0),
        42215: (0.0, 100.0),
        42216: (0.0, 100.0),
        42301: (0.0, 1_000_000_000_000.0),
        42302: (0.0, 100_000.0),
        42304: (0.0, 100_000.0),
        42305: (0.0, 1_000_000_000_000.0),
        42306: (0.0, 100.0),
        42310: (0.0, 100.0),
        42312: (0.0, 100.0),
        42401: (0.0, 1_000_000_000.0),
        42402: (0.0, 100_000.0),
        42403: (0.0, 1_000_000_000_000.0),
        42404: (0.0, 1_000_000.0),
        42406: (0.0, 100.0),
        42407: (0.0, 1_000_000.0),
        42410: (0.0, 1_000_000_000.0),
        42411: (0.0, 1_000_000_000.0),
    }
)


def get_metric(code: int) -> MetricDefinition | None:
    """Return a registered metric, or ``None`` for an unknown code."""

    return METRIC_REGISTRY.get(code)


def require_metric(code: int) -> MetricDefinition:
    """Return a registered metric and fail closed for an unknown code."""

    try:
        return METRIC_REGISTRY[code]
    except KeyError as exc:
        raise KeyError(f"unknown v2.1 production metric code: {code}") from exc


def physical_sanity_range(code: int) -> tuple[float | None, float | None] | None:
    return PHYSICAL_SANITY_RANGES.get(code)


def iter_metrics() -> Iterator[MetricDefinition]:
    """Iterate metrics in stable numeric order."""

    for code in sorted(METRIC_REGISTRY):
        yield METRIC_REGISTRY[code]


__all__ = [
    "METRIC_REGISTRY",
    "MetricDefinition",
    "MetricStatus",
    "PHYSICAL_SANITY_RANGES",
    "StorageTarget",
    "ValueType",
    "get_metric",
    "physical_sanity_range",
    "iter_metrics",
    "require_metric",
]
