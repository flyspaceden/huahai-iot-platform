"""AI 分析报告：雨量差值算法和 20 时气象日（设计稿 §7.4）。

纯计算模块，不碰数据库。气象站上报的是累计雨量读数：
相邻读数相减得一段雨量，读数变小按计数器清零处理，超过界限值的不计，
数据中断单独标明，跨气象日的中断雨量不记到某一天。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Asia/Shanghai")

# 相邻两次读数间隔超过这个秒数，视为数据中断（缺测）
GAP_SECONDS = 3600
# QX/T 118-2020 附录 A 的界限值
MAX_MM_PER_MINUTE = Decimal("40")
MAX_MM_PER_HOUR = Decimal("240")

# 气象日分界：北京时间 20 时
_DAY_END = time(20, 0, 0)
_ZERO = Decimal("0")
_ONE_DECIMAL = Decimal("0.1")

# GB/T 28592-2012 日雨量等级（下限，单位 mm），从高到低判
_GRADES = (
    (Decimal("250.0"), "特大暴雨"),
    (Decimal("100.0"), "大暴雨"),
    (Decimal("50.0"), "暴雨"),
    (Decimal("25.0"), "大雨"),
    (Decimal("10.0"), "中雨"),
    (Decimal("0.1"), "小雨"),
)


def weather_day(at: datetime) -> date:
    """读数时刻所属的气象日：前一日 20 时（不含）到当日 20 时（含），记在当日。"""
    local = at.astimezone(LOCAL)
    if local.time() > _DAY_END:
        return local.date() + timedelta(days=1)
    return local.date()


def weather_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """报告期 [start, end] 对应的气象时段：期初前一天 20 时到期末当天 20 时（北京时间）。"""
    return (
        datetime.combine(start - timedelta(days=1), _DAY_END, tzinfo=LOCAL),
        datetime.combine(end, _DAY_END, tzinfo=LOCAL),
    )


def rain_grade(mm: Decimal) -> str | None:
    """日雨量等级；先四舍五入到 1 位小数再判，小于 0.1 mm 不算降雨。"""
    rounded = mm.quantize(_ONE_DECIMAL, rounding=ROUND_HALF_UP)
    for lower, name in _GRADES:
        if rounded >= lower:
            return name
    return None


@dataclass
class DayRain:
    mm: Decimal
    incomplete: bool


@dataclass
class RainResult:
    """雨量结果。

    daily：每个气象日的雨量；有中断或有被判错误的段时 incomplete=True（日雨量只是下限）。
    total：本期总雨量（含 unassigned）。unassigned：跨气象日的中断段雨量，不记到某一天。
    resets：计数器复位次数（只算被采信的段）。rejected：被判错误丢弃的**段数**
    （单段超界限值、负读数、所在小时合计超 240 mm 的每一段各计 1）。
    """

    daily: dict[date, DayRain]
    total: Decimal
    unassigned: Decimal
    resets: int
    rejected: int


def _hour_key(at: datetime) -> datetime:
    """一段雨量所属的小时：按结束时刻向上取整到整点（与 20:00:00 算当日的口径一致）。"""
    local = at.astimezone(LOCAL)
    floor = local.replace(minute=0, second=0, microsecond=0)
    return floor if floor == local else floor + timedelta(hours=1)


@dataclass
class _Segment:
    day: date
    hour: datetime | None  # None 表示同一气象日内的中断段，不参与小时界限检查
    mm: Decimal


class RainCounter:
    """按时间顺序喂入累计雨量读数，最后 finish() 得到日雨量和总雨量。"""

    def __init__(self) -> None:
        self._last_at: datetime | None = None
        # 基准：最后一次被采信的读数
        self._base_at: datetime | None = None
        self._base_value: Decimal | None = None
        # 最后一次因超界限被拒的读数；下一次读数若与它自洽，说明读数确实跳了台阶，改用新读数作基准
        self._pending: tuple[datetime, Decimal] | None = None
        # 段雨量先暂存，finish 时按小时合计检查 240 mm 界限
        self._segments: list[_Segment] = []
        self._incomplete_days: set[date] = set()
        self._seen_days: set[date] = set()
        self._unassigned = _ZERO
        self._resets = 0
        self._rejected = 0

    def add(self, at: datetime, value: Decimal) -> None:
        if at.tzinfo is None:
            raise ValueError("雨量读数时刻必须带时区")
        if self._last_at is not None and at < self._last_at:
            raise ValueError("雨量读数必须按时间顺序加入")
        self._last_at = at

        # 负读数是错误数据：判错，不作基准
        if value < 0:
            self._reject(self._base_at, at)
            return
        if self._base_at is None or self._base_value is None:
            self._base_at, self._base_value = at, value
            return

        mm, reset = _segment_rain(self._base_value, value)
        if not _segment_ok(self._base_at, at, mm):
            pending = self._pending
            if pending is not None and _segment_ok(pending[0], at, _segment_rain(pending[1], value)[0]):
                # 与上一次被拒的读数自洽：认定读数台阶跳变，改用新读数作基准，这一段不计雨量
                self._reject(self._base_at, at)
                self._base_at, self._base_value = at, value
                self._pending = None
                return
            self._reject(self._base_at, at)
            self._pending = (at, value)
            return

        prev_at = self._base_at
        self._base_at, self._base_value = at, value
        self._pending = None
        if reset:
            self._resets += 1

        start_day, end_day = _start_day(prev_at), weather_day(at)
        if (at - prev_at).total_seconds() <= GAP_SECONDS:
            self._seen_days.add(end_day)
            self._segments.append(_Segment(end_day, _hour_key(at), mm))
            return

        # 数据中断：同一气象日内记到那一天并标不完整；跨气象日只进总量和“未分配”
        self._mark_incomplete(start_day, end_day)
        if start_day == end_day:
            self._segments.append(_Segment(end_day, None, mm))
        else:
            self._unassigned += mm

    def _reject(self, prev_at: datetime | None, at: datetime) -> None:
        """丢弃一段：rejected + 1，这一段经过的气象日标不完整。"""
        self._rejected += 1
        start = _start_day(prev_at) if prev_at is not None else weather_day(at)
        self._mark_incomplete(start, weather_day(at))

    def _mark_incomplete(self, start: date, end: date) -> None:
        day = start
        while day <= end:
            self._seen_days.add(day)
            self._incomplete_days.add(day)
            day += timedelta(days=1)

    def finish(self) -> RainResult:
        # 一个小时合计超过 240 mm 的，这个小时的各段整段丢弃（同日中断段已在 add 时按时长折算检查）
        hour_sums: dict[datetime, Decimal] = defaultdict(lambda: _ZERO)
        for seg in self._segments:
            if seg.hour is not None:
                hour_sums[seg.hour] += seg.mm
        bad_hours = {h for h, s in hour_sums.items() if s > MAX_MM_PER_HOUR}

        rejected = self._rejected
        incomplete = set(self._incomplete_days)
        daily_mm: dict[date, Decimal] = {d: _ZERO for d in self._seen_days}
        for seg in self._segments:
            if seg.hour is not None and seg.hour in bad_hours:
                rejected += 1
                incomplete.add(seg.day)
                continue
            daily_mm[seg.day] += seg.mm

        daily = {d: DayRain(daily_mm[d], d in incomplete) for d in sorted(daily_mm)}
        assigned = sum(daily_mm.values(), _ZERO)
        return RainResult(
            daily=daily,
            total=assigned + self._unassigned,
            unassigned=self._unassigned,
            resets=self._resets,
            rejected=rejected,
        )


def _segment_rain(prev_value: Decimal, value: Decimal) -> tuple[Decimal, bool]:
    """一段的雨量；读数变小当作计数器清零，这一段取新读数本身。返回（雨量, 是否复位）。"""
    if value < prev_value:
        return value, True
    return value - prev_value, False


def _segment_ok(prev_at: datetime, at: datetime, mm: Decimal) -> bool:
    """是否在界限值内：每分钟 40 mm；中断段另按时长折算每小时 240 mm。"""
    seconds = Decimal(str((at - prev_at).total_seconds()))
    if mm > MAX_MM_PER_MINUTE * max(seconds / 60, Decimal("1")):
        return False
    return not (seconds > GAP_SECONDS and mm > MAX_MM_PER_HOUR * seconds / 3600)


def _start_day(prev_at: datetime) -> date:
    """一段覆盖 (prev_at, at]，起点所在气象日按 prev_at 之后的一瞬间算（20:00:00 起的段属次日）。"""
    return weather_day(prev_at + timedelta(microseconds=1))
