"""承保基地 AI 分析报告：按保险期推算期次日期（纯计算，不碰数据库）。"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Asia/Shanghai")
# 一期结束日的次日北京时间这个钟点之后才生成报告
GENERATE_HOUR = 6

TITLES = {
    "MONTH": "承保基地月度AI分析报告",
    "QUARTER": "承保基地季度AI分析报告",
    "YEAR": "承保基地年度AI分析报告",
}


@dataclass(frozen=True)
class Period:
    kind: str
    index: int
    # 起止都含当天
    start: date
    end: date


def _add_months(day: date, months: int) -> date:
    """起始日加若干个月；目标月没有这一天时取该月最后一天。"""
    total = day.year * 12 + (day.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def month_period(insured_from: date, insured_until: date, index: int) -> Period | None:
    """保险期第 index 个月（从 1 起）；起始日晚于保险期结束日时不存在。"""
    if index < 1:
        return None
    # 每一期都从保险期起始日直接推，避免 31 号起保时逐期漂移
    start = _add_months(insured_from, index - 1)
    if start > insured_until:
        return None
    end = min(_add_months(insured_from, index) - timedelta(days=1), insured_until)
    return Period("MONTH", index, start, end)


def _available_on(period: Period) -> date:
    """可以看这一期报告的日期：结束日次日。"""
    return period.end + timedelta(days=1)


def _is_due(period: Period, now: datetime) -> bool:
    ready_at = datetime.combine(_available_on(period), time(GENERATE_HOUR), tzinfo=LOCAL)
    return now >= ready_at


def _months(insured_from: date, insured_until: date):
    index = 1
    while (period := month_period(insured_from, insured_until, index)) is not None:
        yield period
        index += 1


def due_months(insured_from: date, insured_until: date, now: datetime) -> list[Period]:
    """北京时间已到结束日次日 06:00 的各期（按期次升序）。"""
    due: list[Period] = []
    for period in _months(insured_from, insured_until):
        if not _is_due(period, now):
            break
        due.append(period)
    return due


def next_month(insured_from: date, insured_until: date, now: datetime) -> tuple[Period, date] | None:
    """还没到生成时间的最近一期，以及它可以看的日期；全部到期时返回 None。"""
    for period in _months(insured_from, insured_until):
        if not _is_due(period, now):
            return period, _available_on(period)
    return None


def period_label(period: Period) -> str:
    unit = {"MONTH": "个月", "QUARTER": "个季度", "YEAR": "年"}[period.kind]
    return f"{period.start.isoformat()} 至 {period.end.isoformat()}（保险期第 {period.index} {unit}）"
