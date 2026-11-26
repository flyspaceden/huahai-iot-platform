"""锦鲤通道水质指标目录与四档评级（纯函数，无数据库依赖）。

数值照设计稿 docs/plans/KOI_CHANNEL_DESIGN_20261125.md 第 5.2 节。
bands 按 GREAT、OK、WARN 顺序排列，每段是闭区间，None 表示该侧不封口；
OK、WARN 写的是“放宽后的整段”，因为按顺序判断，先落进更好档的不会再看后面的档。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

RANGES_VERSION = "2026-11-25.1"

GROUP_TITLES = {"core": "核心指标", "important": "重要指标", "stability": "稳定性", "manual": "手工测试"}

Band = tuple[str, float | None, float | None]


@dataclass(frozen=True)
class Indicator:
    key: str
    name: str
    unit: str
    group: str
    kind: str
    metric_code: int | None
    manual_allowed: bool
    bands: tuple[Band, ...]
    sane_min: float
    sane_max: float
    # 落不进任何区间时是否算“危险”；False 时算“注意”（如 GH 硬度不设危险档）
    has_danger: bool = True


def _i(key, name, unit, group, kind, code, manual, bands, sane_min, sane_max, has_danger=True):
    return Indicator(key, name, unit, group, kind, code, manual, tuple(bands), sane_min, sane_max, has_danger)


_CATALOG = (
    # 核心指标
    _i("temp", "水温", "℃", "core", "PROBE", 41201, False,
       [("GREAT", 18, 25), ("OK", 12, 28), ("WARN", 4, 30)], -5, 45),
    _i("do", "溶解氧", "mg/L", "core", "PROBE", 41206, False,
       [("GREAT", 8, None), ("OK", 6, None), ("WARN", 5, None)], 0, 30),
    _i("ph", "pH", "", "core", "PROBE", 41202, False,
       [("GREAT", 7.0, 8.0), ("OK", 6.8, 8.5), ("WARN", 6.5, 9.0)], 0, 14),
    _i("tan", "氨氮", "mg/L", "core", "PROBE", 41207, True,
       [("GREAT", None, 0.02), ("OK", None, 0.1), ("WARN", None, 0.25)], 0, 100),
    _i("nitrite", "亚硝酸盐", "mg/L", "core", "PROBE", 41208, True,
       [("GREAT", None, 0.05), ("OK", None, 0.1), ("WARN", None, 0.25)], 0, 100),
    # 重要指标
    _i("nitrate", "硝酸盐", "mg/L", "important", "PROBE", 41212, True,
       [("GREAT", None, 20), ("OK", None, 40), ("WARN", None, 80)], 0, 1000),
    _i("orp", "ORP", "mV", "important", "PROBE", 41213, False,
       [("GREAT", 300, 400), ("OK", 250, 450), ("WARN", 200, 500)], -1000, 1500),
    # 盐度没有“正常”档：用盐治疗期间 1000–5000 属注意
    _i("salinity", "盐度", "ppm", "important", "PROBE", 41210, False,
       [("GREAT", None, 1000), ("WARN", None, 5000)], 0, 65535),
    _i("turbidity", "浊度", "NTU", "important", "PROBE", 41203, False,
       [("GREAT", None, 5), ("OK", None, 10), ("WARN", None, 20)], 0, 4000),
    _i("cyano", "蓝绿藻", "cells/mL", "important", "PROBE", 41209, False,
       [("GREAT", None, 2000), ("OK", None, 10000), ("WARN", None, 20000)], 0, 300000),
    # 电导率、TDS 不评级，只显示数值和趋势
    _i("ec", "电导率", "μS/cm", "important", "PROBE", 41204, False, [], 0, 100000, has_danger=False),
    _i("tds", "TDS", "ppm", "important", "PROBE", 41211, False, [], 0, 65535, has_danger=False),
    # 稳定性（算出来的指标）
    _i("nh3", "非离子氨", "mg/L", "stability", "DERIVED", None, False,
       [("GREAT", None, 0.01), ("OK", None, 0.02), ("WARN", None, 0.05)], 0, 100),
    _i("temp_swing", "水温日变化", "℃", "stability", "DERIVED", None, False,
       [("GREAT", None, 2), ("OK", None, 3), ("WARN", None, 5)], 0, 50),
    _i("ph_swing", "pH 日波动", "", "stability", "DERIVED", None, False,
       [("GREAT", None, 0.3), ("OK", None, 0.5), ("WARN", None, 1.0)], 0, 14),
    # 手工测试
    _i("kh", "KH 碱度", "mg/L", "manual", "MANUAL", None, True,
       [("GREAT", 100, 200), ("OK", 75, 250), ("WARN", 50, None)], 0, 2000),
    # GH 不设危险档：超出正常范围一律算注意
    _i("gh", "GH 硬度", "mg/L", "manual", "MANUAL", None, True,
       [("GREAT", 100, 250), ("OK", 60, 300)], 0, 2000, has_danger=False),
    # 余氯：0 为优秀，任何检出即危险
    _i("chlorine", "余氯", "mg/L", "manual", "MANUAL", None, True,
       [("GREAT", 0, 0)], 0, 20),
)

INDICATORS: dict[str, Indicator] = {item.key: item for item in _CATALOG}


def _inside(value: float, low: float | None, high: float | None) -> bool:
    return (low is None or value >= low) and (high is None or value <= high)


def rate(key: str, value: float) -> str | None:
    """给读数评级：GREAT / OK / WARN / DANGER；读数异常或不评级的指标返回 None。"""
    item = INDICATORS[key]
    if not item.bands:
        return None
    # NaN / 无穷大属于读数异常，不评级（NaN 会让所有比较为假，必须先拦掉）
    if not math.isfinite(value) or value < item.sane_min or value > item.sane_max:
        return None
    for level, low, high in item.bands:
        if _inside(value, low, high):
            return level
    return "DANGER" if item.has_danger else "WARN"


def danger_line(key: str) -> tuple[float | None, float | None]:
    """危险档的下界和上界：越过即进入危险（给默认预警线和曲线用）。

    取最宽的非危险档（bands 最后一段）的边界；没有危险档的指标返回 (None, None)。
    """
    item = INDICATORS[key]
    if not item.bands or not item.has_danger:
        return (None, None)
    _, low, high = item.bands[-1]
    return (low, high)
