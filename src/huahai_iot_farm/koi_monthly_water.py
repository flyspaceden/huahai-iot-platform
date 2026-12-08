"""锦鲤月度报告：水质部分（每池每指标按日统计、四档天数、手工读数、预警、病害风险天数）。

- daily_means / indicator_stats / risk_days：纯函数；
- read：在本事务内取数，返回快照（约定 B）里的 ponds、alerts、risks 与 overview.completeness；
- 任何一路探头序列读出错（koi_board._telemetry_rows 返回 None）或病害资料读不到，抛 WaterReadFailed，
  绝不当成“没有数据”（看板那套“出错当没数据”的口径不适用于月报）。
- 时间一律北京时间；月份区间 [start, end)。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import psycopg

from . import alert_settings, koi_board, koi_disease_risk, koi_manual
from .koi_indicators import INDICATORS, rate

LOCAL = ZoneInfo("Asia/Shanghai")
SAMPLES_PER_DAY = 48  # 每天 48 段（半小时一段）
CHUNK_DAYS = 10  # 一次查询 10 天 = 480 段，farm.koi_unit_telemetry 上限 500
LEVELS = ("GREAT", "OK", "WARN", "DANGER")
# 永远手工的指标；氨氮、亚硝酸盐、硝酸盐在这口池没有探头读数时也用手工
MANUAL_ONLY = ("kh", "gh", "chlorine")
MANUAL_FALLBACK = ("tan", "nitrite", "nitrate")
# 低浓度指标（常见值不到 1）：保留 3 位小数，其余 2 位；统计一律先用原值算、最后才取舍
LOW_CONCENTRATION = ("tan", "nitrite", "chlorine")


class WaterReadFailed(Exception):
    """水质数据读出错：月报这次生成算失败（排重试），不能出缺水质的报告。"""


def _round(value: float | None, places: int = 2) -> float | None:
    return None if value is None else round(value, places)


def places(key: str) -> int:
    """这项指标在快照里保留几位小数。"""
    return 3 if key in LOW_CONCENTRATION else 2


def _day(moment: datetime) -> date:
    return moment.astimezone(LOCAL).date()


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), LOCAL)


def _worst(levels) -> str | None:
    ranked = [level for level in levels if level in LEVELS]
    return max(ranked, key=LEVELS.index) if ranked else None


def _empty_bands() -> dict[str, int]:
    return dict.fromkeys(LEVELS, 0)


# ---------------------------------------------------------------- 纯函数

def daily_means(points: list[tuple[datetime, float]], days: list[date]) -> list[float | None]:
    """按北京时间日期分组取平均；与 days 等长，没有点的那天为 None。"""
    grouped: dict[date, list[float]] = {}
    for observed, value in points:
        grouped.setdefault(_day(observed), []).append(value)
    return [sum(v) / len(v) if (v := grouped.get(day)) else None for day in days]


def indicator_stats(key: str, daily: list[float | None]) -> dict | None:
    """按日平均统计：全空返回 None；不评级的指标（电导率、TDS）band_days 为 None。"""
    values = [v for v in daily if v is not None]
    if not values:
        return None
    banded = bool(INDICATORS[key].bands)
    bands = _empty_bands() if banded else None
    if banded:
        for value in values:
            level = rate(key, value)
            if level is not None:
                bands[level] += 1
    digits = places(key)
    return {
        "mean": _round(sum(values) / len(values), digits),
        "min": _round(min(values), digits),
        "max": _round(max(values), digits),
        "data_days": len(values),
        "band_days": bands,
    }


def risk_days(
    daily_by_key: dict[str, list[float | None]], days: list[date], rules: list[dict],
    names: dict[str, str], version: str,
) -> list[dict]:
    """每天用当天日平均拼出看板同样的指标项交给 koi_disease_risk.evaluate，统计每个“需留意”条目的天数。"""
    counted: dict[str, int] = {}
    for index, day in enumerate(days):
        items = []
        for key, daily in daily_by_key.items():
            value = daily[index] if index < len(daily) else None
            if value is None:
                continue
            item = INDICATORS[key]
            items.append({
                "key": key, "name": item.name, "unit": item.unit, "state": "OK",
                "level": rate(key, value), "source": "DEVICE",
                "value": value, "value_text": koi_board._number_text(value),
            })
        if not items:
            continue
        result = koi_disease_risk.evaluate(items, rules, names, version, _midnight(day))
        for watch in result["watch"]:
            counted[watch["entry"]] = counted.get(watch["entry"], 0) + 1
    order = list(names)
    ranked = sorted(counted.items(), key=lambda kv: (-kv[1], order.index(kv[0])))
    return [{"name": names[entry], "days": count} for entry, count in ranked]


# ---------------------------------------------------------------- 取数

def _days(start: datetime, end: datetime) -> list[date]:
    first, last = _day(start), _day(end)
    return [first + timedelta(days=i) for i in range((last - first).days)]


def _probe_points(tx, unit_id, key, probe, days, end) -> list[tuple[datetime, float]] | None:
    """这项指标“现在最新那一路探头”在本月的分段读数；没有探头为 None，查询出错抛 WaterReadFailed。"""
    item = INDICATORS[key]
    readings = probe.get(item.metric_code) or []
    if not readings:
        return None
    latest = koi_board._latest(readings)
    if not koi_board._valid_channel(latest["gateway_id"], latest["channel_id"]):
        # 与看板一致：通道标识不合法时取不到曲线，这项指标照列但本月无日平均
        return []
    points: list[tuple[datetime, float]] = []
    for offset in range(0, len(days), CHUNK_DAYS):
        chunk = days[offset:offset + CHUNK_DAYS]
        since = _midnight(chunk[0])
        until = min(_midnight(chunk[-1]) + timedelta(days=1), end)
        rows = koi_board._telemetry_rows(
            tx, str(unit_id), item.metric_code, koi_board.to_ms(since), koi_board.to_ms(until) - 1,
            latest["gateway_id"], latest["channel_id"], SAMPLES_PER_DAY * len(chunk),
        )
        if rows is None:
            raise WaterReadFailed(f"探头序列读取失败：unit={unit_id} metric={item.metric_code}")
        points.extend(koi_board.parse_rows(item, rows))
    return points


def _manual_readings(tx, unit_id, key, start, end) -> list[dict]:
    """本月手工读数，value 是原值（未取舍）；写进快照前用 _rounded_readings 取舍。"""
    rows = koi_manual.points(tx, unit_id, key, start, end)
    result = []
    for row in rows:
        measured = row["measured_at"]
        if not start <= measured < end:  # points 是闭区间，月末零点那条属于下个月
            continue
        value = float(row["value"])
        result.append({"date": _day(measured).isoformat(), "value": value, "level": rate(key, value)})
    return result


def _rounded_readings(key, readings) -> list[dict]:
    digits = places(key)
    return [{**r, "value": _round(r["value"], digits)} for r in readings]


def _manual_entry(key, readings) -> dict:
    """手工指标一条（readings 非空，value 为原值）：平均、最低、最高用原值算，最后才取舍。"""
    item = INDICATORS[key]
    digits = places(key)
    values = [r["value"] for r in readings]
    by_day: dict[str, list] = {}
    for r in readings:
        by_day.setdefault(r["date"], []).append(r["level"])
    bands = None
    if item.bands:
        bands = _empty_bands()
        for levels in by_day.values():
            worst = _worst(levels)
            if worst is not None:
                bands[worst] += 1
    return {
        "key": key, "name": item.name, "unit": item.unit, "source": "MANUAL",
        "mean": _round(sum(values) / len(values), digits),
        "min": _round(min(values), digits),
        "max": _round(max(values), digits),
        "data_days": len(by_day),
        "band_days": bands,
        "readings": _rounded_readings(key, readings),
    }


def manual_daily(readings: list[dict], days: list[date]) -> list[float | None]:
    """手工读数按日取当天最高值（原值），给病害风险用；与 days 等长，没测的那天为 None。

    只用于 MANUAL_FALLBACK（氨氮、亚硝酸盐、硝酸盐）：三项都是越高越差，取最高值就是当天最差的一次。"""
    worst: dict[str, float] = {}
    for r in readings:
        worst[r["date"]] = max(worst.get(r["date"], r["value"]), r["value"])
    return [worst.get(day.isoformat()) for day in days]


def _probe_entry(key, daily) -> dict:
    item = INDICATORS[key]
    stats = indicator_stats(key, daily) or {
        "mean": None, "min": None, "max": None, "data_days": 0, "band_days": None,
    }
    return {
        "key": key, "name": item.name, "unit": item.unit, "source": "PROBE", **stats,
        "daily": [_round(v, places(key)) for v in daily],
    }


def _pond(tx, unit, probe, days, start, end) -> tuple[dict, dict[str, list[float | None]]]:
    """返回 (池的快照, 给病害风险用的每日数值)。

    每日数值：探头指标用日平均；没有探头、改用手工的氨氮 / 亚硝酸盐 / 硝酸盐用当天最高的手工读数
    （与鱼池看板病害提示一致：没探头时手工读数也算）。data_days / 完整度只按探头算，不变。"""
    unit_id = unit["unit_id"]
    indicators = []
    daily_by_key: dict[str, list[float | None]] = {}
    risk_daily: dict[str, list[float | None]] = {}
    for key, item in INDICATORS.items():
        if item.kind == "PROBE":
            points = _probe_points(tx, unit_id, key, probe, days, end)
            if points is not None:
                daily = daily_means(points, days)
                daily_by_key[key] = daily
                entry = _probe_entry(key, daily)
                if item.manual_allowed:
                    manual = _manual_readings(tx, unit_id, key, start, end)
                    if manual:
                        entry["manual_readings"] = _rounded_readings(key, manual)
                indicators.append(entry)
            elif key in MANUAL_FALLBACK and (manual := _manual_readings(tx, unit_id, key, start, end)):
                indicators.append(_manual_entry(key, manual))
                risk_daily[key] = manual_daily(manual, days)
        elif key in MANUAL_ONLY and (manual := _manual_readings(tx, unit_id, key, start, end)):
            # 本月一条读数都没有的手工指标不列
            indicators.append(_manual_entry(key, manual))
    data_days = None
    if daily_by_key:
        data_days = sum(1 for i in range(len(days)) if any(d[i] is not None for d in daily_by_key.values()))
    pond = {"unit_id": str(unit_id), "name": unit["name"], "data_days": data_days, "indicators": indicators}
    return pond, {**daily_by_key, **risk_daily}


def _alerts(tx, ponds: list[dict], start, end) -> dict:
    """本月新开的水质预警，按（池，指标）分组计数；最严重一条取 CRITICAL 优先、再取最早。"""
    if not ponds:
        return {"total": 0, "rows": []}
    rows = tx.all(
        """SELECT unit_id,metric_code,severity,opened_at,peak_value FROM farm.alerts
 WHERE organization_id=%s AND kind='WATER' AND unit_id=ANY(%s::uuid[]) AND opened_at>=%s AND opened_at<%s
 ORDER BY opened_at,alert_id""",
        (tx.org, [p["unit_id"] for p in ponds], start, end),
    )
    names = {p["unit_id"]: p["name"] for p in ponds}
    order = {p["unit_id"]: i for i, p in enumerate(ponds)}
    grouped: dict[tuple[str, int], list[dict]] = {}
    for row in rows:
        grouped.setdefault((str(row["unit_id"]), row["metric_code"]), []).append(row)
    metrics = alert_settings._metric_lookup()
    keys = {item.metric_code: key for key, item in INDICATORS.items() if item.metric_code is not None}
    result = []
    for (unit_id, code), group in sorted(grouped.items(), key=lambda kv: (order[kv[0][0]], kv[0][1])):
        worst = min(group, key=lambda r: (r["severity"] != "CRITICAL", r["opened_at"]))
        peak = worst.get("peak_value")
        result.append({
            "pond": names[unit_id],
            "metric": (metrics.get(code) or {}).get("name") or str(code),
            "count": len(group),
            "worst": {
                "at": worst["opened_at"].astimezone(LOCAL).strftime("%Y-%m-%d %H:%M"),
                "level": worst["severity"],
                # 读数按该指标的小数位：氨氮、亚硝酸盐保留 3 位（与水质表一致），其余 2 位
                "value": None if peak is None else _round(float(peak), places(keys.get(code, ""))),
            },
        })
    return {"total": len(rows), "rows": result}


def read(tx, start: datetime, end: datetime, now: datetime) -> dict:
    """本月水质部分：{ponds, alerts, risks, completeness}（约定 B）。读出错抛 WaterReadFailed。"""
    try:
        from huahai_iot_admin import koi_disease_guide

        catalog = koi_disease_guide.catalog()
        names = koi_disease_guide.entry_names()
        rules, version = catalog["risk_rules"], catalog["version"]
    except Exception as error:
        raise WaterReadFailed("锦鲤病害资料读取失败") from error

    rows = tx.all(
        """SELECT unit_id,name FROM farm.production_units
 WHERE organization_id=%s AND status='ACTIVE' AND unit_type='POND'""",
        (tx.org,),
    )
    # 与看板同样的数字感知排序：1 号池 < 2 号池 < 10 号池
    units = sorted(
        rows, key=lambda u: (koi_board._natural_key(u["name"]), u["name"] or "", str(u["unit_id"]))
    )
    days = _days(start, end)
    try:
        probe_all = koi_board._probe_readings(tx, [u["unit_id"] for u in units], now, strict=True)
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise  # 原样抛出，让 repository 的事务重试接手
    except psycopg.Error as error:
        raise WaterReadFailed("探头最新读数读取失败") from error
    ponds, risks, ratios = [], [], []
    for unit in units:
        pond, daily_by_key = _pond(tx, unit, probe_all.get(str(unit["unit_id"]), {}), days, start, end)
        ponds.append(pond)
        if pond["data_days"] is not None and days:
            ratios.append(pond["data_days"] / len(days))
        pond_risks = risk_days(daily_by_key, days, rules, names, version)
        risks.extend({"pond": pond["name"], **r} for r in pond_risks)
    return {
        "ponds": ponds,
        "alerts": _alerts(tx, ponds, start, end),
        "risks": risks,
        "completeness": _round(sum(ratios) / len(ratios)) if ratios else None,
    }
