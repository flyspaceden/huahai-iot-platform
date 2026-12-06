"""AI 分析报告的读数筛选和逐时统计（纯函数，不取数、不连库）。

合格读数的规则照搬现有质量报告（quality_report_analysis / quality_report_weather_observed），
只在这里复写判断条件，不改那两个文件。时间一律按北京时间计。
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from .ai_report_standards import (
    CROP_COLD,
    CROP_COLD_MONTHS,
    CROP_COLD_NAMES,
    DO_FLOOR,
    DO_HOURS,
    DO_MOST,
    DROUGHT_LOAM,
    DROUGHT_SHIFT,
    SOIL_PH_BANDS,
    TOMATO_CROP,
    TOMATO_FROST,
    WIND_ABOVE_TOP,
    WIND_GRADES,
)
from .quality_report_analysis import number

LOCAL = ZoneInfo("Asia/Shanghai")

# 水质标定可信的状态（同 quality_report_analysis）
WATER_CALIBRATED = {"VALID", "CALIBRATED", "VERIFIED", "AUTO_CHECKED"}
# 气象标定可信的状态（同 quality_report_weather_observed）
WEATHER_CALIBRATED = {"VERIFIED", "NOT_APPLICABLE", "AUTO_CHECKED"}
# 相邻读数间隔超过这个秒数就不连起来算时长
GAP_LIMIT = 3600
ONE_DECIMAL = Decimal("0.1")
ROSE_PLACES = Decimal("0.0001")


def accept_water(row: dict) -> Decimal | None:
    """鱼塘水质一行读数：合格返回数值，否则 None（逐条照 quality_report_analysis.add）。"""
    frozen = row.get("frozen") or row
    provenance = row.get("provenance") or row.get("collection_provenance") or {}
    if (
        row.get("test_only") is True
        or frozen.get("test_only") is True
        or frozen.get("data_truth") == "TEST_ONLY"
        or row.get("station_source_type") == "TEST_GENERATOR"
        or row.get("station_data_truth") == "TEST_ONLY"
    ):
        return None
    if frozen.get("source_type") != "DEVICE":
        return None
    if provenance.get("resolution_state") != "RESOLVED":
        return None
    if frozen.get("quality") != "GOOD":
        return None
    if frozen.get("calibration_state") not in WATER_CALIBRATED:
        return None
    return number(frozen.get("value", frozen.get("value_text")))


def accept_weather(row: dict) -> Decimal | None:
    """气象站一行读数：合格返回数值，否则 None（逐条照 quality_report_weather_observed.add）。

    基地是否匹配由取数方按基地过滤保证，这里只核对归属已确认。
    """
    frame, proof = row.get("frozen"), row.get("provenance")
    if not isinstance(frame, dict) or not isinstance(proof, dict):
        return None
    if proof.get("resolution_state") != "RESOLVED":
        return None
    if (
        frame.get("test_only") is True
        or frame.get("data_truth") == "TEST_ONLY"
        or frame.get("station_data_truth_at_ingest") == "TEST_ONLY"
        or frame.get("station_source_type_at_ingest") == "TEST_GENERATOR"
        or frame.get("registry_status") == "TEST_ONLY"
        or frame.get("source_type") in {"TEST_GENERATOR", "TEST_ONLY"}
    ):
        return None
    if frame.get("source_type") not in {"DEVICE", "WEATHER_OBSERVED"}:
        return None
    if frame.get("quality") != "GOOD":
        return None
    if frame.get("calibration_state") not in WEATHER_CALIBRATED:
        return None
    return number(frame.get("value"))


def natural_day(at: datetime) -> date:
    """自然日：北京时间 0 点到 24 点。"""
    return at.astimezone(LOCAL).date()


def _hour(at: datetime) -> datetime:
    return at.astimezone(LOCAL).replace(minute=0, second=0, microsecond=0)


@dataclass
class Stat:
    count: int
    minimum: Decimal
    maximum: Decimal
    mean: Decimal


def _stat(values: list[Decimal]) -> Stat | None:
    if not values:
        return None
    return Stat(len(values), min(values), max(values), sum(values, Decimal(0)) / len(values))


class Series:
    """一个指标的合格读数序列。"""

    def __init__(self) -> None:
        self.points: list[tuple[datetime, Decimal]] = []

    def add(self, at: datetime, value: Decimal) -> None:
        self.points.append((at, value))

    def hours(self) -> set[datetime]:
        """有数据的整点小时（北京时间）。"""
        return {_hour(at) for at, _ in self.points}

    def daily(self, day_of: Callable[[datetime], date]) -> dict[date, Stat]:
        """按给定的“一天”分组统计（水质用自然日，气象用 20 时日）。"""
        groups: dict[date, list[Decimal]] = defaultdict(list)
        for at, value in self.points:
            groups[day_of(at)].append(value)
        return {day: _stat(values) for day, values in sorted(groups.items())}

    def period(self) -> Stat | None:
        return _stat([value for _, value in self.points])


def _percent(part: int, whole: int) -> Decimal:
    return (Decimal(part) * 100 / whole).quantize(ONE_DECIMAL, ROUND_HALF_UP)


def completeness(
    hours: set[datetime], start: date, end: date, since: date | None = None
) -> tuple[dict[date, Decimal | None], Decimal | None]:
    """每天有数据的小时占 24 小时的百分比，及整期百分比；since 之前的天不算、记 None。"""
    per_day: dict[date, int] = defaultdict(int)
    for at in hours:
        per_day[natural_day(at)] += 1
    daily: dict[date, Decimal | None] = {}
    have = total = 0
    day = start
    while day <= end:
        if since is not None and day < since:
            daily[day] = None
        else:
            count = min(per_day.get(day, 0), 24)
            daily[day] = _percent(count, 24)
            have += count
            total += 24
        day += timedelta(days=1)
    return daily, (_percent(have, total) if total else None)


@dataclass
class DoResult:
    days_ok: int
    days_judged: int
    below3_minutes: int
    below3_days: list[date]


class DoCheck:
    """溶解氧对照 GB 11607-89（按自然日）。"""

    def __init__(self) -> None:
        self.points: list[tuple[datetime, Decimal]] = []

    def add(self, at: datetime, value: Decimal) -> None:
        self.points.append((at, value))

    def finish(self) -> DoResult:
        points = sorted(self.points, key=lambda point: point[0])
        # 每个小时是否全部读数大于 5：hour -> bool
        above: dict[datetime, bool] = {}
        for at, value in points:
            hour = _hour(at)
            above[hour] = above.get(hour, True) and value > DO_MOST
        days_hours: dict[date, list[bool]] = defaultdict(list)
        for hour, ok in above.items():
            days_hours[hour.date()].append(ok)
        days_judged = days_ok = 0
        for flags in days_hours.values():
            if len(flags) >= DO_HOURS:
                days_judged += 1
                if sum(flags) >= DO_HOURS:
                    days_ok += 1
        # 低于 3 的时长：前一条低于 3 且与下一条间隔不超过 1 小时，计入这段间隔
        seconds = Decimal(0)
        below_days: set[date] = set()
        for index, (at, value) in enumerate(points):
            if value >= DO_FLOOR:
                continue
            below_days.add(natural_day(at))
            if index + 1 < len(points):
                gap = Decimal(str((points[index + 1][0] - at).total_seconds()))
                if gap <= GAP_LIMIT:
                    seconds += gap
        minutes = int((seconds / 60).quantize(Decimal(1), ROUND_HALF_UP))
        return DoResult(days_ok, days_judged, minutes, sorted(below_days))


def wind_rose(degrees: Iterable[Decimal]) -> list[Decimal] | None:
    """16 方位风向频率，北为第 0 个，每个方位 22.5°、以方位角为中心；没有读数返回 None。"""
    counts = [0] * 16
    for degree in degrees:
        # Decimal 取余保留被除数符号，负角度先转正
        angle = degree % 360
        if angle < 0:
            angle += 360
        counts[int((angle + Decimal("11.25")) // Decimal("22.5")) % 16] += 1
    total = sum(counts)
    if not total:
        return None
    return [(Decimal(count) / total).quantize(ROSE_PLACES, ROUND_HALF_UP) for count in counts]


def wind_grade(speed: Decimal) -> int | None:
    """风力等级（GB/T 28591-2012）：取风速达到下限的最高级；低于 6 级返回 None。"""
    grade = None
    for level, lower in WIND_GRADES:
        if speed >= lower:
            grade = level
    return grade


def wind_grade_text(speed: Decimal) -> str | None:
    """风力等级的写法：“6 级”……“12 级”；达到 37.0 m/s（超出 12 级上限 36.9）写“12 级以上”。"""
    level = wind_grade(speed)
    if level is None:
        return None
    if speed >= WIND_ABOVE_TOP:
        return f"{WIND_GRADES[-1][0]} 级以上"
    return f"{level} 级"


# ---------- 地块：干旱、土壤酸碱度、作物低温（设计稿 §9.1、§9.2） ----------


def drought_grade(vwc: Decimal, capacity: Decimal, texture: str) -> str | None:
    """干旱等级（GB/T 32136-2015）：土壤相对湿度 = 体积含水率 ÷ 田间持水量 × 100，按质地平移各线。

    不旱、或质地 / 持水量不可用时返回 None（调用方先判断地块是否填了质地和持水量）。
    """
    shift = DROUGHT_SHIFT.get(texture)
    if shift is None or capacity is None or capacity <= 0 or vwc is None:
        return None
    relative = vwc / capacity * 100
    grade = None
    for lower, name in DROUGHT_LOAM:
        if relative < lower + shift:
            grade = name  # 越往后越重：低于哪条线就至少是那一档
    return grade


def soil_ph_band(ph: Decimal) -> str:
    """土壤酸碱度档位（HJ 964-2018 附录 D）：每档含下限、不含上限。"""
    for upper, name in SOIL_PH_BANDS:
        if upper is None or ph < upper:
            return name
    return SOIL_PH_BANDS[-1][1]


def crop_cold(crop_code: str, day: date, tmin: Decimal) -> str | None:
    """作物低温：荔枝、龙眼在 11 月到次年 3 月日最低气温 ≤ 临界温度时记“达到荔枝（龙眼）寒害临界温度”；
    圣女果按番茄霜冻三档；其他作物（沉香、后台新加的）没有线，返回 None。只认作物编码。"""
    if crop_code in CROP_COLD:
        line = CROP_COLD[crop_code][0]
        if day.month in CROP_COLD_MONTHS and tmin <= line:
            return f"达到{CROP_COLD_NAMES[crop_code]}寒害临界温度"
        return None
    if crop_code == TOMATO_CROP:
        for index, (lower, upper, name) in enumerate(TOMATO_FROST):
            # 每档含下限；只有第一档（轻霜冻）含上限 1.0 ℃
            below_upper = tmin <= upper if index == 0 else tmin < upper
            if below_upper and (lower is None or tmin >= lower):
                return name
    return None
