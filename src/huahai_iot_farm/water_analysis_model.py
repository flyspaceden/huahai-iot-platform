"""AI 水质分析（方法版本 1）的推算模型：由水温、pH、溶氧推算氨氮、亚硝酸盐、有毒氨（纯函数，无 IO）。

算法见 docs/AI_WATER_ANALYSIS_DESIGN_20261128.md 第 5 节；结果结构为“结果结构 v1”。
系数都是工程参考值，没有经过本塘化验验证。
"""

from __future__ import annotations

import math
import statistics
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

METHOD_VERSION = 1
FRESH_MS = 1_800_000
BUCKET_MS = 600_000
HOUR_MS = 3_600_000
HISTORY_MS = 144 * HOUR_MS
K_REAERATION = 0.04
N_PER_O2 = 0.05
TAU_BASE = 0.75
TAU_SURPLUS = 2.0
NH3_LIMIT = 0.02

LIMITATION = (
    "由水温、pH、溶氧推算，不是探头实测。倒藻、连续阴雨、刚换水时误差会变大；"
    "用药、换水前请以化验为准。AI 分析结果不触发预警。"
)

ITEM_META: dict[str, dict[str, str]] = {
    "tan": {"label": "氨氮", "unit": "mg/L", "grade": "ROUGH"},
    "no2": {"label": "亚硝酸盐", "unit": "mg/L", "grade": "ROUGH"},
    "nh3": {"label": "有毒氨（非离子氨）", "unit": "mg/L", "grade": "ROUGH"},
    "tan_limit": {"label": "氨氮警戒线", "unit": "mg/L", "grade": "FIRM"},
}

LEVELS = ("LOW", "MEDIUM", "HIGH")
MARKET_KEYS = ("tan", "no2")

_BJ = timezone(timedelta(hours=8))
_NIGHT_START_HOUR = 20
_NIGHT_HOURS = 10
_MIN_NIGHT_SEGMENTS = 8
_DAY_START_HOUR = 6
_DAY_HOURS = 14
_MIN_DAY_SEGMENTS = 11
_MAX_NIGHTS = 3
_MAX_PREV_DAYS = 3

_ADVICE = {
    "LOW": "按日常管理即可，下午 3 点前后可加测一次氨氮核对。",
    "MEDIUM": "今天加测氨氮和亚硝酸盐；适当减少投喂，傍晚提前开增氧机。",
    "HIGH": "尽快化验氨氮和亚硝酸盐；减喂或停喂，加开增氧机，准备换水。",
}
_WEAK_SENTENCE = "白天产氧明显减弱（阴天或藻类衰退），藻类吸收的氨氮变少。"


# ---------- 基础公式 ----------


def nh3_fraction(ph: float, temp_c: float) -> float:
    """有毒氨（非离子氨）占总氨氮的比例，Emerson 1975。"""
    return 1 / (10 ** (0.09018 + 2729.92 / (temp_c + 273.15) - ph) + 1)


def do_saturation(temp_c: float, salinity_ppt: float) -> float:
    """饱和溶氧 mg/L，Benson–Krause 公式含盐度修正；盐度单位千分比。"""
    tk = temp_c + 273.15
    return math.exp(
        -139.34411
        + 1.575701e5 / tk
        - 6.642308e7 / tk**2
        + 1.2438e10 / tk**3
        - 8.621949e11 / tk**4
        - salinity_ppt * (0.017674 - 10.754 / tk + 2140.7 / tk**2)
    )


