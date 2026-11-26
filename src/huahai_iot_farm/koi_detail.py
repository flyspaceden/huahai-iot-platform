"""锦鲤通道：指标详情（当前值与建议范围、1/3/7/30 天曲线、当天分析、关联指标、说明文字）。

- 先判公司类型（非锦鲤 409 KOI_ONLY），再核“看读数”，再核塘范围（不是塘 404），
  再核指标（未知 404），最后核时间范围（422）；
- 当前值、关联指标直接取看板的 18 项（koi_board.unit_items），与看板口径一致；
- 曲线取 farm.iot_unit_telemetry（每段取最新一个读数），都走 koi_board.probe_series，
  读数函数出错只当没有数据；
- 当天分析：“当天”= 上海时间当天 0 点到现在；比上一小时 / 昨天同一时刻 / 上周同一时刻取对比时刻前后
  30 分钟内离它最近的一个点，没有则为 null。
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import alert_settings, koi_board, koi_manual
from .koi_derived import unionized_ammonia
from .koi_indicators import INDICATORS, danger_line
from .koi_texts import TEXTS
from .repository import fail

LOCAL = ZoneInfo("Asia/Shanghai")
# 时间范围 → (天数, 曲线分段数)
RANGES = {"1d": (1, 48), "3d": (3, 72), "7d": (7, 84), "30d": (30, 120)}
# 对比值：对比时刻前后多少分钟内取最近的点
COMPARE_WINDOW = timedelta(minutes=30)
# 当天分析的取数：过去 24.5 小时（覆盖今天 0 点起、上一小时、昨天同一时刻的前后 30 分钟），按约 5 分钟一段
RECENT_SPAN = timedelta(hours=24) + COMPARE_WINDOW
RECENT_BUCKETS = 294
# 上周同一时刻前后 30 分钟，按 5 分钟一段
WEEK_BUCKETS = 12
# 日波动曲线的原始序列按每天 288 段（5 分钟）取，最多 500 段（farm.iot_unit_telemetry 的上限）
SWING_BUCKETS_PER_DAY = 288
MAX_BUCKETS = 500
CORE = "core"


# ---------------------------------------------------------------- 纯函数

def _round(value):
    return None if value is None else round(value, 4)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def day_stats(points, now, prev_hour, yesterday, last_week) -> dict | None:
    """当天分析。points 是当天 0 点到现在的 [(时间, 数值)]；当前值取最后一个点；对比项 = 当前值 − 对比值。"""
    points = sorted(p for p in points if p[0] <= now and math.isfinite(p[1]))
    if not points:
        return None
    values = [v for _, v in points]
    low = min(points, key=lambda p: p[1])
    high = max(points, key=lambda p: p[1])
    current = values[-1]

    def versus(other):
        return None if other is None else _round(current - other)

    return {
        "min": {"v": low[1], "t": _iso(low[0])},
        "max": {"v": high[1], "t": _iso(high[0])},
        "mean": _round(sum(values) / len(values)),
        "spread": _round(high[1] - low[1]),
        "vs_prev_hour": versus(prev_hour),
        "vs_yesterday": versus(yesterday),
        "vs_last_week": versus(last_week),
    }


def nearest(points, target, window=COMPARE_WINDOW) -> float | None:
    """target 前后 window 内离它最近的点的数值；没有则 None。"""
    close = [(abs(t - target), v) for t, v in points if abs(t - target) <= window and math.isfinite(v)]
    return min(close, key=lambda c: c[0])[1] if close else None


def band_list(key) -> list[dict]:
    """建议范围：GREAT / OK / WARN 照目录，另按危险线补危险区（低于下界 / 高于上界）。

    危险线落在合理范围边上时不补（如余氯下界 0：不会有“低于 0 危险”）。
    """
    item = INDICATORS[key]
    result = [{"level": level, "low": low, "high": high} for level, low, high in item.bands]
    low, high = danger_line(key)
    if low is not None and low > item.sane_min:
        result.append({"level": "DANGER", "low": None, "high": low})
    if high is not None and high < item.sane_max:
        result.append({"level": "DANGER", "low": high, "high": None})
    return result


def _bucket(moment, since, until, buckets) -> int:
    """与 farm.screen_pond_telemetry 相同的分段：floor((t − since) × 段数 / (until − since))。"""
    return (koi_board.to_ms(moment) - koi_board.to_ms(since)) * buckets // (
        koi_board.to_ms(until) - koi_board.to_ms(since)
    )


def nh3_series(inputs: dict, since, until, buckets) -> list[tuple[datetime, float]]:
    """非离子氨序列：氨氮、pH、水温三路按段对齐后逐段计算；任一路缺该段或数值无效就跳过。时间取段起点。"""
    aligned = []
    for key in koi_board.NH3_INPUTS:
        by_bucket = {}
        for moment, value in inputs.get(key) or []:
            by_bucket[_bucket(moment, since, until, buckets)] = value
        aligned.append(by_bucket)
    step = (until - since) / buckets
    result = []
    for index in sorted(set.intersection(*(set(a) for a in aligned))):
        tan, ph, temp = (a[index] for a in aligned)
        if not all(math.isfinite(v) for v in (tan, ph, temp)) or not 0 <= index < buckets:
            continue
        result.append((since + step * index, round(unionized_ammonia(tan, ph, temp), 4)))
    return result


def daily_swings(points) -> list[tuple[datetime, float]]:
    """日波动曲线：上海时间每天一个点（当天最高减最低），时间取当天 0 点。

    当天点的时间跨度不足 12 小时的那天不给（与看板的“数据不足 12 小时”一致）。
    """
    days = defaultdict(list)
    for moment, value in points:
        if math.isfinite(value):
            days[moment.astimezone(LOCAL).date()].append((moment, value))
    result = []
    for day in sorted(days):
        group = sorted(days[day])
        if group[-1][0] - group[0][0] < koi_board.MIN_COVERAGE:
            continue
        values = [v for _, v in group]
        start = datetime(day.year, day.month, day.day, tzinfo=LOCAL)
        result.append((start, round(max(values) - min(values), 4)))
    return result


def _points_out(points):
    return [{"t": _iso(t), "v": v} for t, v in points]


# ---------------------------------------------------------------- 取数

def _series(tx, unit_id, key, probe, since, until, buckets):
    """探头指标与非离子氨的 [(时间, 数值)]；其他指标为空。"""
    item = INDICATORS[key]
    if key == "nh3":
        inputs = {
            k: koi_board.probe_series(
                tx, unit_id, k, probe, koi_board.to_ms(since), koi_board.to_ms(until), buckets
            )
            for k in koi_board.NH3_INPUTS
        }
        return nh3_series(inputs, since, until, buckets)
    if item.metric_code is None:
        return []
    return koi_board.probe_series(
        tx, unit_id, key, probe, koi_board.to_ms(since), koi_board.to_ms(until), buckets
    )


def _range_series(tx, unit_id, key, probe, since, now, days, buckets):
    if key in koi_board.SWINGS:
        if days == 1:
            return []
        base = koi_board.SWINGS[key]
        raw = _series(tx, unit_id, base, probe, since, now, min(MAX_BUCKETS, SWING_BUCKETS_PER_DAY * days))
        return daily_swings(raw)
    return _series(tx, unit_id, key, probe, since, now, buckets)


def _day_stats(tx, unit_id, key, probe, now):
    """探头指标与非离子氨才有当天分析；日波动、手工指标为 None。"""
    if key in koi_board.SWINGS or (INDICATORS[key].metric_code is None and key != "nh3"):
        return None
    recent = _series(tx, unit_id, key, probe, now - RECENT_SPAN, now, RECENT_BUCKETS)
    midnight = now.astimezone(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
    today = [p for p in recent if p[0] >= midnight]
    if not today:
        return None
    week_target = now - timedelta(days=7)
    week = _series(
        tx, unit_id, key, probe, week_target - COMPARE_WINDOW, week_target + COMPARE_WINDOW, WEEK_BUCKETS
    )
    return day_stats(
        today,
        now,
        prev_hour=nearest(recent, now - timedelta(hours=1)),
        yesterday=nearest(recent, now - timedelta(days=1)),
        last_week=nearest(week, week_target),
    )


def _alert_line(tx, unit_id, item):
    """本鱼池该指标已开启的预警线（warn_low / warn_high）；不是探头指标、没设过或没开启为 None。"""
    if item.metric_code is None:
        return None
    rows = alert_settings._unit_rows(tx, unit_id)
    row = next((r for r in rows if r["metric_code"] == item.metric_code), None)
    if row is None or not row["enabled"] or (row["warn_low"] is None and row["warn_high"] is None):
        return None

    def number(value):
        return None if value is None else float(value)

    return {"low": number(row["warn_low"]), "high": number(row["warn_high"])}


def _alert_target(current):
    """改预警线跳转的探头通道：仅探头指标当前来自探头（已接入）时给。"""
    channel = current.get("channel")
    if current["kind"] != "PROBE" or current["source"] != "PROBE" or not channel:
        return None
    if not koi_board._valid_channel(channel.get("gateway_id"), channel.get("channel_id")):
        return None
    return {"gateway_id": channel["gateway_id"], "channel_id": channel["channel_id"]}


# ---------------------------------------------------------------- 接口

def detail(tx, unit_id, key, range_key="1d", now=None):
    koi_manual.require_koi(tx)
    tx.require(koi_board.READ)
    unit = tx.resource("unit", unit_id)
    if unit["unit_type"] != koi_board.POND:
        fail()
    item = INDICATORS.get(key)
    if item is None:
        fail()
    if range_key not in RANGES:
        fail("VALIDATION_FAILED", "时间范围只能是 1d、3d、7d、30d", 422)
    days, buckets = RANGES[range_key]
    now = now or datetime.now(LOCAL)
    since = now - timedelta(days=days)

    probe = koi_board._probe_readings(tx, [unit_id], now).get(str(unit_id), {})
    items = koi_board.unit_items(tx, unit_id, now, probe)
    current = next(i for i in items if i["key"] == key)
    manual = koi_manual.points(tx, unit_id, key, since, now) if item.manual_allowed else []
    permissions = tx.permissions()
    return {
        "indicator": {
            "key": item.key, "name": item.name, "unit": item.unit, "group": item.group, "kind": item.kind
        },
        "current": current,
        "bands": band_list(key),
        "alert_line": _alert_line(tx, unit_id, item),
        "range": range_key,
        "series": _points_out(_range_series(tx, unit_id, key, probe, since, now, days, buckets)),
        "manual_points": [{"t": _iso(p["measured_at"]), "v": p["value"]} for p in manual],
        "day_stats": _day_stats(tx, unit_id, key, probe, now),
        "related": [i for i in items if i["group"] == CORE and i["key"] != key],
        "texts": {k: TEXTS[key][k] for k in ("intro", "effect", "action")},
        "alert_target": _alert_target(current),
        "can_submit_manual": koi_board.SUBMIT in permissions,
        "can_configure_alert": koi_board.CONFIGURE in permissions,
    }