def hourly(points: list[tuple[int, float]]) -> dict[int, float]:
    """10 分钟桶的点 → 小时起点毫秒 → 该小时各点平均。"""
    groups: dict[int, list[float]] = {}
    for ms, value in points:
        groups.setdefault(ms // HOUR_MS * HOUR_MS, []).append(value)
    return {hour: statistics.mean(values) for hour, values in groups.items()}


def clean_do(hours: dict[int, float]) -> dict[int, float]:
    """剔除坏点：溶氧 ≤ 0.2 的小时，以及相邻两小时相差超过 3 的两个小时（探头出水、被挪动）。"""
    bad = {hour for hour, value in hours.items() if value <= 0.2}
    for hour, value in hours.items():
        following = hours.get(hour + HOUR_MS)
        if following is not None and abs(following - value) > 3:
            bad |= {hour, hour + HOUR_MS}
    return {hour: value for hour, value in hours.items() if hour not in bad}


# ---------- 取整与格式 ----------


def _round(value: float, places: int) -> tuple[float, str]:
    """四舍五入，返回（取整后的数, 对应文字），两者一致。"""
    quantized = Decimal(repr(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return float(quantized), f"{quantized:.{places}f}"


def _tan_places(value: float) -> int:
    return 1 if value >= 0.1 else 2


def _places(key: str, value: float) -> int:
    if key == "tan":
        return _tan_places(value)
    return 3 if key == "nh3" else 2


def _percent(fraction: float) -> tuple[float, str]:
    number, text = _round(100 * fraction, 1)
    return number, f"{text}%"


def _utc_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _value_fields(key: str, value: float, prefix: str = "value") -> dict:
    number, text = _round(value, _places(key, value))
    return {prefix: number, f"{prefix}_text": text}


# ---------- 结果拼装 ----------


def _bare_items(keys: tuple[str, ...]) -> list[dict]:
    return [{"key": key, **ITEM_META[key]} for key in keys]


def _no_data(now_ms: int, reason: str, keys: tuple[str, ...]) -> dict:
    return {
        "status": "NO_DATA",
        "reason": reason,
        "analyzed_at": _utc_text(now_ms),
        "method_version": METHOD_VERSION,
        "level": None,
        "fraction_text": None,
        "items": _bare_items(keys),
        "conclusion": None,
        "advice": None,
        "inputs": [],
        "fraction_hours": [],
        "limitation": LIMITATION,
    }


def _segments(start_ms: int, count: int, do: dict[int, float], temp: dict[int, float], salinity_ppt: float):
    """从 start_ms 起 count 个小时段：每段需两端溶氧和段首水温，返回 [(ΔDO, 饱和亏缺)]。"""
    out = []
    for i in range(count):
        hour = start_ms + i * HOUR_MS
        if hour in do and hour + HOUR_MS in do and hour in temp:
            delta = do[hour + HOUR_MS] - do[hour]
            deficit = do_saturation(temp[hour], salinity_ppt) - (do[hour] + do[hour + HOUR_MS]) / 2
            out.append((delta, deficit))
    return out


def _night_respiration(segments) -> float | None:
    if len(segments) < _MIN_NIGHT_SEGMENTS:
        return None
    return max(0.0, statistics.mean(K_REAERATION * deficit - delta for delta, deficit in segments))


def _day_production(segments, respiration: float) -> float | None:
    if len(segments) < _MIN_DAY_SEGMENTS:
        return None
    return max(0.0, sum(delta - K_REAERATION * deficit + respiration for delta, deficit in segments))


def _level(keys: tuple[str, ...], nh3: float, no2: float) -> int:
    nh3_on = "nh3" in keys
    no2_on = "no2" in keys
    if (nh3_on and nh3 > 0.05) or (no2_on and no2 > 0.25):
        return 2
    if (nh3_on and nh3 > NH3_LIMIT) or (no2_on and no2 > 0.1):
        return 1
    return 0


def _level_sentence(level: int, keys: tuple[str, ...], tan_text: str, no2_text: str) -> str:
    if level == 0:
        if "tan" in keys and "no2" in keys:
            return f"估计氨氮 {tan_text} mg/L，低于警戒线；亚硝酸盐偏低。"
        if "tan" in keys:
            return f"估计氨氮 {tan_text} mg/L，低于警戒线。"
        return f"估计亚硝酸盐 {no2_text} mg/L，偏低。"
    names = "或".join(name for key, name in (("nh3", "有毒氨"), ("no2", "亚硝酸盐")) if key in keys)
    return f"估计{names}已超过标准线。" if level == 1 else f"估计{names}明显偏高。"


def _night_do_text(start_ms: int, do: dict[int, float]) -> str | None:
    """昨夜溶氧：夜首 → 夜尾小时值；两端缺失时取夜内最早、最晚的有效小时。"""
    window = sorted(hour for hour in do if start_ms <= hour <= start_ms + _NIGHT_HOURS * HOUR_MS)
    if len(window) < 2:
        return None
    return f"{_round(do[window[0]], 1)[1]} → {_round(do[window[-1]], 1)[1]} mg/L"


def analyse(now_ms: int, current: dict, series: dict, keys: tuple[str, ...]) -> dict:
    """由当前值和最近 144 小时的 10 分钟桶推算本塘结果（结果结构 v1）。"""
    keys = tuple(key for key in ITEM_META if key in keys)
    readings = {}
    for name in ("temp", "ph", "do"):
        entry = current.get(name)
        if entry is None or now_ms - entry[1] > FRESH_MS:
            return _no_data(now_ms, "INPUT_STALE", keys)
        readings[name] = entry
    temp_c, ph, do_now = readings["temp"][0], readings["ph"][0], readings["do"][0]
    # 当前溶氧 ≤ 0.2 同 5.1 坏点（探头出水），按读数无效处理
    if not (4 <= ph <= 11 and 0 <= temp_c <= 45 and 0.2 < do_now <= 40):
        return _no_data(now_ms, "INPUT_INVALID", keys)
    sal_entry = current.get("sal")
    salinity_ppt = (sal_entry[0] if sal_entry is not None else 0) / 1000

    def cut(name: str) -> dict[int, float]:
        return hourly([p for p in series.get(name, []) if now_ms - HISTORY_MS <= p[0] <= now_ms])

    do_hours = clean_do(cut("do"))
    temp_hours = cut("temp")
    ph_hours = cut("ph")

    now_bj = datetime.fromtimestamp(now_ms / 1000, _BJ)
    day0 = int(now_bj.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    night_offset = (24 - _NIGHT_START_HOUR) * HOUR_MS
    last_night = day0 - night_offset if now_bj.hour >= _DAY_START_HOUR else day0 - night_offset - 24 * HOUR_MS
    nights = [
        _night_respiration(_segments(last_night - i * 24 * HOUR_MS, _NIGHT_HOURS, do_hours, temp_hours, salinity_ppt))
        for i in range(_MAX_NIGHTS)
    ]
    nights = [r for r in nights if r is not None]
    if not nights:
        return _no_data(now_ms, "NOT_ENOUGH_HISTORY", keys)
    respiration = statistics.median(nights)

    day_start = _DAY_START_HOUR * HOUR_MS
    last_day = day0 + day_start if now_bj.hour >= _NIGHT_START_HOUR else day0 + day_start - 24 * HOUR_MS

    def production(start: int) -> float | None:
        return _day_production(_segments(start, _DAY_HOURS, do_hours, temp_hours, salinity_ppt), respiration)

    production_now = production(last_day)
    if production_now is None:
        return _no_data(now_ms, "NOT_ENOUGH_HISTORY", keys)
    previous = [g for g in (production(last_day - i * 24 * HOUR_MS) for i in range(1, _MAX_PREV_DAYS + 1)) if g is not None]
    weak = bool(previous) and production_now < 0.5 * statistics.median(previous)

    produced_n = respiration * 24 * N_PER_O2
    uptake_n = production_now * N_PER_O2
    tan = min(5.0, max(0.02, produced_n * TAU_BASE + max(0.0, produced_n - uptake_n) * TAU_SURPLUS))
    recent_do = [v for hour, v in do_hours.items() if hour > now_ms - 24 * HOUR_MS]
    lowest_do = min(recent_do) if recent_do else 0.0
    ratio = 0.25 if lowest_do >= 5 else 0.5 if lowest_do >= 3 else 1.0
    no2 = tan * ratio
    fraction = nh3_fraction(ph, temp_c)
    nh3 = tan * fraction
    limit = NH3_LIMIT / fraction

    level = _level(keys, nh3, no2)
    final_level = min(2, level + 1) if weak else level
    _, fraction_text = _percent(fraction)

    items = []
    for key in keys:
        item = {"key": key, **ITEM_META[key]}
        if key == "tan":
            item |= _value_fields(key, tan) | _value_fields(key, tan * 0.5, "low") | _value_fields(key, tan * 2, "high")
        elif key == "no2":
            item |= _value_fields(key, no2) | _value_fields(key, no2 * 0.25, "low") | _value_fields(key, no2 * 2, "high")
        elif key == "nh3":
            item |= _value_fields(key, nh3) | {"extra_text": f"占氨氮 {fraction_text}"}
        else:
            item |= _value_fields(key, limit)
        items.append(item)

    sentences = []
    if fraction >= 0.06:
        limit_text = _round(limit, 2)[1]
        sentences.append(f"pH {_round(ph, 1)[1]} 偏高，有毒氨占比升到 {fraction_text}，氨氮警戒线降到 {limit_text} mg/L。")
    sentences.append(
        _level_sentence(level, keys, _round(tan, _tan_places(tan))[1], _round(no2, 2)[1])
    )
    if weak:
        sentences.append(_WEAK_SENTENCE)

    inputs = [
        {"label": "水温", "value_text": f"{_round(temp_c, 1)[1]} ℃", "observed_at": _utc_text(readings["temp"][1])},
        {"label": "pH", "value_text": _round(ph, 2)[1], "observed_at": _utc_text(readings["ph"][1])},
        {"label": "溶解氧", "value_text": f"{_round(do_now, 2)[1]} mg/L", "observed_at": _utc_text(readings["do"][1])},
    ]
    if sal_entry is not None:
        inputs.append({"label": "盐度", "value_text": f"{_round(sal_entry[0], 0)[1]} ppm", "observed_at": _utc_text(sal_entry[1])})
    night_text = _night_do_text(last_night, do_hours)
    if night_text is not None:
        inputs.append({"label": "昨夜溶氧", "value_text": night_text, "observed_at": None})
    inputs.append({"label": "夜间耗氧", "value_text": f"约 {_round(respiration, 2)[1]} mg/L/时", "observed_at": None})

    now_hour = now_ms // HOUR_MS * HOUR_MS
    fraction_hours = [
        [hour, _percent(nh3_fraction(ph_hours[hour], temp_hours[hour]))[0]]
        for hour in range(day0, now_hour + 1, HOUR_MS)
        if hour in ph_hours and hour in temp_hours
    ]

    return {
        "status": "OK",
        "reason": None,
        "analyzed_at": _utc_text(now_ms),
        "method_version": METHOD_VERSION,
        "level": LEVELS[final_level],
        "fraction_text": fraction_text,
        "items": items,
        "conclusion": "".join(sentences),
        "advice": _ADVICE[LEVELS[final_level]],
        "inputs": inputs,
        "fraction_hours": fraction_hours,
        "limitation": LIMITATION,
    }


# ---------- 读取侧 ----------


def present(row: dict | None, now_ms: int) -> dict | None:
    """把存表的一行转成接口结果：超过 FRESH_MS 未更新的结果按“暂无分析”返回。"""
    if row is None:
        return None
    payload = row["payload"]
    computed_ms = int(row["computed_at"].timestamp() * 1000)
    if now_ms - computed_ms <= FRESH_MS:
        return payload
    keys = tuple(item["key"] for item in payload.get("items", []))
    stale = _no_data(now_ms, "STALE_RESULT", keys)
    stale["analyzed_at"] = payload.get("analyzed_at")
    stale["method_version"] = payload.get("method_version", row.get("method_version"))
    return stale


def market_view(presented: dict | None) -> dict | None:
    """只留农贸市场契约允许的内容：氨氮、亚硝酸盐的取整文字与等级。"""
    if presented is None:
        return None
    items = [item for item in presented.get("items", []) if item["key"] in MARKET_KEYS]
    if not items:
        return None
    if presented["status"] != "OK":
        return {"status": "NO_DATA", "items": [{k: item[k] for k in ("key", "label", "unit")} for item in items]}
    return {
        "status": "OK",
        "analyzed_at": presented["analyzed_at"],
        "level": presented["level"],
        "items": [
            {
                "key": item["key"],
                "label": item["label"],
                "unit": item["unit"],
                "value": item["value_text"],
                "low": item["low_text"],
                "high": item["high_text"],
            }
            for item in items
        ],
    }
